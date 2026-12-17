#!/usr/bin/env python3
"""Cached repository facts discovery for code-flow and wrap-up."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

SCRIPTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _metrics  # noqa: E402
from _flow.state import (  # noqa: E402
    _default_cache_dir,
    discover_generated_paths,
    run_script,
)
import repository  # noqa: E402

PYTHON_VERSION_RE = re.compile(r'^python3\.(\d+)$')
MIN_PYTHON_MINOR = 9
WATCHED_INPUT_FILES = (
    'CLAUDE.md',
    'AGENTS.md',
    'Makefile',
    'package.json',
    'composer.json',
    'harnesses/mapping.json',
)
CHECKS_LINE_RE = re.compile(r'^\s*[-*]\s+([^:\s][^:]*?)\s*:\s*(.+?)\s*$')
MAKE_TARGET_RE = re.compile(r'^([A-Za-z0-9_.-]+)\s*:')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _newest_python():
    newest = None
    for directory in os.environ.get('PATH', '').split(os.pathsep):
        try:
            names = os.listdir(directory or os.curdir)
        except OSError:
            continue
        for name in names:
            match = PYTHON_VERSION_RE.match(name)
            if not match or int(match.group(1)) < MIN_PYTHON_MINOR:
                continue
            minor = int(match.group(1))
            candidate = Path(directory or os.curdir) / name
            if (
                (newest is None or minor > newest[0])
                and candidate.is_file()
                and os.access(candidate, os.X_OK)
            ):
                newest = (minor, str(candidate))
    if newest is not None:
        return newest[1]
    return shutil.which('python3') or sys.executable


def _head_sha(repo_root):
    proc = subprocess.run(
        ['git', '-C', repo_root, 'rev-parse', 'HEAD'],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=repository.clean_git_env(),
    )
    return proc.stdout.strip() if proc.returncode == 0 else 'UNBORN'


def _discover_declared_checks(repo_root):
    root = Path(repo_root)
    for doc_name in ('CLAUDE.md', 'AGENTS.md'):
        doc_path = root / doc_name
        if not doc_path.is_file():
            continue
        in_checks = False
        entries = []
        for raw_line in doc_path.read_text(
            encoding='utf-8', errors='replace'
        ).splitlines():
            stripped = raw_line.strip()
            if stripped == '## Checks':
                in_checks = True
                continue
            if not in_checks:
                continue
            if stripped.startswith('## '):
                break
            match = CHECKS_LINE_RE.match(raw_line)
            if match:
                entries.append(
                    {
                        'source': doc_name,
                        'target': match.group(1).strip(),
                        'command': match.group(2).strip(),
                    }
                )
        if entries:
            return entries
    for script_name in ('check', 'check.sh'):
        candidate = root / script_name
        if candidate.is_file():
            return [
                {
                    'source': script_name,
                    'target': '.',
                    'command': f'bash {script_name}'
                    if script_name.endswith('.sh')
                    else f'./{script_name}',
                }
            ]
    return []


def _discover_makefile_targets(repo_root):
    makefile = Path(repo_root) / 'Makefile'
    targets = set()
    if makefile.is_file():
        for line in makefile.read_text(encoding='utf-8', errors='replace').splitlines():
            match = MAKE_TARGET_RE.match(line)
            if match:
                targets.add(match.group(1))
    return targets


def _file_digests(repo_root):
    digests = {}
    root = Path(repo_root)
    for rel in WATCHED_INPUT_FILES:
        target = root / rel
        if target.is_file():
            digests[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    pkg_mapping = PACKAGE_ROOT / 'harnesses' / 'mapping.json'
    if pkg_mapping.is_file():
        digests['package:harnesses/mapping.json'] = hashlib.sha256(
            pkg_mapping.read_bytes()
        ).hexdigest()
    for role_path in sorted((PACKAGE_ROOT / 'roles').glob('*.toml')):
        digests[f'package:roles/{role_path.name}'] = hashlib.sha256(
            role_path.read_bytes()
        ).hexdigest()
    return digests


def _cache_file(
    repo_root,
    head,
    digests,
    harness,
    provider,
    python_executable,
    include_instructions=False,
):
    cache_dir = _default_cache_dir(
        'AGENTS_REPO_FACTS_DIR',
        'repo-facts',
        Path(tempfile.gettempdir()) / 'agents-kit-repo-facts',
    )
    key_payload = {
        'root': repo_root,
        'head': head,
        'digests': digests,
        'harness': harness or '',
        'provider': provider or '',
        'include_instructions': bool(include_instructions),
        'python_executable': python_executable,
        'package_root': str(PACKAGE_ROOT),
    }
    key = hashlib.sha256(
        json.dumps(key_payload, ensure_ascii=True, sort_keys=True).encode('utf-8')
    ).hexdigest()
    return Path(cache_dir) / f'{key}.json'


def collect_repo_facts(
    repo, harness=None, provider=None, use_cache=True, include_instructions=False
):
    repo_info = repository.repository_identity(repo)
    root = repo_info['root']
    head = _head_sha(root)
    digests = _file_digests(root)
    python_executable = _newest_python()
    cache_path = _cache_file(
        root,
        head,
        digests,
        harness,
        provider,
        python_executable,
        include_instructions=include_instructions,
    )

    if use_cache and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding='utf-8'))
            if isinstance(cached, dict) and cached.get('root') == root:
                cached['cached'] = True
                return cached
        except (OSError, ValueError):
            pass

    targets = _discover_makefile_targets(root)
    facts = {
        'root': root,
        'git_dir': repo_info['git_dir'],
        'head': head,
        'is_openspec': repository.is_openspec_repo(root),
        'python_executable': python_executable,
        'declared_checks': _discover_declared_checks(root),
        'generated_paths': discover_generated_paths(root),
        'makefile_targets': sorted(targets),
        'has_make_sync': 'sync' in targets,
        'has_make_links': 'links' in targets,
        'has_make_test_package': 'test-package' in targets,
        'has_make_test_root': 'test-root' in targets,
        'has_make_check': 'check' in targets,
        'cached': False,
    }
    if harness:
        cli_args = [
            '--harness',
            harness,
            '--role',
            'worker,reviewer,style-reviewer,tool-runner',
        ]
        if provider:
            cli_args.extend(['--provider', provider])
        proc = run_script('role-profile.py', cli_args)
        if proc.returncode != 0:
            raise ValueError(f'role-profile.py failed: {proc.stdout or proc.stderr}')
        payload = json.loads(proc.stdout)
        raw_profiles = payload.get('profiles', {})
        if include_instructions:
            facts['profiles'] = raw_profiles
        else:
            facts['profiles'] = {
                role_name: {k: v for k, v in prof.items() if k != 'instructions'}
                for role_name, prof in raw_profiles.items()
            }

    if use_cache:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix='.tmp-', suffix='.json', dir=str(cache_path.parent)
            )
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(
                    json.dumps(facts, ensure_ascii=True, indent=2, sort_keys=True)
                    + '\n'
                )
            os.replace(tmp_name, cache_path)
        except OSError:
            pass
    return facts


def build_parser():
    parser = Parser(description='Discover and cache repository facts.')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--harness')
    parser.add_argument('--provider')
    parser.add_argument('--include-instructions', action='store_true')
    parser.add_argument('--no-cache', action='store_true')
    return parser


def main(argv=None):
    started = time.monotonic()
    run_id = os.environ.get('AGENTS_RUN_ID')
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        facts = collect_repo_facts(
            args.repo,
            harness=args.harness,
            provider=args.provider,
            use_cache=not args.no_cache,
            include_instructions=args.include_instructions,
        )
    except SystemExit as exit_req:
        if exit_req.code:
            _metrics.record_run('repo-facts', 'fail', started, run_id=run_id)
        raise
    except (OSError, ValueError) as exc:
        _metrics.record_run('repo-facts', 'fail', started, run_id=run_id)
        print(json.dumps({'error': str(exc)}, ensure_ascii=True, sort_keys=True))
        return 2

    _metrics.record_run(
        'repo-facts',
        'ok',
        started,
        run_id=run_id,
        outcome='cached' if facts.get('cached') else 'fresh',
    )
    print(json.dumps(facts, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
