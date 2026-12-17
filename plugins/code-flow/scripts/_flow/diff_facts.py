"""Extract structural facts (removed symbols, residual refs, changed defs) from diffs."""

from pathlib import Path
import re
import subprocess

from .ast_audit import audit_python_diff, is_excluded_rel

_DIFF_FILE_RE = re.compile(r'^\+\+\+ b/(.+)$')
_DIFF_OLD_FILE_RE = re.compile(r'^--- a/(.+)$')
_SYMBOL_DEF_PATTERNS = (
    re.compile(r'^(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\('),
    re.compile(r'^class\s+([A-Za-z_][A-Za-z0-9_]*)\b'),
    re.compile(
        r'^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\('
    ),
    re.compile(r'^(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b'),
    re.compile(
        r'^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)\s*=>|function\b)'
    ),
    re.compile(r'^func\s+(?:\([^)]+\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\('),
    re.compile(r'^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b'),
    re.compile(r'^(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]'),
    re.compile(r'^(?:pub\s+)?(?:struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)\b'),
)

_MAX_SYMBOLS = 30


def match_symbol_def(code_line):
    stripped = code_line.strip()
    if not stripped or stripped.startswith(('#', '//', '/*', '*')):
        return None
    for pattern in _SYMBOL_DEF_PATTERNS:
        match = pattern.match(stripped)
        if match:
            return match.group(1)
    return None


def find_residual_refs(
    repo_root, removed_symbols, max_refs_per_symbol, include_untracked=False
):
    if not repo_root or not removed_symbols:
        return {}
    root = Path(repo_root)
    if not (root / '.git').exists():
        return {}
    ordered = sorted(removed_symbols)[:_MAX_SYMBOLS]
    cmd = ['git', '-C', str(root), 'grep', '-n', '-I', '-F', '-w']
    if include_untracked:
        cmd.append('--untracked')
    for sym in ordered:
        cmd.extend(['-e', sym])
    cmd.append('--')
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if result.returncode not in (0, 1):
        return {}
    patterns = {
        sym: re.compile(rf'(?<![A-Za-z0-9_]){re.escape(sym)}(?![A-Za-z0-9_])')
        for sym in ordered
    }
    refs = {sym: [] for sym in ordered}
    for raw_line in result.stdout.splitlines():
        parts = raw_line.split(':', 2)
        if len(parts) < 3:
            continue
        rel_path, line_no, text = parts[0], parts[1], parts[2].strip()
        if is_excluded_rel(rel_path):
            continue
        for sym, pattern in patterns.items():
            if len(refs[sym]) >= max_refs_per_symbol:
                continue
            if pattern.search(text):
                refs[sym].append(
                    {'path': rel_path, 'line': line_no, 'snippet': text[:120]}
                )
    return {sym: items for sym, items in refs.items() if items}


def extract_diff_facts(
    diff_text, repo_root=None, max_refs_per_symbol=5, baseline='HEAD'
):
    """Extract removed symbols, residual repo references, changed defs, and AST findings."""
    if not diff_text:
        return {
            'removed_symbols': [],
            'changed_definitions': [],
            'residual_references': {},
        }
    current_file = None
    removed_defs = {}
    added_defs = {}
    for line in diff_text.splitlines():
        if line.startswith('diff --git '):
            current_file = None
            continue
        match_new = _DIFF_FILE_RE.match(line)
        if match_new:
            candidate = match_new.group(1)
            if candidate != '/dev/null':
                current_file = candidate
            continue
        match_old = _DIFF_OLD_FILE_RE.match(line)
        if match_old:
            if current_file is None and match_old.group(1) != '/dev/null':
                current_file = match_old.group(1)
            continue
        if line.startswith('@@') or line.startswith('---') or line.startswith('+++'):
            continue
        if not current_file or is_excluded_rel(current_file):
            continue
        if line.startswith('-'):
            sym = match_symbol_def(line[1:])
            if sym and len(sym) >= 3:
                removed_defs.setdefault(sym, set()).add(current_file)
        elif line.startswith('+'):
            sym = match_symbol_def(line[1:])
            if sym and len(sym) >= 3:
                added_defs.setdefault(sym, set()).add(current_file)

    purely_removed = sorted(set(removed_defs) - set(added_defs))
    changed_defs = []
    for sym in sorted(added_defs):
        for rel_path in sorted(added_defs[sym]):
            changed_defs.append({'symbol': sym, 'path': rel_path})

    residual_refs = find_residual_refs(
        repo_root, purely_removed, max_refs_per_symbol=max_refs_per_symbol
    )
    removed_entries = [
        {'symbol': sym, 'files': sorted(removed_defs[sym])}
        for sym in purely_removed[:_MAX_SYMBOLS]
    ]
    ast_findings = audit_python_diff(
        diff_text,
        repo_root=repo_root,
        baseline=baseline,
        max_findings=_MAX_SYMBOLS,
    )
    return {
        'removed_symbols': removed_entries,
        'changed_definitions': changed_defs[:_MAX_SYMBOLS],
        'residual_references': residual_refs,
        'ast_findings': ast_findings,
    }


def render_diff_facts_markdown(facts):
    """Render diff facts as a compact Markdown section, or empty string if empty."""
    removed = facts.get('removed_symbols') or []
    changed = facts.get('changed_definitions') or []
    residual = facts.get('residual_references') or {}
    ast_findings = facts.get('ast_findings') or []
    if not removed and not changed and not residual and not ast_findings:
        return ''
    lines = ['## Diff facts', '']
    if removed:
        formatted = ', '.join(
            f'`{item["symbol"]}` ({", ".join(item["files"][:2])})'
            for item in removed[:15]
        )
        lines.append(f'- Removed symbol definitions: {formatted}')
    if residual:
        lines.append('- Residual references to removed symbols:')
        for sym in sorted(residual)[:15]:
            locs = ', '.join(
                f'`{ref["path"]}:{ref["line"]}`' for ref in residual[sym][:5]
            )
            lines.append(f'  - `{sym}` -> {locs}')
    if changed:
        formatted = ', '.join(
            f'`{item["symbol"]}` (`{item["path"]}`)' for item in changed[:15]
        )
        lines.append(f'- Added or modified definitions: {formatted}')
    if ast_findings:
        lines.append('- Python AST findings:')
        for finding in ast_findings[:15]:
            lines.append(
                f'  - `[{finding.get("kind", "ast")}]` '
                f'`{finding.get("file", "")}:{finding.get("line", "")}`: '
                f'{finding.get("summary", "")}'
            )
    return '\n'.join(lines)
