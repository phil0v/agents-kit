import argparse
import math
import os
from pathlib import Path
import time

from .manifest_core import load_json_arg
from .state import (
    DEFAULT_CLOSEOUT_MODE,
    _apply_added_paths,
    _cleanup_worktree_if_active,
    _closed_rounds,
    _load_dispositions,
    _merge_check_results,
    _next_flow,
    _next_run_check,
    _normalize_added_arg,
    _normalize_repo_path,
    _read_json,
    _record_last_action,
    _state_paths,
    _write_json,
    auto_check_signals,
    check_started_after,
    execute_check_specs,
    load_fix_base_links,
    select_auto_checks,
    sha256_file,
)

VALID_CLASSIFICATIONS = frozenset({'mechanical', 'semantic'})
_SNIPPET_CONTEXT_LINES = 15
_SNIPPET_MAX_CHARS = 2048


def _normalized_text(value):
    if not isinstance(value, str):
        return ''
    return value.strip()


def _extract_code_snippet(repo_root, rel_path, line):
    if not repo_root or not rel_path or isinstance(line, bool):
        return None
    try:
        line_num = int(line)
    except (TypeError, ValueError):
        return None
    if line_num < 1:
        return None
    repo_real = Path(repo_root).resolve()
    target = (repo_real / rel_path).resolve()
    if not target.is_relative_to(repo_real) or not target.is_file():
        return None
    try:
        lines = target.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return None
    if not lines or line_num > len(lines):
        return None
    start = max(1, line_num - _SNIPPET_CONTEXT_LINES)
    end = min(len(lines), line_num + _SNIPPET_CONTEXT_LINES)
    rendered = '\n'.join(f'{num}: {lines[num - 1]}' for num in range(start, end + 1))
    return rendered[:_SNIPPET_MAX_CHARS]


