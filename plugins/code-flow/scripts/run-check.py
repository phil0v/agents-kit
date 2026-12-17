#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _metrics

MAX_COMMAND_METRIC_CHARS = 200
CACHE_ENV_KEYS = ('CI', 'NO_COLOR', 'TERM', 'PAGER', 'PYTHON', 'PATH')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _git(cwd, *args, timeout=5):
    return subprocess.run(
        ['git', *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def _repo_worktree_fingerprint(cwd):
    try:
        toplevel_proc = _git(cwd, 'rev-parse', '--show-toplevel')
        if toplevel_proc.returncode != 0:
            return None
        # Porcelain paths are relative to the top level, not to cwd.
        toplevel = Path(os.fsdecode(toplevel_proc.stdout.rstrip(b'\n')))
        head_proc = _git(cwd, 'rev-parse', '--verify', 'HEAD')
        head_sha = (
            head_proc.stdout.decode('utf-8', errors='replace').strip()
            if head_proc.returncode == 0
            else 'UNBORN'
        )
        status_proc = _git(cwd, 'status', '--porcelain=v1', '-z', '-uall', timeout=10)
        if status_proc.returncode != 0:
            return None
        index_proc = _git(
            cwd,
            'diff',
            '--cached',
            '--raw',
            '-z',
            '--no-abbrev',
            '--no-renames',
            timeout=10,
        )
        if index_proc.returncode != 0:
            return None
    except (OSError, subprocess.TimeoutExpired):
        return None

    digest = hashlib.sha256()
    digest.update(head_sha.encode('utf-8'))
    digest.update(b'\0')
    digest.update(status_proc.stdout)
    digest.update(b'\0')
    digest.update(index_proc.stdout)

    tokens = status_proc.stdout.split(b'\0')
    index = 0
    dirty_paths = []
    while index < len(tokens):
        entry = tokens[index]
        index += 1
        if len(entry) < 4:
            continue
        status = os.fsdecode(entry[:2])
        rel_path = os.fsdecode(entry[3:])
        if rel_path:
            dirty_paths.append(rel_path)
        if ('R' in status or 'C' in status) and index < len(tokens):
            old_path = os.fsdecode(tokens[index])
            index += 1
            if old_path:
                dirty_paths.append(old_path)

    try:
        for rel_path in sorted(set(dirty_paths)):
            full = toplevel / rel_path
            digest.update(rel_path.encode('utf-8', errors='surrogateescape'))
            digest.update(b'\0')
            if not os.path.lexists(full):
                digest.update(b'DELETED\0')
            elif os.path.islink(full):
                digest.update(os.fsencode(os.readlink(full)) + b'\0')
            elif full.is_file():
                digest.update(_file_sha256(full).encode('ascii'))
                digest.update(b'x\0' if full.stat().st_mode & 0o111 else b'-\0')
            else:
                digest.update(b'NONFILE\0')
    except OSError:
        return None
    return digest.hexdigest()


def _cache_key(command, cwd, repo_fingerprint):
    payload = {
        'command': command,
        'cwd': str(cwd),
        'repo_fingerprint': repo_fingerprint,
        'env': {key: os.environ.get(key, '') for key in CACHE_ENV_KEYS},
    }
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _load_cached_result(cache_path):
    try:
        cached = json.loads(cache_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cached, dict):
        return None
    if cached.get('exit_status') != 0 or cached.get('timed_out'):
        return None
    log_path = cached.get('log_path')
    log_sha = cached.get('log_sha256')
    if not isinstance(log_path, str) or not isinstance(log_sha, str):
        return None
    log_file = Path(log_path)
    if not log_file.is_file():
        return None
    try:
        actual_sha = _file_sha256(log_file)
    except OSError:
        return None
    if actual_sha != log_sha:
        return None
    hit = {
        'command': cached.get('command'),
        'cwd': cached.get('cwd'),
        'exit_status': 0,
        'timed_out': False,
        'log_path': log_path,
        'cached': True,
    }
    if isinstance(cached.get('started_ns'), int):
        hit['started_ns'] = cached['started_ns']
    return hit


def _store_cached_result(cache_path, result):
    if result.get('timed_out') or result.get('exit_status') != 0:
        return
    log_path = result.get('log_path')
    if not log_path or not Path(log_path).is_file():
        return
    try:
        log_sha = _file_sha256(log_path)
    except OSError:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        'command': result['command'],
        'cwd': result['cwd'],
        'exit_status': 0,
        'timed_out': False,
        'log_path': log_path,
        'log_sha256': log_sha,
        'started_ns': result['started_ns'],
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix='.cache-', suffix='.json', dir=str(cache_path.parent)
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(entry, ensure_ascii=True, sort_keys=True) + '\n')
        os.replace(tmp_name, cache_path)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def execute(command, cwd, timeout, result):
    with tempfile.NamedTemporaryFile(
        prefix='code-flow-check-', suffix='.log', delete=False
    ) as log:
        result['log_path'] = log.name
        result['started_ns'] = time.time_ns()
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=os.environ
            | {
                'CI': '1',
                'NO_COLOR': '1',
                'TERM': 'dumb',
                'PAGER': 'cat',
            },
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name == 'posix',
        )
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            result['timed_out'] = True
            if os.name != 'posix':
                process.kill()
        finally:
            try:
                if os.name == 'posix':
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if result['timed_out']:
            process.wait()
        result['exit_status'] = process.returncode


