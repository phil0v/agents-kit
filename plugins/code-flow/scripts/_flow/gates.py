from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sys

from .state import (
    SCRIPTS_DIR,
    _normalize_repo_path,
    _read_json,
    _state_paths,
    _write_json,
    run_script,
)

RECOGNIZED_ACCEPTANCE_STATUSES = frozenset(
    {
        'proven by test',
        'met, untested',
        'unmet',
        'not reached',
        'blocked',
    }
)


@lru_cache(maxsize=None)
def _load_sibling_module(filename):
    path = SCRIPTS_DIR / filename
    name = f'_flow_{path.stem.replace("-", "_")}'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _style_gate_reusable(gate_path, repo, existing_paths, run_env):
    if not gate_path.is_file():
        return False, None
    try:
        report = json.loads(gate_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return False, None
    if not isinstance(report, dict) or report.get('deadline_exceeded'):
        return False, None
    fingerprint_result = run_script(
        'style-gate.py', ['--fingerprint', '--repo', repo], env=run_env
    )
    if fingerprint_result.returncode != 0:
        return False, None
    try:
        fingerprint_data = json.loads(fingerprint_result.stdout)
    except json.JSONDecodeError:
        return False, None
    if report.get('gate_fingerprint') != fingerprint_data:
        return False, None

    role_profile_mod = _load_sibling_module('role-profile.py')
    files = report.get('files')
    if not isinstance(files, list):
        return False, None
    by_path = {
        record.get('path'): record
        for record in files
        if isinstance(record, dict) and record.get('path')
    }
    if set(by_path) != set(existing_paths):
        return False, None
    for rel_path in existing_paths:
        record = by_path[rel_path]
        if not role_profile_mod.clean_record(record, Path(repo)):
            return False, None
    return True, report


def _collect_gate_diagnostics(report):
    diagnostics = []
    for record in report.get('files', []):
        rel_path = record.get('path')
        for tool in record.get('tools', []):
            if (
                tool.get('diagnostics')
                or tool.get('timed_out')
                or (not tool.get('skipped') and tool.get('exit_status', 0) != 0)
            ):
                diagnostics.append(
                    {
                        'path': rel_path,
                        'tool': tool.get('tool'),
                        'exit_status': tool.get('exit_status'),
                        'timed_out': bool(tool.get('timed_out')),
                        'diagnostics': tool.get('diagnostics', []),
                    }
                )
    return diagnostics


def _run_or_reuse_style_gate(run_dir, state, existing_paths, dispatch_scope, run_env):
    gate_path = run_dir / 'style-gate.json'
    if not existing_paths:
        return None, True, False, None

    reusable, report = _style_gate_reusable(
        gate_path, state['repo'], existing_paths, run_env
    )
    if not reusable:
        files_json = run_dir / 'style-gate-files.json'
        _write_json(files_json, existing_paths)
        result = run_script(
            'style-gate.py',
            ['--repo', state['repo'], '--files-from', str(files_json)],
            env=run_env,
        )
        if result.returncode == 2:
            raise ValueError(f'style-gate.py failed: {result.stdout or result.stderr}')
        gate_path.write_text(result.stdout, encoding='utf-8')
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise ValueError(f'invalid style-gate output: {error}') from error
        diagnostics = _collect_gate_diagnostics(report)
        if result.returncode != 0 or diagnostics or report.get('deadline_exceeded'):
            return (
                {
                    'action': 'fix_style_gate',
                    'gate_report_path': str(gate_path),
                    'exit_status': result.returncode,
                    'deadline_exceeded': bool(report.get('deadline_exceeded')),
                    'diagnostics': diagnostics,
                },
                False,
                False,
                gate_path,
            )

    dispatch_set = set(dispatch_scope)
    files = [
        record
        for record in report.get('files', [])
        if isinstance(record, dict) and record.get('path') in dispatch_set
    ]
    documentation_only = all(not record.get('tools') for record in files)
    role_profile_mod = _load_sibling_module('role-profile.py')
    verified = role_profile_mod.gate_report_verified(gate_path, Path(state['repo']))
    return None, documentation_only, verified, gate_path


def _check_coverage_gate(round_groups, by_group):
    gaps = []
    for group_id, group in sorted(round_groups.items()):
        assigned = set(group['paths'])
        result = by_group.get(group_id)
        if result is None:
            gaps.append(
                {
                    'group': group_id,
                    'reason': 'missing_result',
                    'missing': sorted(assigned),
                    'unexpected': [],
                }
            )
            continue
        raw_read = result.get('read')
        if not isinstance(raw_read, list):
            gaps.append(
                {
                    'group': group_id,
                    'reason': 'missing_or_malformed_read',
                    'missing': sorted(assigned),
                    'unexpected': [],
                }
            )
            continue
        try:
            read_set = {_normalize_repo_path(p) for p in raw_read}
        except ValueError as error:
            gaps.append(
                {
                    'group': group_id,
                    'reason': f'malformed_read_path: {error}',
                    'missing': sorted(assigned),
                    'unexpected': [],
                }
            )
            continue
        missing = sorted(assigned - read_set)
        unexpected = sorted(read_set - assigned)
        if missing or unexpected:
            gaps.append(
                {
                    'group': group_id,
                    'reason': 'coverage_mismatch',
                    'missing': missing,
                    'unexpected': unexpected,
                }
            )
    return gaps


def _iter_acceptance_items(results):
    items = []
    for result in results:
        raw_items = result.get('acceptance') or []
        if not isinstance(raw_items, list):
            raise ValueError('acceptance must be a list')
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError('acceptance item must be a JSON object')
            if 'id' in item:
                criterion_id = item['id']
                if not isinstance(criterion_id, str) or not criterion_id.strip():
                    raise ValueError('acceptance item id must be a non-empty string')
            status = item.get('status')
            if (
                not isinstance(status, str)
                or status not in RECOGNIZED_ACCEPTANCE_STATUSES
            ):
                raise ValueError(f'unrecognized acceptance status: {status!r}')
            items.append(item)
    return items


def _check_acceptance_gate(results, expected_ids):
    all_items = _iter_acceptance_items(results)
    user_decisions = []
    blocked_evidence = []
    statuses_by_id = {}
    for item in all_items:
        criterion_id = item.get('id')
        if criterion_id:
            statuses_by_id.setdefault(criterion_id, []).append(item)
        if item.get('status') == 'blocked':
            reason = str(item.get('reason') or item.get('source') or '')
            if item.get('user_decision') or 'user_decision' in reason:
                user_decisions.append(item)
            else:
                blocked_evidence.append(item)

    not_reached = []
    for _, items in sorted(statuses_by_id.items()):
        if all(i.get('status') == 'not reached' for i in items):
            not_reached.extend(items)
    missing_items = [
        {
            'id': criterion_id,
            'status': 'missing',
            'reason': 'omitted from inspector results',
        }
        for criterion_id in expected_ids
        if criterion_id not in statuses_by_id
    ]
    return all_items, user_decisions, blocked_evidence, not_reached, missing_items


def cmd_approve_gate(args):
    _, state_path, _ = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    state['gate_approved'] = True
    _write_json(state_path, state)
    return {'status': 'ok', 'gate_approved': True, 'next_action': 'prepare_round'}
