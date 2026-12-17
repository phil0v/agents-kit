#!/usr/bin/env python3
import argparse
import json
import math
import os
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

OPTIONAL_EVENT_FIELDS = (
    'role',
    'model',
    'round_kind',
    'outcome',
    'mode',
    'harness',
    'effort',
    'retry_reason',
)
OPTIONAL_TRUNCATED_TEXT_FIELDS = ('error', 'command')
TEXT_FIELD_LIMIT = 200
OPTIONAL_INT_OUTCOME_FIELDS = (
    'findings_critical',
    'findings_major',
    'findings_minor',
    'findings_fixed',
    'findings_declined',
    'retries',
    'scope_files',
    'scope_lines',
    'groups',
    'dispatch_count',
    'tool_calls',
    'worker_tool_calls',
)
OPTIONAL_FLOAT_FIELDS = ('dispatch_seconds', 'dispatch_seconds_max', 'worker_seconds')
OPTIONAL_BOOL_FIELDS = ('cached',)


def agents_home():
    return Path(os.path.expanduser(os.environ.get('AGENTS_HOME') or '~/.agents'))


def metrics_dir():
    return Path(
        os.path.expanduser(
            os.environ.get('AGENTS_METRICS_DIR') or '~/.cache/agents-kit/metrics'
        )
    )


