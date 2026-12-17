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
from _flow.rounds import (  # noqa: E402
    cmd_approve_gate,
    cmd_ingest_round,
    cmd_prepare_round,
    cmd_result,
    run_initial_regression,
)
from _flow.state import (  # noqa: E402
    CLOSEOUT_MODES,
    DEFAULT_CLOSEOUT_MODE,
    INGEST_CHECK_WAIT_SECONDS,
    _read_json,
    _state_paths,
    _write_json,
    cmd_cleanup,
    cmd_collect_checks,
    cmd_init,
    cmd_status,
)
from _flow.worktree import cleanup_review_worktree  # noqa: E402


JSON_ARGUMENT_HELP = 'JSON literal or `@<path>` file'


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _add_init_arguments(parser):
    parser.add_argument('--repo', required=True)
    parser.add_argument('--harness', required=True)
    parser.add_argument('--run-dir')
    parser.add_argument('--scope-from', help=JSON_ARGUMENT_HELP)
    parser.add_argument('--scope', action='append', default=[])
    parser.add_argument('--baseline', default='HEAD')
    parser.add_argument('--current-baseline')
    parser.add_argument('--gate', action='store_true')
    parser.add_argument('--no-commit', action='store_true')
    parser.add_argument(
        '--mode',
        choices=CLOSEOUT_MODES,
        default=DEFAULT_CLOSEOUT_MODE,
    )
    parser.add_argument('--acceptance', help=JSON_ARGUMENT_HELP)
    parser.add_argument('--constraints', help=JSON_ARGUMENT_HELP)
    parser.add_argument('--provider')
    parser.add_argument(
        '--supported-efforts',
        metavar='LEVELS',
        help='comma-separated effort levels that every routed model supports; '
        'prepare-round forwards them to role-profile.py, which clamps a routed '
        'effort outside this set',
    )
    parser.add_argument('--check-results', help=JSON_ARGUMENT_HELP)
    parser.add_argument('--prior-verdicts', help=JSON_ARGUMENT_HELP)
    parser.add_argument(
        '--reuse-prior-verdicts',
        dest='reuse_prior_verdicts',
        action='store_true',
        default=True,
    )
    parser.add_argument(
        '--no-reuse-prior-verdicts',
        dest='reuse_prior_verdicts',
        action='store_false',
    )
    parser.add_argument('--isolated-worktree', action='store_true')


