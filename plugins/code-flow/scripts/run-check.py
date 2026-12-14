#!/usr/bin/env python3
import argparse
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


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def execute(command, cwd, timeout, result):
    with tempfile.NamedTemporaryFile(
        prefix='code-flow-check-', suffix='.log', delete=False
    ) as log:
        result['log_path'] = log.name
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


def _record_run(status, started, run_id=None, command=None):
    fields = {}
    if command:
        fields['command'] = command[:MAX_COMMAND_METRIC_CHARS]
    _metrics.record_run('run-check', status, started, __file__, run_id=run_id, **fields)


def main(argv=None):
    started = time.monotonic()
    status = 'fail'
    run_id = None
    command_text = None
    parser = Parser(
        description='Run a bounded check once and save its combined output.'
    )
    parser.add_argument('--cwd', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('--run-id')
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
            execute(command, cwd, args.timeout, result)
            code = int(result['timed_out'] or result['exit_status'] != 0)
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (OSError, ValueError) as error:
            result['error'] = str(error)
            code = 2
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        status = 'ok' if not code else 'fail'
        return code
    finally:
        _record_run(status, started, run_id=run_id, command=command_text)


if __name__ == '__main__':
    sys.exit(main())
