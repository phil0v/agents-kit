#!/usr/bin/env python3
"""Stateful workflow engine CLI for code-flow close-out rounds."""

import argparse
import json
import math
from pathlib import Path
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _metrics  # noqa: E402
from _flow.fixes import cmd_record_fixes  # noqa: E402
from _flow.gates import cmd_approve_gate  # noqa: E402
from _flow.rounds import cmd_ingest_round, cmd_prepare_round, cmd_result  # noqa: E402
from _flow.state import (  # noqa: E402
    CLOSEOUT_MODES,
    DEFAULT_CLOSEOUT_MODE,
    cmd_init,
    cmd_status,
)


JSON_ARGUMENT_HELP = 'JSON literal or `@<path>` file'


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def build_parser():
    parser = Parser(description='Stateful workflow engine CLI for code-flow close-out.')
    sub = parser.add_subparsers(dest='command', required=True)

    init_parser = sub.add_parser('init')
    init_parser.add_argument('--repo', required=True)
    init_parser.add_argument('--harness', required=True)
    init_parser.add_argument('--run-dir')
    init_parser.add_argument('--scope-from', help=JSON_ARGUMENT_HELP)
    init_parser.add_argument('--scope', action='append', default=[])
    init_parser.add_argument('--baseline', default='HEAD')
    init_parser.add_argument('--current-baseline')
    init_parser.add_argument('--gate', action='store_true')
    init_parser.add_argument('--no-commit', action='store_true')
    init_parser.add_argument(
        '--mode',
        choices=CLOSEOUT_MODES,
        default=DEFAULT_CLOSEOUT_MODE,
    )
    init_parser.add_argument('--acceptance', help=JSON_ARGUMENT_HELP)
    init_parser.add_argument('--constraints', help=JSON_ARGUMENT_HELP)
    init_parser.add_argument('--provider')

    prepare_parser = sub.add_parser('prepare-round')
    prepare_parser.add_argument('--run-dir', required=True)
    prepare_parser.add_argument(
        '--round-kind',
        choices=('initial-correctness', 'post-exit-correctness', 'final-style'),
    )
    prepare_parser.add_argument('--added', help=JSON_ARGUMENT_HELP)
    prepare_parser.add_argument('--changed-since-last', help=JSON_ARGUMENT_HELP)
    prepare_parser.add_argument('--full-scope', action='store_true')

    result_parser = sub.add_parser('result')
    result_parser.add_argument('--run-dir', required=True)
    result_parser.add_argument('--result', required=True, help=JSON_ARGUMENT_HELP)
    result_parser.add_argument('--merge', action='store_true')

    ingest_parser = sub.add_parser('ingest-round')
    ingest_parser.add_argument('--run-dir', required=True)
    ingest_parser.add_argument('--results', help=JSON_ARGUMENT_HELP)

    approve_parser = sub.add_parser('approve-gate')
    approve_parser.add_argument('--run-dir', required=True)

    record_parser = sub.add_parser('record-fixes')
    record_parser.add_argument('--run-dir', required=True)
    record_parser.add_argument('--dispositions', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--changed-files', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--added', help=JSON_ARGUMENT_HELP)

    status_parser = sub.add_parser('status')
    status_parser.add_argument('--run-dir', required=True)

    dispatch_parser = sub.add_parser('dispatch')
    dispatch_parser.add_argument('--run-dir', required=True)
    dispatch_parser.add_argument('--role', required=True)
    dispatch_parser.add_argument('--seconds', required=True, type=float)
    dispatch_parser.add_argument('--model')
    dispatch_parser.add_argument('--effort')
    dispatch_parser.add_argument('--round-kind')
    dispatch_parser.add_argument('--outcome')
    dispatch_parser.add_argument('--tool-calls', type=int)
    return parser


def cmd_dispatch(args):
    run_id = _read_run_id(args.run_dir)
    if not run_id:
        raise ValueError(f'missing run_id in run directory: {args.run_dir}')
    if not isinstance(args.role, str) or not args.role.strip():
        raise ValueError('--role must be a non-empty string')
    if (
        isinstance(args.seconds, bool)
        or not math.isfinite(args.seconds)
        or args.seconds < 0
    ):
        raise ValueError('--seconds must be a finite non-negative number')
    output = {
        'status': 'ok',
        'run_id': run_id,
        'role': args.role.strip(),
        'seconds': float(args.seconds),
    }
    for field in ('model', 'effort', 'round_kind', 'outcome'):
        value = getattr(args, field, None)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f'--{field.replace("_", "-")} must be a non-empty string'
                )
            output[field] = value.strip()
    if args.tool_calls is not None:
        if isinstance(args.tool_calls, bool) or args.tool_calls < 0:
            raise ValueError('--tool-calls must be a non-negative integer')
        output['tool_calls'] = args.tool_calls
    return output