def build_parser():
    parser = Parser(description='Stateful workflow engine CLI for code-flow close-out.')
    sub = parser.add_subparsers(dest='command', required=True)

    init_parser = sub.add_parser('init')
    _add_init_arguments(init_parser)

    start_parser = sub.add_parser('start')
    _add_init_arguments(start_parser)
    start_parser.add_argument(
        '--round-kind',
        choices=('initial-correctness', 'post-exit-correctness', 'final-style'),
    )
    start_parser.add_argument('--lenses', action='store_true')
    start_parser.add_argument('--auto-lenses', action='store_true')
    start_parser.add_argument('--check', action='append', default=[])
    start_parser.add_argument('--auto-checks', action='store_true')
    start_parser.add_argument('--async-checks', action='store_true')
    start_parser.add_argument('--verify-regression', action='store_true')

    prepare_parser = sub.add_parser('prepare-round')
    prepare_parser.add_argument('--run-dir', required=True)
    prepare_parser.add_argument(
        '--round-kind',
        choices=('initial-correctness', 'post-exit-correctness', 'final-style'),
    )
    prepare_parser.add_argument('--added', help=JSON_ARGUMENT_HELP)
    prepare_parser.add_argument('--changed-since-last', help=JSON_ARGUMENT_HELP)
    prepare_parser.add_argument('--full-scope', action='store_true')
    prepare_parser.add_argument('--check-results', help=JSON_ARGUMENT_HELP)
    prepare_parser.add_argument('--check', action='append', default=[])
    prepare_parser.add_argument('--auto-checks', action='store_true')
    prepare_parser.add_argument('--async-checks', action='store_true')
    prepare_parser.add_argument('--lenses', action='store_true')
    prepare_parser.add_argument('--auto-lenses', action='store_true')
    prepare_parser.add_argument('--verify-regression', action='store_true')

    result_parser = sub.add_parser('result')
    result_parser.add_argument('--run-dir', required=True)
    result_parser.add_argument('--result', help=JSON_ARGUMENT_HELP)
    result_parser.add_argument('--results', help=JSON_ARGUMENT_HELP)
    result_parser.add_argument('--merge', action='store_true')
    result_parser.add_argument('--auto-ingest', action='store_true')

    ingest_parser = sub.add_parser('ingest-round')
    ingest_parser.add_argument('--run-dir', required=True)
    ingest_parser.add_argument('--results', help=JSON_ARGUMENT_HELP)
    ingest_parser.add_argument(
        '--check-wait', type=float, default=INGEST_CHECK_WAIT_SECONDS
    )

    approve_parser = sub.add_parser('approve-gate')
    approve_parser.add_argument('--run-dir', required=True)

    record_parser = sub.add_parser('record-fixes')
    record_parser.add_argument('--run-dir', required=True)
    record_parser.add_argument('--dispositions', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--changed-files', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--added', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--worker-seconds', type=float)
    record_parser.add_argument('--worker-tool-calls', type=int)
    record_parser.add_argument('--check-results', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--check', action='append', default=[])
    record_parser.add_argument('--auto-checks', action='store_true')
    record_parser.add_argument('--async-checks', action='store_true')
    record_parser.add_argument('--prepare-next', action='store_true')
    record_parser.add_argument('--full-scope', action='store_true')
    record_parser.add_argument('--changed-since-last', help=JSON_ARGUMENT_HELP)
    record_parser.add_argument('--lenses', action='store_true')
    record_parser.add_argument('--auto-lenses', action='store_true')

    status_parser = sub.add_parser('status')
    status_parser.add_argument('--run-dir', required=True)

    cleanup_parser = sub.add_parser('cleanup')
    cleanup_parser.add_argument('--run-dir', required=True)

    collect_parser = sub.add_parser('collect-checks')
    collect_parser.add_argument('--run-dir', required=True)
    collect_parser.add_argument('--timeout', type=float, default=120)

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


def cmd_start(args):
    init_output = cmd_init(args)
    if init_output.get('next_action') != 'prepare_round':
        if getattr(args, 'verify_regression', False):
            return run_initial_regression(init_output)
        return init_output
    prep_args = argparse.Namespace(
        run_dir=init_output['run_dir'],
        round_kind=getattr(args, 'round_kind', None),
        added=None,
        changed_since_last=None,
        full_scope=False,
        check_results=None,
        check=getattr(args, 'check', []),
        auto_checks=getattr(args, 'auto_checks', False),
        async_checks=getattr(args, 'async_checks', False),
        lenses=getattr(args, 'lenses', False),
        auto_lenses=getattr(args, 'auto_lenses', False),
        verify_regression=getattr(args, 'verify_regression', False),
    )
    try:
        prepared = cmd_prepare_round(prep_args)
    except Exception:
        if init_output.get('review_worktree'):
            _, state_path, _ = _state_paths(init_output['run_dir'])
            try:
                state = _read_json(state_path, 'flow-state.json')
                cleanup_review_worktree(state)
                _write_json(state_path, state)
            except (OSError, ValueError):
                pass
        raise
    return {
        **prepared,
        'run_dir': init_output['run_dir'],
        'run_id': init_output['run_id'],
        'repo': init_output['repo'],
        'harness': init_output['harness'],
        'init': init_output,
    }


HANDLERS = {
    'init': cmd_init,
    'start': cmd_start,
    'prepare-round': cmd_prepare_round,
    'result': cmd_result,
    'ingest-round': cmd_ingest_round,
    'approve-gate': cmd_approve_gate,
    'record-fixes': cmd_record_fixes,
    'status': cmd_status,
    'cleanup': cmd_cleanup,
    'collect-checks': cmd_collect_checks,
    'dispatch': cmd_dispatch,
}


METRIC_INT_FIELDS = ('scope_files', 'scope_lines', 'groups')
METRIC_FLOAT_FIELDS = ('dispatch_seconds', 'dispatch_seconds_max', 'worker_seconds')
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
    'record-fixes': ('worker_tool_calls', 'findings_fixed', 'findings_declined'),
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
            fields['retry_reason'] = (
                'coverage' if outcome == 'retry_coverage' else 'acceptance'
            )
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
    skip_metrics = False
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
            skip_metrics = command == 'cli' and not exit_request.code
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
        if not skip_metrics:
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
