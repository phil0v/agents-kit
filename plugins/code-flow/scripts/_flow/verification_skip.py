"""Decide when a standard-mode run skips the verification round over a fix delta."""

from __future__ import annotations

from dataclasses import dataclass, field
import difflib
from pathlib import Path

from .ast_audit import python_ast_equal
from .fixes import fix_delta_held, fresh_check_results
from .state import _closed_rounds, is_failed_check, load_fix_base_links

MAX_SKIP_DELTA_LINES = 40
SKIP_REASON = 'mechanical-only, AST-equal'


@dataclass(frozen=True)
class DeltaAssessment:
    blocker: str | None
    round: int | None = None
    files: list[str] = field(default_factory=list)
    changed_lines: int = 0


def _changed_line_count(old_text: str, new_text: str) -> int:
    matcher = difflib.SequenceMatcher(
        None, old_text.splitlines(), new_text.splitlines(), autojunk=False
    )
    return sum(
        (old_end - old_start) + (new_end - new_start)
        for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes()
        if tag != 'equal'
    )


def _round_blocker(record: dict, findings: list[dict], last_fix: dict) -> str | None:
    if record.get('critical_count', 0) or record.get('major_count', 0):
        return 'round had a Critical or Major finding'
    if record.get('unmet_count', 0):
        return 'round had an unmet acceptance criterion'
    if last_fix.get('round') != record.get('round'):
        return 'no fixes recorded for the round'
    if last_fix.get('added_paths'):
        return 'fix delta adds a path'
    round_findings = [item for item in findings if item.get('round') == record['round']]
    if not round_findings:
        return 'round recorded no fix'
    for item in round_findings:
        if (
            item.get('disposition') != 'fixed'
            or item.get('classification') != 'mechanical'
        ):
            return f'finding {item.get("id")} is not a fixed mechanical fix'
    return None


def _path_blocker(old_path: Path, new_path: Path, rel_path: str) -> str | None:
    if new_path.is_symlink():
        return f'fix delta changes a symlink: {rel_path}'
    if not old_path.is_file():
        return f'fix delta adds a path: {rel_path}'
    if not new_path.is_file():
        return f'fix delta deletes a path: {rel_path}'
    if Path(rel_path).suffix != '.py':
        return f'no AST check for {rel_path}'
    return None


def assess_mechanical_delta(state: dict, findings: list[dict]) -> DeltaAssessment:
    """Check the closed round and its fix delta against every skip condition except checks."""
    closed = _closed_rounds(state)
    if not closed:
        return DeltaAssessment('no closed round')
    record = closed[-1]
    last_fix = state.get('last_fix') or {}
    blocker = _round_blocker(record, findings, last_fix)
    if blocker:
        return DeltaAssessment(blocker)
    fix_base_dir = record.get('fix_base_dir')
    if not fix_base_dir or not Path(fix_base_dir).is_dir():
        return DeltaAssessment('no fix base for the round')

    base_dir = Path(fix_base_dir)
    repo = state['repo']
    recorded_hashes = last_fix.get('file_sha256') or {}
    paths = sorted(recorded_hashes)
    if not paths:
        return DeltaAssessment('fix delta is empty')
    if not fix_delta_held(state):
        return DeltaAssessment('fix delta changed after record-fixes')
    links = load_fix_base_links(base_dir)

    changed_lines = 0
    for rel_path in paths:
        old_path = base_dir / rel_path
        new_path = Path(repo) / rel_path
        blocker = (
            f'fix delta changes a symlink: {rel_path}'
            if rel_path in links
            else _path_blocker(old_path, new_path, rel_path)
        )
        if blocker:
            return DeltaAssessment(blocker)
        try:
            old_text = old_path.read_text(encoding='utf-8')
            new_text = new_path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            return DeltaAssessment(f'fix delta is not UTF-8 text: {rel_path}')
        if not python_ast_equal(old_text, new_text):
            return DeltaAssessment(f'fix delta changes AST structure: {rel_path}')
        changed_lines += _changed_line_count(old_text, new_text)
    if changed_lines > MAX_SKIP_DELTA_LINES:
        return DeltaAssessment(
            f'fix delta changes {changed_lines} lines, limit {MAX_SKIP_DELTA_LINES}'
        )
    return DeltaAssessment(None, int(record['round']), paths, changed_lines)


def post_fix_checks_blocker(
    state: dict, supplied_checks: list[dict], engine_checks: list[dict]
) -> str | None:
    """Require a fresh post-fix check and no failed fresh one; a caller-supplied result without a matching log hash and a start after the last fix edit is not evidence."""
    check_results = fresh_check_results(state, supplied_checks) + engine_checks
    if not check_results:
        return 'no fresh post-fix check results'
    for item in check_results:
        if is_failed_check(item):
            return f'post-fix check failed: {item.get("command")}'
    return None