def parse_timestamp(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    return datetime.fromisoformat(value)


def _utc_date_str(ts=None):
    if ts is None:
        return datetime.now(timezone.utc).strftime('%Y-%m-%d')
    if isinstance(ts, str):
        parsed = parse_timestamp(ts)
    elif isinstance(ts, datetime):
        parsed = ts
    elif isinstance(ts, date):
        return ts.strftime('%Y-%m-%d')
    else:
        raise TypeError('unsupported timestamp')
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime('%Y-%m-%d')


def usage_log_path(ts=None):
    return metrics_dir() / f'usage-{_utc_date_str(ts)}.jsonl'


def new_run_id():
    return uuid.uuid4().hex


def recording_enabled():
    return os.environ.get('AGENTS_METRICS') != 'off'


def record(plugin, event, status, seconds, run=None, **fields):
    if not recording_enabled():
        return False
    try:
        if isinstance(seconds, bool):
            return False
        seconds = float(seconds)
        if not math.isfinite(seconds) or seconds < 0:
            return False
        if run is None:
            resolved_run = os.environ.get('AGENTS_RUN_ID') or new_run_id()
        else:
            if not isinstance(run, str) or not run:
                return False
            resolved_run = run
        for value in (plugin, event, resolved_run):
            if not isinstance(value, str) or not value:
                return False
        if status not in ('ok', 'fail'):
            return False
        now = datetime.now(timezone.utc)
        entry = {
            'ts': now.isoformat(),
            'run': resolved_run,
            'plugin': plugin,
            'event': event,
            'status': status,
            'seconds': seconds,
        }
        for field_name in OPTIONAL_EVENT_FIELDS:
            value = fields.get(field_name)
            if value is not None:
                if not isinstance(value, str) or not value:
                    return False
                entry[field_name] = value
        for field_name in OPTIONAL_TRUNCATED_TEXT_FIELDS:
            value = fields.get(field_name)
            if value is not None:
                if not isinstance(value, str) or not value:
                    return False
                entry[field_name] = value[:TEXT_FIELD_LIMIT]
        for field_name in OPTIONAL_INT_OUTCOME_FIELDS:
            value = fields.get(field_name)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    return False
                entry[field_name] = value
        for field_name in OPTIONAL_FLOAT_FIELDS:
            value = fields.get(field_name)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return False
                fval = float(value)
                if not math.isfinite(fval) or fval < 0:
                    return False
                entry[field_name] = fval
        for field_name in OPTIONAL_BOOL_FIELDS:
            value = fields.get(field_name)
            if value is not None:
                if not isinstance(value, bool):
                    return False
                entry[field_name] = value
        log_path = usage_log_path(now)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open('a', encoding='utf-8') as log_file:
            log_file.write(json.dumps(entry) + '\n')
    except Exception:
        return False
    return True


def migrate_usage_log(source=None, target=None, force=False):
    source_path = (
        Path(os.path.expanduser(source))
        if source
        else agents_home() / 'metrics' / 'usage.jsonl'
    )
    target_dir = Path(os.path.expanduser(target)) if target else metrics_dir()
    if not source_path.is_file():
        print(f'legacy usage log not found: {source_path}', file=sys.stderr)
        return 1
    if (
        target_dir.is_dir()
        and any(p.is_file() for p in target_dir.glob('usage-*.jsonl'))
        and not force
    ):
        print(
            f'target directory already contains usage-*.jsonl files: {target_dir}',
            file=sys.stderr,
        )
        return 2
    by_day = {}
    migrated = 0
    skipped = 0
    try:
        with source_path.open('r', encoding='utf-8', errors='replace') as source_file:
            for raw_line in source_file:
                try:
                    entry = json.loads(raw_line)
                except (ValueError, RecursionError):
                    skipped += 1
                    continue
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                ts = entry.get('ts')
                if not isinstance(ts, str) or not ts:
                    skipped += 1
                    continue
                try:
                    day = _utc_date_str(ts)
                except ValueError:
                    skipped += 1
                    continue
                by_day.setdefault(day, []).append(raw_line.rstrip('\r\n') + '\n')
                migrated += 1
        if by_day:
            target_dir.mkdir(parents=True, exist_ok=True)
            for day in sorted(by_day):
                daily_path = target_dir / f'usage-{day}.jsonl'
                with daily_path.open('a', encoding='utf-8') as daily_file:
                    daily_file.writelines(by_day[day])
    except OSError as error:
        print(f'migration failed: {error}', file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                'migrated': migrated,
                'skipped': skipped,
                'files': len(by_day),
                'target': str(target_dir),
            }
        )
    )
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog='metrics.py')
    commands = parser.add_subparsers(dest='subcommand', required=True)
    recorder = commands.add_parser('record')
    recorder.add_argument('--plugin', required=True)
    recorder.add_argument('--event', required=True)
    recorder.add_argument('--status', required=True, choices=('ok', 'fail'))
    recorder.add_argument('--seconds', required=True, type=float)
    recorder.add_argument('--run')
    recorder.add_argument('--role')
    recorder.add_argument('--model')
    recorder.add_argument('--round-kind')
    recorder.add_argument('--outcome')
    recorder.add_argument('--error')
    recorder.add_argument('--command')
    recorder.add_argument('--findings-critical', type=int)
    recorder.add_argument('--findings-major', type=int)
    recorder.add_argument('--findings-minor', type=int)
    recorder.add_argument('--retries', type=int)
    recorder.add_argument('--scope-files', type=int)
    recorder.add_argument('--scope-lines', type=int)
    recorder.add_argument('--groups', type=int)
    recorder.add_argument('--dispatch-count', type=int)
    recorder.add_argument('--mode')
    recorder.add_argument('--harness')
    recorder.add_argument('--effort')
    recorder.add_argument('--retry-reason')
    recorder.add_argument('--findings-fixed', type=int)
    recorder.add_argument('--findings-declined', type=int)
    recorder.add_argument('--tool-calls', type=int)
    recorder.add_argument('--worker-tool-calls', type=int)
    recorder.add_argument('--dispatch-seconds', type=float)
    recorder.add_argument('--dispatch-seconds-max', type=float)
    recorder.add_argument('--worker-seconds', type=float)
    recorder.add_argument(
        '--cached', action=argparse.BooleanOptionalAction, default=None
    )

    migrator = commands.add_parser('migrate')
    migrator.add_argument('--from', dest='source')
    migrator.add_argument('--to', dest='target')
    migrator.add_argument('--force', action='store_true')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.subcommand == 'migrate':
        return migrate_usage_log(
            source=args.source,
            target=args.target,
            force=args.force,
        )
    record(
        args.plugin,
        args.event,
        args.status,
        args.seconds,
        run=args.run,
        role=args.role,
        model=args.model,
        round_kind=args.round_kind,
        outcome=args.outcome,
        mode=args.mode,
        harness=args.harness,
        effort=args.effort,
        retry_reason=args.retry_reason,
        error=args.error,
        command=args.command,
        findings_critical=args.findings_critical,
        findings_major=args.findings_major,
        findings_minor=args.findings_minor,
        findings_fixed=args.findings_fixed,
        findings_declined=args.findings_declined,
        retries=args.retries,
        scope_files=args.scope_files,
        scope_lines=args.scope_lines,
        groups=args.groups,
        dispatch_count=args.dispatch_count,
        tool_calls=args.tool_calls,
        worker_tool_calls=args.worker_tool_calls,
        dispatch_seconds=args.dispatch_seconds,
        dispatch_seconds_max=args.dispatch_seconds_max,
        worker_seconds=args.worker_seconds,
        cached=args.cached,
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
