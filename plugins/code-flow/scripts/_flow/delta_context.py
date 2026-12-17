"""Bound a fix-delta review to its hunks, the symbols they touch, and their callers."""

from __future__ import annotations

import ast
from pathlib import Path
import re

from .diff_facts import find_residual_refs, match_symbol_def
from .diff_format import (
    BINARY_DIFF_LINE,
    NULL_DIFF_LABEL,
    has_lone_carriage_return,
    split_lines_at_newline,
)

DELTA_SCOPE = 'delta'
WHOLE_FILE_SCOPE = 'whole-file'
MODULE_SYMBOL = '<module>'
MAX_CALLER_REFS = 5
MIN_CALLER_NAME_LENGTH = 3
_LONE_CARRIAGE_RETURN_REASON = (
    'fix delta holds a lone carriage return, which ast counts as a line break'
)

_HUNK_RE = re.compile(r'^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
_NEW_FILE_RE = re.compile(r'^\+\+\+ b/(.+)$')
_PYTHON_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _whole_file(reason):
    return {'review_scope': WHOLE_FILE_SCOPE, 'reason': reason}


def _unbounded_reason(diff_text):
    if diff_text is None:
        return 'fix delta exceeds the inline diff limit'
    if not diff_text.strip():
        return 'fix delta is empty'
    for line in split_lines_at_newline(diff_text):
        line = line.rstrip('\n')
        if line == BINARY_DIFF_LINE:
            return 'fix delta is not text'
        if line in (f'--- {NULL_DIFF_LABEL}', f'+++ {NULL_DIFF_LABEL}'):
            return 'fix delta adds, deletes, or renames a path'
    if has_lone_carriage_return(diff_text):
        return _LONE_CARRIAGE_RETURN_REASON
    return None


def _changed_lines_by_path(diff_text):
    changed = {}
    current = None
    new_line = 0
    old_left = new_left = 0
    for line in split_lines_at_newline(diff_text):
        if line.startswith('\\'):
            continue
        if old_left > 0 or new_left > 0:
            if line.startswith('+'):
                current.add(new_line)
                new_line += 1
                new_left -= 1
            elif line.startswith('-'):
                current.add(max(new_line, 1))
                old_left -= 1
            elif line.startswith(' '):
                new_line += 1
                old_left -= 1
                new_left -= 1
            continue
        header = _NEW_FILE_RE.match(line)
        if header:
            current = changed.setdefault(header.group(1), set())
            continue
        hunk = _HUNK_RE.match(line)
        if hunk and current is not None:
            old_count, start, new_count = hunk.groups()
            new_line = int(start)
            old_left = 1 if old_count is None else int(old_count)
            new_left = 1 if new_count is None else int(new_count)
    return changed


def _python_definitions(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    spans = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _PYTHON_DEFS):
                name = f'{prefix}{child.name}'
                spans.append((child.lineno, child.end_lineno or child.lineno, name))
                visit(child, f'{name}.')
            else:
                visit(child, prefix)

    visit(tree, '')
    return spans


def _enclosing_python_symbol(spans, line):
    containing = [span for span in spans if span[0] <= line <= span[1]]
    if not containing:
        return MODULE_SYMBOL, None
    start, _, name = max(containing, key=lambda span: span[0])
    return name, start


def _enclosing_regex_symbol(lines, line):
    for index in range(min(line, len(lines)) - 1, -1, -1):
        name = match_symbol_def(lines[index])
        if name:
            return name, index + 1
    return MODULE_SYMBOL, None


def _touched_symbols(rel_path, text, changed_lines):
    spans = _python_definitions(text) if rel_path.endswith('.py') else None
    lines = split_lines_at_newline(text)
    touched = {}
    for line in sorted(changed_lines):
        if spans is not None:
            name, start = _enclosing_python_symbol(spans, line)
        else:
            name, start = _enclosing_regex_symbol(lines, line)
        touched.setdefault(name, start)
    return [
        {'path': rel_path, 'symbol': name, 'line': start}
        for name, start in sorted(touched.items(), key=lambda item: item[1] or 0)
    ]


def _callers(repo, symbols):
    names = {
        item['symbol'].rsplit('.', 1)[-1]
        for item in symbols
        if item['symbol'] != MODULE_SYMBOL
    }
    names = {name for name in names if len(name) >= MIN_CALLER_NAME_LENGTH}
    definitions = {
        (item['path'], str(item['line'])) for item in symbols if item['line']
    }
    refs = find_residual_refs(repo, names, MAX_CALLER_REFS, include_untracked=True)
    callers = {}
    for name, hits in refs.items():
        kept = [hit for hit in hits if (hit['path'], hit['line']) not in definitions]
        if kept:
            callers[name] = kept
    return callers


def bound_fix_delta(diff_text, repo, symlink_paths, assigned_paths):
    """Return a delta review context, or a whole-file fallback with its reason."""
    reason = _unbounded_reason(diff_text)
    if reason:
        return _whole_file(reason)
    changed = _changed_lines_by_path(diff_text)
    unreviewed = sorted(path for path in assigned_paths if not changed.get(path))
    if unreviewed:
        return _whole_file(
            f'assigned path has no fix-delta hunk: {", ".join(unreviewed)}'
        )
    repo_root = Path(repo)
    symbols = []
    for rel_path, changed_lines in sorted(changed.items()):
        current = repo_root / rel_path
        if rel_path in symlink_paths or current.is_symlink():
            return _whole_file(f'fix delta changes a symlink: {rel_path}')
        try:
            text = current.read_bytes().decode('utf-8')
        except (OSError, UnicodeDecodeError):
            return _whole_file(f'fix delta file is not readable text: {rel_path}')
        if has_lone_carriage_return(text):
            return _whole_file(f'{_LONE_CARRIAGE_RETURN_REASON}: {rel_path}')
        symbols.extend(_touched_symbols(rel_path, text, changed_lines))
    return {
        'review_scope': DELTA_SCOPE,
        'touched_symbols': symbols,
        'callers': _callers(repo, symbols),
    }
