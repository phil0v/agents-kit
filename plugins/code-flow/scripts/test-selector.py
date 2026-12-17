#!/usr/bin/env python3
"""Deterministic narrow test and sync selector from changed repository paths."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _metrics  # noqa: E402
from _flow.manifest_core import load_json_arg  # noqa: E402
from _flow.state import _normalize_repo_path  # noqa: E402
import repository  # noqa: E402


def _load_repo_facts():
    spec = importlib.util.spec_from_file_location(
        'code_flow_repo_facts', SCRIPTS_DIR / 'repo-facts.py'
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules['code_flow_repo_facts'] = module
    spec.loader.exec_module(module)
    return module


repo_facts = _load_repo_facts()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _is_generator_source(rel_path):
    if rel_path == 'manifest.toml':
        return True
    if rel_path.startswith('roles/') and rel_path.endswith('.toml'):
        return True
    if rel_path.startswith('standards/') and rel_path.endswith('.md'):
        return True
    if rel_path == 'plugins/code-flow/harnesses/mapping.json':
        return True
    parts = rel_path.split('/')
    if (
        len(parts) == 3
        and parts[0] == 'plugins'
        and parts[2] in ('hooks.toml', 'manifest.toml')
    ):
        return True
    return False


def _matching_python_test(repo_root, rel_path, package_name=None):
    root = Path(repo_root)
    candidate = root / rel_path
    if (
        rel_path.endswith('.py')
        and repository.is_test_path(rel_path)
        and candidate.is_file()
    ):
        return rel_path
    stem = Path(rel_path).stem
    if stem == '__init__':
        return None
    test_names = (f'test_{stem}.py', f'{stem}_test.py')
    search_dirs = []
    if package_name:
        search_dirs.append(Path('plugins') / package_name / 'tests')
    search_dirs.append(Path(rel_path).parent)
    search_dirs.append(Path('tests'))
    for rel_dir in search_dirs:
        for test_name in test_names:
            rel_candidate = (rel_dir / test_name).as_posix()
            if (root / rel_candidate).is_file():
                return rel_candidate
    return None


def _narrow_check(root, rel_path, facts, py_exec):
    parts = rel_path.split('/')
    if len(parts) >= 2 and parts[0] == 'plugins':
        pkg = parts[1]
        if rel_path.endswith('.py'):
            matched_test = _matching_python_test(root, rel_path, package_name=pkg)
            if matched_test:
                return [py_exec, '-m', 'unittest', matched_test, '-v']
        if (
            facts.get('has_make_test_package')
            and (Path(root) / 'plugins' / pkg / 'tests').is_dir()
        ):
            return ['make', 'test-package', f'PACKAGE={pkg}']
        return None

    if rel_path.endswith('.py'):
        matched_test = _matching_python_test(root, rel_path)
        return [py_exec, '-m', 'unittest', matched_test, '-v'] if matched_test else None

    if rel_path.endswith('.go'):
        pkg_dir = Path(rel_path).parent.as_posix()
        go_target = './.' if pkg_dir in ('', '.') else f'./{pkg_dir}'
        return ['go', 'test', go_target]

    if rel_path.endswith('.md') and facts.get('has_make_links'):
        return ['make', 'links']
    return None


def select_checks(repo, paths, use_cache=True):
    facts = repo_facts.collect_repo_facts(repo, use_cache=use_cache)
    root = facts['root']
    py_exec = facts['python_executable']
    normalized = sorted({_normalize_repo_path(p) for p in paths})

    sync_required = any(_is_generator_source(p) for p in normalized)
    sync_argv = (
        ['make', 'sync'] if sync_required and facts.get('has_make_sync') else None
    )
    docs_only = bool(normalized) and all(p.endswith('.md') for p in normalized)

    checks = []
    seen = set()

    def _add_check(argv):
        key = tuple(argv)
        if key not in seen:
            seen.add(key)
            checks.append(argv)

    if docs_only:
        if facts.get('has_make_links'):
            _add_check(['make', 'links'])
        return {
            'repo': root,
            'paths': normalized,
            'docs_only': True,
            'sync_required': sync_required,
            'sync_argv': sync_argv,
            'checks': checks,
            'uncovered_paths': [] if checks else normalized,
        }

    uncovered_paths = []
    for rel_path in normalized:
        argv = _narrow_check(root, rel_path, facts, py_exec)
        if (
            argv is None
            and not rel_path.endswith('.md')
            and facts.get('has_make_test_root')
        ):
            argv = ['make', 'test-root']
        if argv is None:
            uncovered_paths.append(rel_path)
        else:
            _add_check(argv)

    return {
        'repo': root,
        'paths': normalized,
        'docs_only': False,
        'sync_required': sync_required,
        'sync_argv': sync_argv,
        'checks': checks,
        'uncovered_paths': uncovered_paths,
    }


def build_parser():
    parser = Parser(description='Select narrowest checks for changed files.')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--files-from')
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('files', nargs='*')
    return parser


def main(argv=None):
    started = time.monotonic()
    run_id = os.environ.get('AGENTS_RUN_ID')
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        raw_paths = list(args.files)
        if args.files_from is not None:
            raw_files_arg = (
                args.files_from
                if args.files_from.startswith(('@', '['))
                else f'@{args.files_from}'
            )
            loaded = load_json_arg(raw_files_arg, '--files-from')
            if not isinstance(loaded, list):
                raise ValueError('--files-from must be a JSON list of paths')
            raw_paths.extend(loaded)
        if not raw_paths:
            raise ValueError('no paths supplied')
        payload = select_checks(args.repo, raw_paths, use_cache=not args.no_cache)
    except SystemExit as exit_req:
        if exit_req.code:
            _metrics.record_run('test-selector', 'fail', started, run_id=run_id)
        raise
    except (OSError, ValueError) as exc:
        _metrics.record_run('test-selector', 'fail', started, run_id=run_id)
        print(json.dumps({'error': str(exc)}, ensure_ascii=True, sort_keys=True))
        return 2

    _metrics.record_run(
        'test-selector',
        'ok',
        started,
        run_id=run_id,
        outcome='docs_only' if payload['docs_only'] else 'selected',
    )
    print(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
