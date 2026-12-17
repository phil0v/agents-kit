#!/usr/bin/env python3
"""Durable atomic task and check state tracker for spec-flow runs."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile

VALID_TASK_STATUSES = frozenset(
    {'pending', 'in_progress', 'done', 'blocked', 'failed', 'skipped'}
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _utc_now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def _load_json_arg(raw_value, label):
    if raw_value.startswith('@'):
        path = Path(raw_value[1:])
        try:
            text = path.read_text(encoding='utf-8')
        except OSError as error:
            raise ValueError(f'{label}: cannot read {path}: {error}') from error
    else:
        text = raw_value
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f'{label}: invalid JSON: {error}') from error


def _read_state(path):
    target = Path(path)
    if not target.is_file():
        raise ValueError(f'missing state file: {target}')
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'invalid state file {target}: {error}') from error
    if not isinstance(data, dict) or not isinstance(data.get('tasks'), dict):
        raise ValueError(f'corrupt state file {target}')
    return data


def _write_state_atomic(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=True, indent=2, sort_keys=True) + '\n'
    fd, tmp_name = tempfile.mkstemp(
        prefix='.tmp-', suffix='.json', dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(payload)
        os.replace(tmp_name, target)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _summarize(state):
    tasks = state.get('tasks') or {}
    counts = {}
    pending = []
    for task_id, record in sorted(tasks.items()):
        st = record.get('status', 'pending')
        counts[st] = counts.get(st, 0) + 1
        if st in ('pending', 'in_progress'):
            pending.append(task_id)
    checks = state.get('checks') or []
    failed_checks = [c for c in checks if c.get('exit_status', 0) != 0]
    return {
        'change': state.get('change'),
        'counts_by_status': counts,
        'pending_tasks': pending,
        'check_count': len(checks),
        'failed_check_count': len(failed_checks),
        'updated_at': state.get('updated_at'),
    }


def _normalize_files(files_value):
    if files_value is None:
        return []
    if not isinstance(files_value, list) or not all(
        isinstance(item, str) and item.strip() for item in files_value
    ):
        raise ValueError('--files must be a JSON list of non-empty strings')
    return sorted({item.strip() for item in files_value})


def cmd_init(args):
    if not isinstance(args.change, str) or not args.change.strip():
        raise ValueError('--change must be a non-empty string')
    tasks = {}
    if args.tasks is not None:
        loaded = _load_json_arg(args.tasks, '--tasks')
        if isinstance(loaded, list):
            for item in loaded:
                if isinstance(item, str) and item.strip():
                    tasks[item.strip()] = {
                        'status': 'pending',
                        'files': [],
                        'notes': '',
                    }
                elif isinstance(item, dict) and isinstance(item.get('id'), str):
                    tid = item['id'].strip()
                    if not tid:
                        raise ValueError('task id must be a non-empty string')
                    st = str(item.get('status') or 'pending').strip()
                    if st not in VALID_TASK_STATUSES:
                        raise ValueError(f'invalid task status for {tid}: {st!r}')
                    tasks[tid] = {
                        'status': st,
                        'files': _normalize_files(item.get('files')),
                        'notes': str(item.get('notes') or ''),
                    }
                else:
                    raise ValueError('invalid task entry in --tasks')
        elif isinstance(loaded, dict):
            for tid, info in loaded.items():
                if not isinstance(tid, str) or not tid.strip():
                    raise ValueError('task id must be a non-empty string')
                if isinstance(info, str):
                    st = info.strip()
                    if st not in VALID_TASK_STATUSES:
                        raise ValueError(f'invalid task status for {tid}: {st!r}')
                    tasks[tid.strip()] = {'status': st, 'files': [], 'notes': ''}
                elif isinstance(info, dict):
                    st = str(info.get('status') or 'pending').strip()
                    if st not in VALID_TASK_STATUSES:
                        raise ValueError(f'invalid task status for {tid}: {st!r}')
                    tasks[tid.strip()] = {
                        'status': st,
                        'files': _normalize_files(info.get('files')),
                        'notes': str(info.get('notes') or ''),
                    }
                else:
                    raise ValueError(f'invalid task record for {tid}')
        else:
            raise ValueError('--tasks must be a JSON list or object')

    state = {
        'version': 1,
        'change': args.change.strip(),
        'tasks': tasks,
        'checks': [],
        'updated_at': _utc_now(),
    }
    _write_state_atomic(args.state_file, state)
    return {'status': 'ok', 'state_file': str(args.state_file), **_summarize(state)}


def cmd_record_task(args):
    state = _read_state(args.state_file)
    task_id = args.task_id.strip() if isinstance(args.task_id, str) else ''
    if not task_id:
        raise ValueError('--task-id must be a non-empty string')
    if args.status not in VALID_TASK_STATUSES:
        raise ValueError(f'invalid --status: {args.status!r}')

    existing = state['tasks'].get(task_id) or {
        'status': 'pending',
        'files': [],
        'notes': '',
    }
    files = list(existing.get('files') or [])
    if args.files is not None:
        files = _normalize_files(_load_json_arg(args.files, '--files'))
    notes = args.notes if args.notes is not None else existing.get('notes', '')
    now = _utc_now()
    state['tasks'][task_id] = {
        'status': args.status,
        'files': files,
        'notes': notes,
        'updated_at': now,
    }
    state['updated_at'] = now
    _write_state_atomic(args.state_file, state)
    return {
        'status': 'ok',
        'task_id': task_id,
        'task': state['tasks'][task_id],
        **_summarize(state),
    }


def cmd_record_check(args):
    state = _read_state(args.state_file)
    if isinstance(args.exit_status, bool) or args.exit_status < 0:
        raise ValueError('--exit-status must be a non-negative integer')
    command_text = args.command.strip() if isinstance(args.command, str) else ''
    if not command_text:
        raise ValueError('--command must be non-empty')
    try:
        parsed_cmd = json.loads(command_text)
    except json.JSONDecodeError:
        parsed_cmd = command_text

    now = _utc_now()
    entry = {
        'command': parsed_cmd,
        'exit_status': args.exit_status,
        'log_path': args.log_path,
        'notes': args.notes or '',
        'recorded_at': now,
    }
    state.setdefault('checks', []).append(entry)
    state['updated_at'] = now
    _write_state_atomic(args.state_file, state)
    return {'status': 'ok', 'check': entry, **_summarize(state)}


def cmd_show(args):
    state = _read_state(args.state_file)
    return {'status': 'ok', 'state': state, **_summarize(state)}


def build_parser():
    parser = Parser(description='Manage durable spec-flow task and check state.')
    sub = parser.add_subparsers(dest='subcommand', required=True)

    init_p = sub.add_parser('init')
    init_p.add_argument('--state-file', required=True, type=Path)
    init_p.add_argument('--change', required=True)
    init_p.add_argument('--tasks')

    task_p = sub.add_parser('record-task')
    task_p.add_argument('--state-file', required=True, type=Path)
    task_p.add_argument('--task-id', required=True)
    task_p.add_argument('--status', required=True, choices=sorted(VALID_TASK_STATUSES))
    task_p.add_argument('--files')
    task_p.add_argument('--notes')

    check_p = sub.add_parser('record-check')
    check_p.add_argument('--state-file', required=True, type=Path)
    check_p.add_argument('--command', required=True)
    check_p.add_argument('--exit-status', required=True, type=int)
    check_p.add_argument('--log-path')
    check_p.add_argument('--notes')

    show_p = sub.add_parser('show')
    show_p.add_argument('--state-file', required=True, type=Path)
    return parser


def main(argv=None):
    handlers = {
        'init': cmd_init,
        'record-task': cmd_record_task,
        'record-check': cmd_record_check,
        'show': cmd_show,
    }
    try:
        args = build_parser().parse_args(argv)
        output = handlers[args.subcommand](args)
        print(json.dumps(output, ensure_ascii=True, sort_keys=True))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=True, sort_keys=True))
        return 2


if __name__ == '__main__':
    sys.exit(main())