def _write_output_atomic(target_path, content):
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix='.tmp-', suffix='.json', dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
        os.replace(tmp_name, target)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _emit(result, output_path):
    """Print the result JSON, writing it to output_path first; return 2 on a write error."""
    rendered = json.dumps(result, ensure_ascii=True, sort_keys=True)
    if output_path is not None:
        try:
            _write_output_atomic(output_path, rendered + '\n')
        except OSError as error:
            result['output_error'] = str(error)
            print(json.dumps(result, ensure_ascii=True, sort_keys=True))
            return 2
    print(rendered)
    return 0


def _record_run(status, started, run_id=None, command=None, cached=False):
    fields = {}
    if command:
        fields['command'] = command[:MAX_COMMAND_METRIC_CHARS]
    if cached:
        fields['cached'] = True
    _metrics.record_run('run-check', status, started, __file__, run_id=run_id, **fields)


def main(argv=None):
    started = time.monotonic()
    status = 'fail'
    run_id = None
    command_text = None
    from_cache = False
    args = None
    parser = Parser(
        description='Run a bounded check once and save its combined output.'
    )
    parser.add_argument('--cwd', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('--run-id')
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    result = {
        'command': None,
        'cwd': None,
        'exit_status': None,
        'timed_out': False,
        'log_path': None,
    }
    try:
        try:
            args = parser.parse_args(argv)
            run_id = args.run_id or None
            if not args.command or args.command[0] != '--' or len(args.command) < 2:
                raise ValueError('a command argv is required after --')
            if not math.isfinite(args.timeout) or args.timeout <= 0:
                raise ValueError(
                    '--timeout must be a finite positive number of seconds'
                )
            cwd = args.cwd.resolve(strict=True)
            if not cwd.is_dir():
                raise ValueError(f'--cwd must be a directory: {cwd}')
            command = args.command[1:]
            command_text = ' '.join(command)
            result.update(command=command, cwd=str(cwd))

            cache_dir = None
            if not args.no_cache:
                raw_cache = args.cache_dir or os.environ.get('AGENTS_CHECK_CACHE_DIR')
                if raw_cache:
                    cache_dir = Path(raw_cache).resolve()

            cache_path = None
            if cache_dir is not None:
                repo_fp = _repo_worktree_fingerprint(cwd)
                if repo_fp is not None:
                    cache_path = cache_dir / f'{_cache_key(command, cwd, repo_fp)}.json'
                    cached = _load_cached_result(cache_path)
                    if cached is not None:
                        result = cached
                        from_cache = True
                        code = _emit(result, args.output)
                        status = 'ok' if not code else 'fail'
                        return code

            execute(command, cwd, args.timeout, result)
            code = int(result['timed_out'] or result['exit_status'] != 0)
            if code == 0 and cache_path is not None:
                _store_cached_result(cache_path, result)
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (OSError, ValueError) as error:
            result['error'] = str(error)
            code = 2
        output_path = args.output if args is not None else None
        code = _emit(result, output_path) or code
        status = 'ok' if not code else 'fail'
        return code
    finally:
        _record_run(
            status, started, run_id=run_id, command=command_text, cached=from_cache
        )


if __name__ == '__main__':
    sys.exit(main())