def _link_finding_groups(findings):
    parent = list(range(len(findings)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_file = {}
    by_cause = {}
    for index, finding in enumerate(findings):
        file_path = _normalized_text(finding.get('file'))
        if file_path:
            union(by_file.setdefault(file_path, index), index)
        root_cause = _normalized_text(finding.get('root_cause'))
        if root_cause:
            union(by_cause.setdefault(root_cause, index), index)
    return [find(index) for index in range(len(findings))]


def _partition_worker_batches(findings, repo_root=None):
    if not findings:
        return []
    enriched = []
    for item in findings:
        if repo_root is not None and item.get('verified', True):
            snippet = _extract_code_snippet(
                repo_root, _normalized_text(item.get('file')), item.get('line')
            )
            if snippet is not None:
                item = {**item, 'snippet': snippet}
        enriched.append(item)

    roots = _link_finding_groups(enriched)
    grouped_findings = {}
    grouped_files = {}
    for root, finding in zip(roots, enriched):
        grouped_findings.setdefault(root, []).append(finding)
        files = grouped_files.setdefault(root, set())
        file_path = _normalized_text(finding.get('file'))
        if file_path:
            files.add(file_path)

    located = []
    unlocated_findings = []
    for root, items in grouped_findings.items():
        files = sorted(grouped_files[root])
        if files:
            located.append((files, items))
        else:
            unlocated_findings.extend(items)
    located.sort(key=lambda entry: entry[0][0])

    ordered = list(located)
    if unlocated_findings:
        ordered.append(([], unlocated_findings))
    return [
        {
            'batch_id': f'b{index}',
            'files': files,
            'findings': items,
        }
        for index, (files, items) in enumerate(ordered, start=1)
    ]


def _record_round_findings(results, dispositions, round_num):
    used_ids = {finding['id'] for finding in dispositions['findings']}
    used_ids.update(
        raw_finding['id']
        for result in results
        for raw_finding in result.get('findings') or []
        if raw_finding.get('id')
    )

    next_id = len(dispositions['findings']) + 1
    round_findings = []
    for result in results:
        group_id = result['group']
        for raw_finding in result.get('findings') or []:
            finding_id = raw_finding.get('id')
            if not finding_id:
                while f'F{next_id}' in used_ids:
                    next_id += 1
                finding_id = f'F{next_id}'
                used_ids.add(finding_id)
                next_id += 1
            entry = {
                'id': finding_id,
                'group': group_id,
                'round': round_num,
                'severity': raw_finding.get('severity', 'Minor'),
                'file': raw_finding.get('file'),
                'line': raw_finding.get('line'),
                'summary': raw_finding.get('summary') or raw_finding.get('title', ''),
                'standard': raw_finding.get('standard'),
                'root_cause': raw_finding.get('root_cause'),
                'classification': raw_finding.get('classification'),
                'disposition': raw_finding.get('disposition', 'open'),
            }
            dispositions['findings'].append(entry)
            round_findings.append(entry)
    return round_findings


def _validate_disposition_updates(updates, findings):
    if not isinstance(updates, list):
        raise ValueError('--dispositions must be a JSON list')
    by_id = {f['id']: f for f in findings}
    for update in updates:
        if not isinstance(update, dict):
            raise ValueError('each disposition update must be a JSON object')
        finding_id = update.get('id')
        if not isinstance(finding_id, str) or not finding_id.strip():
            raise ValueError('each disposition update requires a non-empty string id')
        if finding_id not in by_id:
            valid = ', '.join(sorted(by_id)[:20]) or 'none'
            raise ValueError(f'unknown finding id: {finding_id}; valid ids: {valid}')
        classification = update.get('classification')
        if classification is not None and (
            not isinstance(classification, str)
            or classification not in VALID_CLASSIFICATIONS
        ):
            raise ValueError(
                f'invalid classification for {finding_id}: {classification!r}'
            )
    return updates


def _apply_disposition_updates(updates, dispositions):
    by_id = {f['id']: f for f in dispositions['findings']}
    updated_ids = set()
    for update in updates:
        target = by_id[update['id']]
        for key in ('root_cause', 'classification', 'disposition'):
            if key in update:
                target[key] = update[key]
        updated_ids.add(update['id'])
    return updated_ids


def _derive_fix_changed_files(state):
    closed = _closed_rounds(state)
    round_record = closed[-1] if closed else None
    fix_base_dir = round_record.get('fix_base_dir') if round_record else None
    if not fix_base_dir:
        return set()
    base_dir = Path(fix_base_dir)
    if not base_dir.is_dir():
        return set()

    repo_root = Path(state['repo'])
    changed = set()
    copied_paths = set()
    for copied_file in base_dir.rglob('*'):
        if not copied_file.is_file():
            continue
        rel_path = copied_file.relative_to(base_dir).as_posix()
        copied_paths.add(rel_path)
        current = repo_root / rel_path
        if (
            not os.path.lexists(current)
            or os.path.islink(current)
            or not current.is_file()
            or current.read_bytes() != copied_file.read_bytes()
        ):
            changed.add(rel_path)

    links = load_fix_base_links(base_dir)
    for rel_path, target in links.items():
        current = repo_root / rel_path
        if not os.path.islink(current) or os.readlink(current) != target:
            changed.add(rel_path)

    capture_scope_path = round_record.get('capture_scope_path')
    if capture_scope_path and Path(capture_scope_path).is_file():
        capture_scope = _read_json(capture_scope_path, 'capture scope')
        for rel_path in capture_scope:
            if rel_path in copied_paths or rel_path in links:
                continue
            if os.path.lexists(repo_root / rel_path):
                changed.add(rel_path)
    return changed


def fix_delta_hashes(repo, paths):
    """Hash each fix-delta path so a later verification skip can prove the tree held."""
    root = Path(repo)
    return {
        rel_path: sha256_file(root / rel_path)
        if os.path.lexists(root / rel_path)
        else None
        for rel_path in paths
    }


def fix_delta_held(state):
    """Return True when no fix-delta path changed after record-fixes and no other path changed since the fix base."""
    recorded = (state.get('last_fix') or {}).get('file_sha256') or {}
    return fix_delta_hashes(
        state['repo'], sorted(recorded)
    ) == recorded and _derive_fix_changed_files(state) <= set(recorded)


def _newest_fix_delta_write_ns(repo, rel_paths):
    """Return the newest mtime among the fix-delta paths; a deleted path counts by its nearest present parent directory."""
    repo_root = Path(repo)
    newest_ns = 0
    for rel_path in rel_paths:
        path = repo_root / rel_path
        while not os.path.lexists(path) and path != repo_root:
            path = path.parent
        newest_ns = max(newest_ns, os.lstat(path).st_mtime_ns)
    return newest_ns


def fresh_check_results(state, check_results):
    """Return each caller-supplied check result that proves a run started after record-fixes and the last fix-delta write."""
    last_fix = state.get('last_fix') or {}
    recorded_ns = last_fix.get('recorded_ns')
    if not isinstance(recorded_ns, int):
        return []
    try:
        newest_write_ns = _newest_fix_delta_write_ns(
            state['repo'], last_fix.get('file_sha256') or {}
        )
    except OSError:
        return []
    since_ns = max(recorded_ns, newest_write_ns)
    return [item for item in check_results if check_started_after(item, since_ns)]


def _record_last_fix(state, added_paths, changed_files, check_results):
    previous = state.get('last_fix') or {}
    same_round = previous.get('round') == state['round']
    prior = set(previous.get('added_paths') or ()) if same_round else set()
    state['last_fix'] = {
        'round': state['round'],
        'added_paths': sorted(prior | added_paths),
        'file_sha256': fix_delta_hashes(state['repo'], changed_files),
        'check_results': check_results,
        'recorded_ns': time.time_ns(),
    }


def _should_end_after_fixes(state):
    closed_rounds = _closed_rounds(state)
    if not closed_rounds:
        return False
    if closed_rounds[-1].get('action') == 'fix_terminal':
        return True
    run_mode = state.get('mode') or DEFAULT_CLOSEOUT_MODE
    return run_mode == 'fast' and not any(
        record.get('critical_count', 0) > 0 or record.get('unmet_count', 0) > 0
        for record in closed_rounds
    )


def _parse_worker_telemetry(args):
    worker_seconds = getattr(args, 'worker_seconds', None)
    if worker_seconds is not None:
        if (
            isinstance(worker_seconds, bool)
            or not math.isfinite(worker_seconds)
            or worker_seconds < 0
        ):
            raise ValueError('--worker-seconds must be a finite non-negative number')
        worker_seconds = float(worker_seconds)

    worker_tool_calls = getattr(args, 'worker_tool_calls', None)
    if worker_tool_calls is not None:
        if isinstance(worker_tool_calls, bool) or worker_tool_calls < 0:
            raise ValueError('--worker-tool-calls must be a non-negative integer')
    return worker_seconds, worker_tool_calls


def cmd_record_fixes(args):
    worker_seconds, worker_tool_calls = _parse_worker_telemetry(args)

    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    dispositions = _load_dispositions(dispositions_path)

    updates = None
    if args.dispositions is not None:
        raw_dispositions = load_json_arg(args.dispositions, '--dispositions')
        if isinstance(raw_dispositions, dict) and isinstance(
            raw_dispositions.get('dispositions'), list
        ):
            raw_dispositions = raw_dispositions['dispositions']
        updates = _validate_disposition_updates(
            raw_dispositions,
            dispositions['findings'],
        )

    added_paths = set()
    if args.added is not None:
        raw_added = _normalize_added_arg(load_json_arg(args.added, '--added'))
        _apply_added_paths(state, raw_added)
        added_paths = {_normalize_repo_path(p) for p in raw_added}

    explicit_changed = set()
    if args.changed_files is not None:
        raw_changed = load_json_arg(args.changed_files, '--changed-files')
        if not isinstance(raw_changed, list):
            raise ValueError('--changed-files must be a JSON list')
        explicit_changed = {_normalize_repo_path(p) for p in raw_changed}

    derived_changed = _derive_fix_changed_files(state)
    changed_files = sorted(derived_changed | explicit_changed | added_paths)

    updated_ids = set()
    findings_fixed = 0
    findings_declined = 0
    if updates is not None:
        updated_ids = _apply_disposition_updates(updates, dispositions)
        findings_fixed = sum(
            1
            for item in updates
            if str(item.get('disposition') or '').strip().lower() == 'fixed'
        )
        findings_declined = sum(
            1
            for item in updates
            if str(item.get('disposition') or '').strip().lower() == 'declined'
        )
        _write_json(dispositions_path, dispositions)

    post_fix_checks = []
    if getattr(args, 'check_results', None) is not None:
        raw_check_results = load_json_arg(args.check_results, '--check-results')
        post_fix_checks = _merge_check_results(state, raw_check_results)

    _record_last_fix(state, added_paths, changed_files, post_fix_checks)
    state['last_fix_changed_files'] = changed_files
    state['fix_changed_files'] = sorted(
        set(state.get('fix_changed_files', [])) | set(changed_files)
    )
    if worker_seconds is not None or worker_tool_calls is not None:
        entry = {'round': state['round']}
        if worker_seconds is not None:
            entry['worker_seconds'] = worker_seconds
        if worker_tool_calls is not None:
            entry['worker_tool_calls'] = worker_tool_calls
        state.setdefault('worker_telemetry', []).append(entry)

    ends_after_fixes = _should_end_after_fixes(state)
    regression_payload = None
    if ends_after_fixes and state.get('verify_regression'):
        # No later prepare-round re-evaluates regression on this terminal path.
        from .rounds import decorative_stop_output, is_decorative, run_state_regression

        vr_entry, regression_payload = run_state_regression(
            state,
            run_dir,
            f'round-{state["round"]}-fixes-verify-regression.json',
            sorted(
                set(state.get('round_scope') or ()) | set(state['fix_changed_files'])
            ),
            state.get('current_baseline') or state.get('baseline'),
            {'AGENTS_RUN_ID': state['run_id']},
        )
        if is_decorative(regression_payload):
            _cleanup_worktree_if_active(state)
            _record_last_action(state, 'stop_decorative_tests')
            _write_json(state_path, state)
            return decorative_stop_output(
                regression_payload,
                vr_entry['log_path'],
                round=state['round'],
                changed_files=changed_files,
                check_results=[vr_entry],
            )
    elif changed_files:
        # prepare-round re-runs regression verification on the changed tree.
        state.pop('regression_verification', None)

    if ends_after_fixes:
        action = 'checks_and_ready'
        next_step = _next_run_check(state['repo'], state['run_id'], run_dir=run_dir)
    else:
        action = 'checks_and_prepare_final'
        next_step = _next_run_check(
            state['repo'],
            state['run_id'],
            then=_next_flow('prepare-round', run_dir),
            run_dir=run_dir,
        )
    _record_last_action(state, action, next_step)
    _write_json(state_path, state)

    latest_round = state['round']
    candidates = [
        f
        for f in dispositions['findings']
        if f.get('round') == latest_round or f['id'] in updated_ids
    ]
    all_mechanical = bool(candidates) and all(
        f.get('classification') == 'mechanical' for f in candidates
    )

    result = {
        'action': action,
        'changed_files': changed_files,
        'all_mechanical': all_mechanical,
        'dispositions_path': str(dispositions_path),
        'dispositions_sha256': sha256_file(dispositions_path),
        'next': next_step,
    }
    if regression_payload is not None:
        result['regression_verification'] = regression_payload
    if worker_seconds is not None:
        result['worker_seconds'] = worker_seconds
    if worker_tool_calls is not None:
        result['worker_tool_calls'] = worker_tool_calls
    if updates is not None:
        result['findings_fixed'] = findings_fixed
        result['findings_declined'] = findings_declined
    if getattr(args, 'prepare_next', False) and action == 'checks_and_prepare_final':
        from .rounds import cmd_prepare_round

        prepared = cmd_prepare_round(
            argparse.Namespace(
                run_dir=str(run_dir),
                round_kind=None,
                added=None,
                changed_since_last=getattr(args, 'changed_since_last', None),
                full_scope=getattr(args, 'full_scope', False),
                check_results=None,
                check=getattr(args, 'check', []),
                auto_checks=getattr(args, 'auto_checks', False),
                async_checks=getattr(args, 'async_checks', False),
                lenses=getattr(args, 'lenses', False),
                auto_lenses=getattr(args, 'auto_lenses', False),
            )
        )
        combined = {**prepared, 'fixes': result}
        for key in (
            'worker_seconds',
            'worker_tool_calls',
            'findings_fixed',
            'findings_declined',
        ):
            if key in result:
                combined[key] = result[key]
        return combined

    check_specs = list(getattr(args, 'check', None) or [])
    run_env = {'AGENTS_RUN_ID': state['run_id']}
    if getattr(args, 'auto_checks', False):
        target_paths = changed_files or state.get('round_scope') or []
        auto_selection = select_auto_checks(
            state['repo'], target_paths, run_env=run_env
        )
        check_specs.extend(auto_selection['checks'])
        result['auto_checks'] = auto_check_signals(auto_selection)
    if check_specs:
        inline_checks, launched = execute_check_specs(
            state['repo'],
            state['run_id'],
            run_dir,
            state,
            check_specs,
            bool(getattr(args, 'async_checks', False)),
            run_env=run_env,
        )
        state['last_fix']['check_results'].extend(inline_checks)
        _write_json(state_path, state)
        if launched:
            result['async_checks'] = launched
        else:
            result['check_results'] = inline_checks
    return result
