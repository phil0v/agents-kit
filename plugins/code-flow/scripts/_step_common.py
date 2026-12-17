"""Shared helpers for the plan-step and spec-step composite drivers."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from _flow import gates as flow_gates
from _flow import rounds as flow_rounds
from _flow.state import resolve_baseline_commit

SCRIPTS_DIR = Path(__file__).resolve().parent


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def sha256_path(path):
    target = Path(path)
    if os.path.islink(target):
        return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
    return hashlib.sha256(target.read_bytes()).hexdigest()


def write_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )


def load_json_arg(raw_value, flag_name):
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError(f'{flag_name} must be a JSON string or @<path>')
    if raw_value.startswith('@'):
        file_path = Path(raw_value[1:])
        if not file_path.is_file():
            raise ValueError(f'{flag_name} file not found: {file_path}')
        try:
            return json.loads(file_path.read_text(encoding='utf-8'))
        except json.JSONDecodeError as exc:
            raise ValueError(f'{flag_name} invalid JSON in {file_path}: {exc}') from exc
    try:
        return json.loads(raw_value)
    except json.JSONDecodeError as exc:
        raise ValueError(f'{flag_name} invalid JSON: {exc}') from exc


def run_env_for(run_dir):
    return {'AGENTS_RUN_ID': os.environ.get('AGENTS_RUN_ID', Path(run_dir).name)}


def run_package_script(script_name, argv, run_env=None):
    merged_env = os.environ.copy()
    if run_env:
        merged_env.update(run_env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *argv],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged_env,
    )


def save_run_harness(meta_path, harness):
    write_json(meta_path, {'harness': harness})


def load_run_harness(meta_path, default='claude'):
    path = Path(meta_path)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('harness'), str):
                return data['harness']
        except (OSError, ValueError):
            pass
    return default


def _style_gate_cache_dir(run_dir):
    return os.environ.get('AGENTS_STYLE_GATE_CACHE_DIR') or str(
        Path(run_dir) / 'style-gate-cache'
    )


def style_gate_for_handback(
    run_dir, prefix, repo, existing_paths, gate_candidate, run_env
):
    """Reuse a verified worker style-gate report or run `style-gate.py --autofix`.

    Returns a dict with `passed`, `report_path`, `report`, `argv` (the argv that
    produced the report), `reused`, `diagnostics`, and `deadline_exceeded`.
    """
    run_dir = Path(run_dir)
    default_path = run_dir / f'{prefix}-style-gate.json'
    gate_path = Path(gate_candidate) if gate_candidate else default_path
    reusable, report = flow_gates._style_gate_reusable(
        gate_path, repo, existing_paths, run_env
    )
    if reusable:
        argv = [sys.executable, str(SCRIPTS_DIR / 'style-gate.py'), '--repo', repo]
        if report.get('check_only'):
            argv.append('--check-only')
        argv.extend(existing_paths)
        return {
            'passed': True,
            'report_path': str(gate_path),
            'report': report,
            'argv': argv,
            'reused': True,
            'diagnostics': [],
            'deadline_exceeded': False,
        }
    files_json = run_dir / f'{prefix}-style-gate-files.json'
    write_json(files_json, existing_paths)
    script_args = [
        '--autofix',
        '--repo',
        repo,
        '--files-from',
        str(files_json),
        '--cache-dir',
        _style_gate_cache_dir(run_dir),
    ]
    proc = run_package_script('style-gate.py', script_args, run_env=run_env)
    if proc.returncode == 2:
        raise ValueError(f'style-gate.py failed: {proc.stdout or proc.stderr}')
    default_path.write_text(proc.stdout, encoding='utf-8')
    report = json.loads(proc.stdout)
    diagnostics = flow_gates._collect_gate_diagnostics(report)
    deadline_exceeded = bool(report.get('deadline_exceeded'))
    return {
        'passed': proc.returncode == 0 and not diagnostics and not deadline_exceeded,
        'report_path': str(default_path),
        'report': report,
        'argv': [sys.executable, str(SCRIPTS_DIR / 'style-gate.py'), *script_args],
        'reused': False,
        'diagnostics': diagnostics,
        'deadline_exceeded': deadline_exceeded,
    }


def streaming_review_argv(repo, harness, run_dir, label, files):
    scope_path = Path(run_dir) / f'stream-review-{label}-scope.json'
    write_json(scope_path, files)
    argv = [
        sys.executable,
        str(SCRIPTS_DIR / 'flow.py'),
        'start',
        '--repo',
        repo,
        '--harness',
        harness,
        '--run-dir',
        str(Path(run_dir) / f'stream-review-{label}'),
        '--scope-from',
        f'@{scope_path}',
        '--no-commit',
    ]
    # An isolated worktree needs a baseline commit to check out.
    if resolve_baseline_commit(repo, 'HEAD'):
        argv.append('--isolated-worktree')
    return argv


def verify_regression_for_finish(
    run_dir, prefix, repo, changed_files, run_env, id_field, unit_id
):
    """Run regression verification on finish and return `(blocker, check_entry, payload)`."""
    vr_check_entry, vr_payload = flow_rounds.run_verify_regression(
        repo,
        changed_files,
        Path(run_dir) / f'{prefix}-verify-regression.json',
        baseline='HEAD',
        run_id=run_env.get('AGENTS_RUN_ID'),
        run_env=run_env,
    )
    if vr_payload.get('status') == 'decorative_tests':
        blocker = flow_rounds.decorative_tests_blocker(
            vr_payload, vr_check_entry['log_path']
        )
        return (
            {
                'status': 'decorative_tests',
                id_field: unit_id,
                'regression_verification': vr_payload,
                'blocker': blocker,
                'error': {
                    'code': 'decorative_tests',
                    'message': blocker['message'],
                },
            },
            vr_check_entry,
            vr_payload,
        )
    return None, vr_check_entry, vr_payload


def merge_style_gate_reports(run_dir, repo, scope_list, report_glob, run_env):
    """Merge per-unit style-gate reports over the existing scope; return the path or None."""
    run_dir = Path(run_dir)
    existing_scope = [p for p in scope_list if os.path.lexists(Path(repo) / p)]
    reports = sorted(str(p) for p in run_dir.glob(report_glob))
    if not existing_scope or not reports:
        return None
    existing_json = run_dir / 'wrapup-existing-scope.json'
    write_json(existing_json, existing_scope)
    merged_path = run_dir / 'wrapup-style-gate.json'
    proc = run_package_script(
        'style-gate.py',
        [
            'merge',
            '--repo',
            repo,
            '--files-from',
            str(existing_json),
            '--cache-dir',
            _style_gate_cache_dir(run_dir),
            '--output',
            str(merged_path),
            *reports,
        ],
        run_env=run_env,
    )
    if proc.returncode == 2:
        raise ValueError(f'style-gate.py merge failed: {proc.stdout or proc.stderr}')
    return str(merged_path)


def wrapup_flow_argv(repo, harness, run_dir, extra_args=()):
    run_dir = Path(run_dir)
    return [
        sys.executable,
        str(SCRIPTS_DIR / 'flow.py'),
        'start',
        '--repo',
        repo,
        '--harness',
        harness,
        '--run-dir',
        str(run_dir / 'wrapup'),
        '--scope-from',
        f'@{run_dir / "wrapup-scope.json"}',
        '--acceptance',
        f'@{run_dir / "wrapup-acceptance.json"}',
        '--check-results',
        f'@{run_dir / "wrapup-checks.json"}',
        *extra_args,
    ]


def wrapup_payload(run_dir, merged_gate, flow_argv, run_start, run_env):
    """Return the wrapup-prep payload, launching `flow.py start` when run_start is set."""
    run_dir = Path(run_dir)
    payload = {
        'status': 'ready',
        'scope_path': str(run_dir / 'wrapup-scope.json'),
        'acceptance_path': str(run_dir / 'wrapup-acceptance.json'),
        'checks_path': str(run_dir / 'wrapup-checks.json'),
        'style_gate_report': merged_gate,
        'flow_start_argv': flow_argv,
    }
    if not run_start:
        return payload
    if merged_gate and Path(merged_gate).is_file():
        wrapup_run_dir = run_dir / 'wrapup'
        wrapup_run_dir.mkdir(parents=True, exist_ok=True)
        (wrapup_run_dir / 'style-gate.json').write_text(
            Path(merged_gate).read_text(encoding='utf-8'), encoding='utf-8'
        )
    proc = subprocess.run(
        flow_argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=dict(os.environ, **run_env),
    )
    if proc.returncode != 0:
        raise ValueError(f'flow.py start failed: {proc.stdout or proc.stderr}')
    payload['status'] = 'started'
    payload['flow_start'] = json.loads(proc.stdout)
    return payload
