#!/usr/bin/env python3
"""Verify review findings against repository files and bounds; optionally emit SARIF."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

_SEVERITY_RANK = {
    'critical': 0,
    'major': 1,
    'minor': 2,
    'nit': 3,
}

_SARIF_LEVEL = {
    'critical': 'error',
    'major': 'warning',
    'minor': 'note',
    'nit': 'note',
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


def _dedup_signature(finding):
    rel_path = _norm_key_text(finding.get('file'))
    root_cause = _norm_key_text(finding.get('root_cause'))
    if root_cause and root_cause not in ('none', 'n/a', 'unknown'):
        return ('root_cause', rel_path, root_cause)
    summary = _norm_key_text(finding.get('summary') or finding.get('title'))
    return ('location', rel_path, finding.get('line'), summary[:120])


def verify_and_deduplicate(findings, repo_root, deduplicate=True):
    repo_real = Path(repo_root).resolve()
    line_cache = {}
    checked = [verify_finding(item, repo_real, line_cache) for item in (findings or [])]
    removed_duplicates = 0
    if deduplicate:
        by_sig = {}
        order = []
        for item in checked:
            sig = _dedup_signature(item)
            rank = _SEVERITY_RANK.get(
                _norm_key_text(item.get('severity')) or 'minor', 9
            )
            if sig not in by_sig:
                by_sig[sig] = (rank, item)
                order.append(sig)
            else:
                removed_duplicates += 1
                prev_rank, _ = by_sig[sig]
                if rank < prev_rank:
                    by_sig[sig] = (rank, item)
        checked = [by_sig[sig][1] for sig in order]
    verified = [item for item in checked if item.get('verified')]
    unverified = [item for item in checked if not item.get('verified')]
    return {
        'findings': checked,
        'verified': verified,
        'unverified': unverified,
        'stats': {
            'total': len(findings or []),
            'verified': len(verified),
            'unverified': len(unverified),
            'deduplicated': removed_duplicates,
        },
    }


def render_sarif(findings):
    results = []
    for item in findings:
        severity = _norm_key_text(item.get('severity')) or 'minor'
        message = item.get('summary') or item.get('title') or 'Review finding'
        result = {
            'ruleId': str(item.get('standard') or item.get('id') or 'code-review'),
            'level': _SARIF_LEVEL.get(severity, 'note'),
            'message': {'text': message},
            'properties': {
                'verified': bool(item.get('verified')),
                'verification_note': item.get('verification_note', ''),
                'severity': severity,
            },
        }
        rel_path = item.get('file')
        if isinstance(rel_path, str) and rel_path.strip():
            location = {
                'physicalLocation': {
                    'artifactLocation': {'uri': rel_path},
                }
            }
            line = item.get('line')
            if line is not None and not isinstance(line, bool):
                try:
                    line_num = int(line)
                except (TypeError, ValueError):
                    line_num = None
                if line_num is not None and line_num >= 1:
                    location['physicalLocation']['region'] = {'startLine': line_num}
            result['locations'] = [location]
        results.append(result)
    return {
        '$schema': 'https://json.schemastore.org/sarif-2.1.0.json',
        'version': '2.1.0',
        'runs': [
            {
                'tool': {'driver': {'name': 'code-reviewer'}},
                'results': results,
            }
        ],
    }


def _load_findings(spec):
    if spec == '-':
        raw = json.load(sys.stdin)
    elif spec.startswith('@'):
        raw = json.loads(Path(spec[1:]).read_text(encoding='utf-8'))
    else:
        path = Path(spec)
        try:
            is_file = path.is_file()
        except (OSError, ValueError):
            is_file = False
        if is_file:
            raw = json.loads(path.read_text(encoding='utf-8'))
        else:
            raw = json.loads(spec)
    if isinstance(raw, dict) and isinstance(raw.get('findings'), list):
        return raw['findings']
    if isinstance(raw, list):
        return raw
    raise ValueError('findings payload must be a JSON list or {"findings": [...]}')


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Verify finding file/line references and optionally deduplicate or render SARIF.'
    )
    parser.add_argument('--repo', default='.', type=Path)
    parser.add_argument('--findings', required=True)
    parser.add_argument('--format', choices=('json', 'sarif'), default='json')
    parser.add_argument('--no-dedup', action='store_true')
    args = parser.parse_args(argv)
    try:
        items = _load_findings(args.findings)
        report = verify_and_deduplicate(items, args.repo, deduplicate=not args.no_dedup)
        payload = render_sarif(report['findings']) if args.format == 'sarif' else report
        sys.stdout.write(json.dumps(payload, ensure_ascii=True, indent=2) + '\n')
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
