#!/usr/bin/env python3
"""Mechanical disable-fail-restore regression verifier."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _metrics  # noqa: E402
from _flow.manifest_core import load_json_arg  # noqa: E402
from _flow.state import _normalize_repo_path  # noqa: E402
from _flow.worktree import materialize_scope, remove_worktree  # noqa: E402
import repository  # noqa: E402


class Parser(argparse.ArgumentParser):
    """Argument parser raising ValueError instead of exiting on CLI errors."""

    def error(self, message: str) -> None:
        raise ValueError(message)


def _load_test_selector() -> Any:
    module_name = 'code_flow_test_selector'
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        module_name, SCRIPTS_DIR / 'test-selector.py'
    )
    if spec is None or spec.loader is None:
        raise ValueError('cannot load test-selector.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _parse_test_cmd(spec: str) -> list[str]:
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError(
            '--test-cmd must be a non-empty command string or JSON argv list'
        )
    stripped = spec.lstrip()
    if stripped.startswith(('[', '@')):
        argv = load_json_arg(spec, '--test-cmd')
    else:
        argv = shlex.split(spec)
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(part, str) and part for part in argv)
    ):
        raise ValueError(
            f'--test-cmd must resolve to a non-empty string argv: {spec!r}'
        )
    return argv


def _head_exists(repo_root: str) -> bool:
    try:
        repository.run_git(repo_root, 'rev-parse', '--verify', 'HEAD')
    except ValueError:
        return False
    return True


def _resolve_baseline_commit(repo_root: str, baseline: str) -> str:
    if not baseline or baseline.startswith('-') or '\0' in baseline:
        raise ValueError(f'invalid --baseline: {baseline!r}')
    return repository.run_git(
        repo_root, 'rev-parse', '--verify', f'{baseline}^{{commit}}'
    ).strip()


def _discover_changed_paths(repo_root: str, baseline_sha: str) -> list[str]:
    try:
        diff_proc = subprocess.run(
            ['git', '-C', repo_root, 'diff', '--name-status', '-z', baseline_sha],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=repository.DEFAULT_GIT_TIMEOUT_SECONDS,
            env=repository.clean_git_env(strip=repository.DIFF_ENV_STRIP),
        )
    except subprocess.TimeoutExpired as err:
        raise ValueError('git diff timed out') from err
    if diff_proc.returncode != 0:
        err_text = os.fsdecode(diff_proc.stderr).strip()
        raise ValueError(f'git diff: {err_text}')

    paths = set()
    tokens = diff_proc.stdout.split(b'\0')
    index = 0
    while index < len(tokens):
        status_tok = os.fsdecode(tokens[index])
        index += 1
        if not status_tok:
            continue
        if index >= len(tokens):
            break
        path_a = os.fsdecode(tokens[index])
        index += 1
        if path_a:
            paths.add(_normalize_repo_path(path_a))
        if status_tok[0] in ('R', 'C') and index < len(tokens):
            path_b = os.fsdecode(tokens[index])
            index += 1
            if path_b:
                paths.add(_normalize_repo_path(path_b))

    untracked_raw = repository.run_git(
        repo_root, 'ls-files', '--others', '--exclude-standard', '-z', text=False
    )
    for entry in untracked_raw.split(b'\0'):
        if entry:
            paths.add(_normalize_repo_path(os.fsdecode(entry)))
    return sorted(paths)


def _resolve_scope(
    repo_root: str,
    baseline_sha: str,
    scope_from: Optional[str],
    scope_items: list[str],
) -> list[str]:
    if scope_from is not None or scope_items:
        collected: list[Any] = []
        if scope_from is not None:
            loaded = load_json_arg(scope_from, '--scope-from')
            if not isinstance(loaded, list):
                raise ValueError('--scope-from must be a JSON list of paths')
            collected.extend(loaded)
        collected.extend(scope_items)
        return sorted({_normalize_repo_path(item) for item in collected})
    return _discover_changed_paths(repo_root, baseline_sha)


def _run_check_in_worktree(
    worktree_dir: Path, cmd: list[str], timeout: float, run_id: Optional[str]
) -> dict[str, Any]:
    run_check_argv = [
        sys.executable,
        str(SCRIPTS_DIR / 'run-check.py'),
        '--cwd',
        str(worktree_dir),
        '--timeout',
        str(timeout),
        '--no-cache',
    ]
    if run_id:
        run_check_argv.extend(['--run-id', run_id])
    run_check_argv.append('--')
    run_check_argv.extend(cmd)
    try:
        proc = subprocess.run(
            run_check_argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=max(timeout + 30.0, 30.0),
        )
    except subprocess.TimeoutExpired as err:
        raise ValueError(f'run-check timed out running {cmd!r}') from err
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as err:
        raise ValueError(
            f'run-check returned invalid JSON (rc={proc.returncode}): '
            f'{proc.stderr or proc.stdout}'
        ) from err
    if not isinstance(payload, dict):
        raise ValueError('run-check returned non-object JSON')
    if proc.returncode == 2 or 'error' in payload or payload.get('exit_status') is None:
        detail = payload.get('error') or proc.stderr or f'rc={proc.returncode}'
        raise ValueError(f'check execution failed for {cmd!r}: {detail}')
    if payload.get('timed_out'):
        raise ValueError(
            f'check timed out after {timeout}s for {cmd!r} '
            f'(log={payload.get("log_path")})'
        )
    return {
        'command': payload.get('command', cmd),
        'exit_status': payload['exit_status'],
        'timed_out': False,
        'log_path': payload.get('log_path'),
    }


def _run_in_scoped_worktree(
    repo_root: str,
    baseline_sha: str,
    paths: list[str],
    commands: list[list[str]],
    timeout: float,
    run_id: Optional[str],
) -> list[dict[str, Any]]:
    """Run commands in a temporary baseline worktree with `paths` copied from the working tree."""
    tmp_dir = Path(tempfile.mkdtemp(prefix='code-flow-verify-reg-')).resolve()
    worktree_dir = tmp_dir / 'worktree'
    worktree_created = False
    try:
        repository.run_git(
            repo_root, 'worktree', 'add', '--detach', str(worktree_dir), baseline_sha
        )
        worktree_created = True
        materialize_scope(repo_root, worktree_dir, paths)
        return [
            _run_check_in_worktree(worktree_dir, cmd, timeout, run_id)
            for cmd in commands
        ]
    finally:
        if worktree_created:
            remove_worktree(repo_root, worktree_dir, root_dir=tmp_dir)
        else:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _dedupe_commands(commands: list[list[str]]) -> list[list[str]]:
    unique: list[list[str]] = []
    seen = set()
    for cmd in commands:
        key = tuple(cmd)
        if key not in seen:
            seen.add(key)
            unique.append(cmd)
    return unique


def _skipped_result(
    repo_root: str,
    baseline: str,
    reason: str,
    prod_paths: list[str],
    test_paths: list[str],
    baseline_commit: Optional[str] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        'status': 'skipped',
        'reason': reason,
        'repo': repo_root,
        'baseline': baseline,
        'prod_paths': prod_paths,
        'test_paths': test_paths,
        'checks': [],
    }
    if baseline_commit is not None:
        payload['baseline_commit'] = baseline_commit
    return payload


def verify_regression(
    repo: str,
    baseline: str = 'HEAD',
    scope_from: Optional[str] = None,
    scope_items: Optional[list[str]] = None,
    test_cmds: Optional[list[str]] = None,
    timeout: float = 300.0,
    run_id: Optional[str] = None,
    no_cache: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Run scoped tests at baseline without production edits to detect decorative tests."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('--timeout must be a finite positive number of seconds')

    repo_root = repository.repository_identity(repo)['root']
    if baseline == 'HEAD' and not _head_exists(repo_root):
        return 0, _skipped_result(repo_root, baseline, 'no_baseline_commit', [], [])

    baseline_sha = _resolve_baseline_commit(repo_root, baseline)
    scoped_paths = _resolve_scope(
        repo_root, baseline_sha, scope_from, scope_items or []
    )
    test_paths = [path for path in scoped_paths if repository.is_test_path(path)]
    prod_paths = [path for path in scoped_paths if not repository.is_test_path(path)]

    if not prod_paths and not test_paths:
        return 0, _skipped_result(
            repo_root, baseline, 'no_changes', prod_paths, test_paths, baseline_sha
        )
    if not prod_paths:
        return 0, _skipped_result(
            repo_root,
            baseline,
            'no_production_changes',
            prod_paths,
            test_paths,
            baseline_sha,
        )
    if not test_paths:
        return 0, _skipped_result(
            repo_root, baseline, 'no_test_changes', prod_paths, test_paths, baseline_sha
        )

    if test_cmds:
        commands = _dedupe_commands([_parse_test_cmd(spec) for spec in test_cmds])
    else:
        selector_paths = [path for path in scoped_paths if not path.endswith('.md')]
        if not selector_paths:
            return 0, _skipped_result(
                repo_root,
                baseline,
                'no_checks_selected',
                prod_paths,
                test_paths,
                baseline_sha,
            )
        selection = _load_test_selector().select_checks(
            repo_root, selector_paths, use_cache=not no_cache
        )
        commands = _dedupe_commands(list(selection.get('checks') or []))
        if not commands:
            return 0, _skipped_result(
                repo_root,
                baseline,
                'no_checks_selected',
                prod_paths,
                test_paths,
                baseline_sha,
            )

    check_results = _run_in_scoped_worktree(
        repo_root, baseline_sha, test_paths, commands, timeout, run_id
    )
    baseline_failures = [
        cmd for cmd, item in zip(commands, check_results) if item['exit_status'] != 0
    ]
    # A baseline failure proves the tests only when the fixed tree passes the
    # same commands in the same kind of worktree; otherwise the failure can
    # come from the environment.
    fixed_results = (
        _run_in_scoped_worktree(
            repo_root, baseline_sha, scoped_paths, baseline_failures, timeout, run_id
        )
        if baseline_failures
        else []
    )
    if not baseline_failures:
        status = 'decorative_tests'
    elif all(item['exit_status'] == 0 for item in fixed_results):
        status = 'verified'
    else:
        status = 'inconclusive'
    payload = {
        'status': status,
        'repo': repo_root,
        'baseline': baseline,
        'baseline_commit': baseline_sha,
        'prod_paths': prod_paths,
        'test_paths': test_paths,
        'checks': check_results,
    }
    if fixed_results:
        payload['fixed_checks'] = fixed_results
    return (1 if status == 'decorative_tests' else 0), payload


def build_parser() -> Parser:
    """Build CLI argument parser for verify-regression."""
    parser = Parser(
        description='Verify that scoped tests fail at baseline without production edits.'
    )
    parser.add_argument('--repo', required=True)
    parser.add_argument('--baseline', default='HEAD')
    parser.add_argument(
        '--scope-from', help='JSON literal or `@<path>` list of repo-relative paths'
    )
    parser.add_argument('--scope', action='append', default=[])
    parser.add_argument('--test-cmd', action='append', default=[])
    parser.add_argument('--timeout', type=float, default=300.0)
    parser.add_argument('--run-id')
    parser.add_argument('--no-cache', action='store_true')
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint emitting JSON and recording one metrics event."""
    started = time.monotonic()
    run_id = os.environ.get('AGENTS_RUN_ID')
    metric_status = 'fail'
    outcome = 'error'
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.run_id:
            run_id = args.run_id
        exit_code, payload = verify_regression(
            repo=args.repo,
            baseline=args.baseline,
            scope_from=args.scope_from,
            scope_items=args.scope,
            test_cmds=args.test_cmd,
            timeout=args.timeout,
            run_id=run_id,
            no_cache=args.no_cache,
        )
        outcome = payload['status']
        metric_status = 'ok' if exit_code == 0 else 'fail'
        print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
        return exit_code
    except SystemExit as exit_req:
        if not exit_req.code:
            metric_status = 'ok'
            outcome = 'help'
        raise
    except (OSError, ValueError) as err:
        print(
            json.dumps(
                {'status': 'error', 'error': str(err)},
                ensure_ascii=True,
                sort_keys=True,
            )
        )
        return 2
    finally:
        _metrics.record_run(
            'verify-regression',
            metric_status,
            started,
            __file__,
            run_id=run_id,
            outcome=outcome,
        )


if __name__ == '__main__':
    sys.exit(main())