HANDLERS = {
    'init': cmd_init,
    'prepare-round': cmd_prepare_round,
    'result': cmd_result,
    'ingest-round': cmd_ingest_round,
    'approve-gate': cmd_approve_gate,
    'record-fixes': cmd_record_fixes,
    'status': cmd_status,
    'dispatch': cmd_dispatch,
}


METRIC_INT_FIELDS = ('scope_files', 'scope_lines', 'groups')
METRIC_FLOAT_FIELDS = ('dispatch_seconds', 'dispatch_seconds_max')
NON_CLOSING_INGEST_OUTCOMES = frozenset(('retry_coverage', 'retry_acceptance'))
MAX_ERROR_METRIC_CHARS = 200
COMMAND_STRING_FIELDS = {
    'init': ('mode', 'harness'),
    'prepare-round': ('round_kind',),
    'ingest-round': ('round_kind',),
    'result': ('role', 'round_kind', 'model', 'effort'),
    'dispatch': ('role', 'model', 'effort', 'round_kind'),
}
COMMAND_INT_FIELDS = {
    'result': ('tool_calls',),
    'dispatch': ('tool_calls',),
}


def _read_run_id(run_dir):
    if not run_dir:
        return None
    try:
        state = json.loads(
            (Path(run_dir) / 'flow-state.json').read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return None
    run_id = state.get('run_id') if isinstance(state, dict) else None
    return run_id if isinstance(run_id, str) and run_id else None


def _metric_fields(command, output):
    if not isinstance(output, dict):
        return {}
    fields = {}
    outcome = (
        output.get('outcome')
        if command == 'dispatch'
        else output.get('action') or output.get('status')
    )
    if isinstance(outcome, str) and outcome:
        fields['outcome'] = outcome
    for field in COMMAND_STRING_FIELDS.get(command, ()):
        value = output.get(field)
        if isinstance(value, str) and value:
            fields[field] = value
    for field in METRIC_INT_FIELDS + COMMAND_INT_FIELDS.get(command, ()):
        value = output.get(field)
        if not isinstance(value, bool) and isinstance(value, int) and value >= 0:
            fields[field] = value
    emit_dispatch_metrics = (
        command != 'ingest-round' or outcome not in NON_CLOSING_INGEST_OUTCOMES
    )
    if emit_dispatch_metrics:
        for field in METRIC_FLOAT_FIELDS:
            value = output.get(field)
            if (
                not isinstance(value, bool)
                and isinstance(value, (int, float))
                and math.isfinite(value)
                and value >= 0
            ):
                fields[field] = float(value)
    if command == 'ingest-round':
        if outcome in NON_CLOSING_INGEST_OUTCOMES:
            retry_commands = (output.get('next') or {}).get('commands') or []
            fields['retries'] = len(retry_commands)
        else:
            fields['retries'] = 0
        dispatch_count = output.get('dispatch_count')
        if (
            emit_dispatch_metrics
            and not isinstance(dispatch_count, bool)
            and isinstance(dispatch_count, int)
            and dispatch_count >= 0
        ):
            fields['dispatch_count'] = dispatch_count
        findings = list(output.get('findings') or [])
        for batch in output.get('worker_batches') or []:
            findings.extend(batch.get('findings') or [])
        findings.extend(output.get('unresolved_findings') or [])
        counts = {'critical': 0, 'major': 0, 'minor': 0}
        for finding in findings:
            severity = str(finding.get('severity', 'minor')).strip().lower()
            if severity in counts:
                counts[severity] += 1
        fields['findings_critical'] = counts['critical']
        fields['findings_major'] = counts['major']
        fields['findings_minor'] = counts['minor']
    return fields


def main(argv=None):
    started = time.monotonic()
    status = 'fail'
    command = 'cli'
    extra = {}
    run_id = None
    explicit_seconds = None
    try:
        try:
            args = build_parser().parse_args(argv)
            command = args.command
            if getattr(args, 'run_dir', None) and command != 'init':
                run_id = _read_run_id(args.run_dir)
            output = HANDLERS[command](args)
            if (
                isinstance(output, dict)
                and isinstance(output.get('run_id'), str)
                and output['run_id']
            ):
                run_id = output['run_id']
            elif run_id is None and getattr(args, 'run_dir', None):
                run_id = _read_run_id(args.run_dir)
            extra = _metric_fields(command, output)
            if command == 'dispatch' and isinstance(output, dict):
                explicit_seconds = output.get('seconds')
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (OSError, ValueError) as error:
            error_text = str(error)[:MAX_ERROR_METRIC_CHARS]
            if error_text:
                extra['error'] = error_text
            print(json.dumps({'error': str(error)}, ensure_ascii=True, sort_keys=True))
            return 2
        print(json.dumps(output, ensure_ascii=True, sort_keys=True))
        status = 'ok'
        return 0
    finally:
        _metrics.record_run(
            f'flow:{command}',
            status,
            started,
            __file__,
            run_id=run_id,
            seconds=explicit_seconds,
            **extra,
        )


if __name__ == '__main__':
    sys.exit(main())
