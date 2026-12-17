"""Mechanical verification and root-cause deduplication for review findings."""

import os
from pathlib import Path
import re

_SEVERITY_RANK = {
    'critical': 0,
    'major': 1,
    'minor': 2,
    'nit': 3,
}


def _norm_key_text(value):
    if not isinstance(value, str):
        return ''
    return re.sub(r'\s+', ' ', value.strip().lower())


def _safe_line_count(repo_real, rel_path, cache):
    if not isinstance(rel_path, str) or not rel_path.strip():
        return ('missing_path', None)
    if rel_path in cache:
        return cache[rel_path]
    candidate = repo_real / rel_path
    try:
        resolved = candidate.resolve()
    except OSError:
        cache[rel_path] = ('outside', None)
        return cache[rel_path]
    if not resolved.is_relative_to(repo_real):
        cache[rel_path] = ('outside', None)
        return cache[rel_path]
    if not os.path.lexists(candidate):
        cache[rel_path] = ('not_found', None)
        return cache[rel_path]
    if not resolved.is_file():
        cache[rel_path] = ('not_file', None)
        return cache[rel_path]
    try:
        with resolved.open('r', encoding='utf-8', errors='replace') as handle:
            line_count = sum(1 for _ in handle)
    except OSError:
        cache[rel_path] = ('unreadable', None)
        return cache[rel_path]
    cache[rel_path] = ('ok', max(line_count, 1))
    return cache[rel_path]


def verify_finding(finding, repo_real, line_cache):
    """Annotate one finding with verified (bool) and verification_note."""
    entry = dict(finding)
    rel_path = entry.get('file')
    line = entry.get('line')
    if rel_path is None or rel_path == '':
        if line is not None:
            entry['verified'] = False
            entry['verification_note'] = 'line number given without file path'
        else:
            entry['verified'] = True
            entry['verification_note'] = 'no file path specified'
        return entry

    status, total_lines = _safe_line_count(repo_real, rel_path, line_cache)
    if status == 'missing_path':
        entry['verified'] = False
        entry['verification_note'] = 'missing or blank file path'
        return entry
    if status == 'outside':
        entry['verified'] = False
        entry['verification_note'] = 'file path escapes repository'
        return entry
    if status == 'not_found':
        entry['verified'] = False
        entry['verification_note'] = 'file not found on disk'
        return entry
    if status in ('not_file', 'unreadable'):
        entry['verified'] = False
        entry['verification_note'] = f'file {status.replace("_", " ")}'
        return entry

    if line is not None:
        if isinstance(line, bool):
            entry['verified'] = False
            entry['verification_note'] = 'invalid boolean line number'
            return entry
        try:
            line_num = int(line)
        except (TypeError, ValueError):
            entry['verified'] = False
            entry['verification_note'] = f'non-integer line number: {line!r}'
            return entry
        if line_num < 1 or line_num > total_lines:
            entry['verified'] = False
            entry['verification_note'] = (
                f'line {line_num} out of bounds (file has {total_lines} lines)'
            )
            return entry

    entry['verified'] = True
    entry['verification_note'] = 'ok'
    return entry


def verify_findings(findings, repo_root):
    """Verify file existence and line bounds for every finding."""
    repo_real = Path(repo_root).resolve()
    line_cache = {}
    return [verify_finding(item, repo_real, line_cache) for item in (findings or [])]


def _dedup_signature(finding):
    rel_path = _norm_key_text(finding.get('file'))
    root_cause = _norm_key_text(finding.get('root_cause'))
    if root_cause and root_cause not in ('none', 'n/a', 'unknown'):
        return ('root_cause', rel_path, root_cause)
    summary = _norm_key_text(finding.get('summary') or finding.get('title'))
    line = finding.get('line')
    return ('location', rel_path, line, summary[:120])


def deduplicate_findings(findings):
    """Merge duplicate findings sharing root cause or file/line/summary, keeping higher severity."""
    by_sig = {}
    order = []
    for item in findings or []:
        sig = _dedup_signature(item)
        rank = _SEVERITY_RANK.get(_norm_key_text(item.get('severity')) or 'minor', 9)
        if sig not in by_sig:
            by_sig[sig] = (rank, dict(item))
            order.append(sig)
            continue
        prev_rank, prev = by_sig[sig]
        if rank < prev_rank:
            by_sig[sig] = (rank, dict(item))
        elif prev.get('group') and item.get('group') and prev['group'] != item['group']:
            aliases = list(prev.get('also_reported_by') or [])
            if item['group'] not in aliases:
                aliases.append(item['group'])
            prev['also_reported_by'] = aliases
    return [by_sig[sig][1] for sig in order]
