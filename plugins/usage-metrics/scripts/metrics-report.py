#!/usr/bin/env python3
import argparse
import json
import math
import os
import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from metrics import (  # noqa: E402
    OPTIONAL_EVENT_FIELDS,
    OPTIONAL_FLOAT_FIELDS,
    OPTIONAL_INT_OUTCOME_FIELDS,
    OPTIONAL_TRUNCATED_TEXT_FIELDS,
    metrics_dir,
    parse_timestamp,
)

REQUIRED_EVENT_FIELDS = ('ts', 'run', 'plugin', 'event', 'status', 'seconds')
NON_EMPTY_TEXT_FIELDS = ('ts', 'run', 'plugin', 'event')
OPTIONAL_TEXT_FIELDS = OPTIONAL_EVENT_FIELDS + OPTIONAL_TRUNCATED_TEXT_FIELDS
FINDING_COUNT_FIELDS = (
    'findings_critical',
    'findings_major',
    'findings_minor',
)
OPTIONAL_INT_FIELDS = OPTIONAL_INT_OUTCOME_FIELDS
EVENT_STATUSES = ('ok', 'fail')
RETRY_OUTCOME_PREFIX = 'retry_'


def _finite_non_negative_error(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return field + ' is not a number'
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        return field + ' is not finite'
    if value < 0:
        return field + ' is negative'
    return None


def event_error(entry):
    if not isinstance(entry, dict):
        return 'not a JSON object'
    for field in REQUIRED_EVENT_FIELDS:
        if field not in entry:
            return 'missing field ' + field
    for field in NON_EMPTY_TEXT_FIELDS:
        if not isinstance(entry[field], str) or not entry[field]:
            return field + ' is not a non-empty string'
    if entry['status'] not in EVENT_STATUSES:
        return 'status is not ok or fail'
    seconds_err = _finite_non_negative_error(entry['seconds'], 'seconds')
    if seconds_err:
        return seconds_err
    for field in OPTIONAL_TEXT_FIELDS:
        if field in entry and (not isinstance(entry[field], str) or not entry[field]):
            return field + ' is not a non-empty string'
    for field in OPTIONAL_INT_FIELDS:
        if field in entry:
            val = entry[field]
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                return field + ' is not a non-negative integer'
    for field in OPTIONAL_FLOAT_FIELDS:
        if field in entry:
            float_err = _finite_non_negative_error(entry[field], field)
            if float_err:
                return float_err
    try:
        timestamp = parse_timestamp(entry['ts'])
    except ValueError:
        return 'ts is not an ISO-8601 timestamp'
    if timestamp.utcoffset() is None:
        return 'ts carries no UTC offset'
    return None


def nearest_rank(sorted_values, percent):
    rank = -(-percent * len(sorted_values) // 100)
    return sorted_values[rank - 1]


def collect_events(log_path):
    events = []
    skipped_lines = 0
    total_lines = 0
    with log_path.open('r', encoding='utf-8', errors='replace') as log_file:
        for raw_line in log_file:
            total_lines += 1
            try:
                entry = json.loads(raw_line)
            except (ValueError, RecursionError):
                skipped_lines += 1
                continue
            if event_error(entry):
                skipped_lines += 1
                continue
            events.append(entry)
    return events, skipped_lines, total_lines


def collect_events_from_path(log_path):
    if log_path.is_dir():
        files = sorted(p for p in log_path.glob('usage-*.jsonl') if p.is_file())
        events = []
        skipped_lines = 0
        total_lines = 0
        for file_path in files:
            file_events, file_skipped, file_total = collect_events(file_path)
            events.extend(file_events)
            skipped_lines += file_skipped
            total_lines += file_total
        events.sort(key=event_timestamp)
        return events, skipped_lines, total_lines, len(files)
    events, skipped_lines, total_lines = collect_events(log_path)
    return events, skipped_lines, total_lines, None


def event_timestamp(entry):
    return parse_timestamp(entry['ts'])


def _review_wait_minutes(ordered_events):
    wait_seconds = 0.0
    open_prepare_dt = None
    for entry in ordered_events:
        if entry['status'] != 'ok':
            continue
        if entry['event'] == 'flow:prepare-round':
            open_prepare_dt = (
                event_timestamp(entry) if entry.get('outcome') == 'dispatch' else None
            )
        elif entry['event'] == 'flow:ingest-round' and open_prepare_dt is not None:
            if (entry.get('outcome') or '').startswith(RETRY_OUTCOME_PREFIX):
                continue
            gap = (event_timestamp(entry) - open_prepare_dt).total_seconds()
            dispatch_seconds = float(entry.get('dispatch_seconds') or 0.0)
            wait_seconds += max(0.0, gap - dispatch_seconds)
            open_prepare_dt = None
    return round(wait_seconds / 60.0, 2)


def _dispatch_duration(entry):
    if entry['event'] == 'flow:result':
        if 'dispatch_seconds' in entry:
            return float(entry['dispatch_seconds'])
        return None
    if entry['event'] == 'flow:dispatch':
        if 'dispatch_seconds' in entry:
            return float(entry['dispatch_seconds'])
        return float(entry['seconds'])
    return None


def build_dispatch_durations(events):
    grouped = {}
    for entry in events:
        if (
            entry['plugin'] != 'code-flow'
            or entry['event'] not in ('flow:result', 'flow:dispatch')
            or entry['status'] != 'ok'
        ):
            continue
        duration = _dispatch_duration(entry)
        if duration is None:
            continue
        key = (
            entry.get('role', '-'),
            entry.get('round_kind', '-'),
            entry.get('model', '-'),
            entry.get('effort', '-'),
        )
        grouped.setdefault(key, []).append(duration)
    rows = []
    for (role, round_kind, model, effort), durations in sorted(grouped.items()):
        ordered = sorted(durations)
        rows.append(
            {
                'role': role,
                'round_kind': round_kind,
                'model': model,
                'effort': effort,
                'count': len(ordered),
                'p50': nearest_rank(ordered, 50),
                'p95': nearest_rank(ordered, 95),
            }
        )
    return rows


def build_closeout_runs_by_mode(closeout_runs):
    by_mode = {}
    for item in closeout_runs:
        mode = item.get('mode')
        if mode is not None:
            by_mode.setdefault(mode, []).append(item)
    summary = {}
    for mode, group in sorted(by_mode.items()):
        summary[mode] = {
            'runs': len(group),
            'median_span_minutes': nearest_rank(
                sorted(r['span_minutes'] for r in group), 50
            ),
            'median_inspectors': nearest_rank(
                sorted(r['inspectors'] for r in group), 50
            ),
            'median_workers': nearest_rank(sorted(r['workers'] for r in group), 50),
        }
    return summary


def build_closeout_runs(events):
    by_run = {}
    checks_by_run = {}
    for entry in events:
        if entry['plugin'] == 'code-flow' and entry['event'].startswith('flow:'):
            by_run.setdefault(entry['run'], []).append(entry)
        elif entry['plugin'] == 'code-flow' and entry['event'] == 'run-check':
            checks_by_run.setdefault(entry['run'], []).append(entry)
    summaries = []
    for run, flow_events in by_run.items():
        ordered = sorted(flow_events, key=event_timestamp)
        first_dt = event_timestamp(ordered[0])
        last_dt = event_timestamp(ordered[-1])
        span_minutes = round((last_dt - first_dt).total_seconds() / 60.0, 2)
        rounds = sum(
            1
            for e in ordered
            if e['event'] == 'flow:prepare-round'
            and e['status'] == 'ok'
            and e.get('outcome') in (None, 'dispatch')
        )
        mode = None
        harness = None
        scope_files = None
        scope_lines = None
        groups = 0
        dispatches = 0
        dispatch_seconds_sum = 0.0
        dispatch_seconds_max = 0.0
        inspectors = 0
        inspector_seconds = 0.0
        workers = 0
        worker_seconds = 0.0
        engine_seconds = 0.0
        failed_events = 0
        final_outcome = '-'
        for e in ordered:
            if e['event'] == 'flow:init' and e['status'] == 'ok':
                if 'mode' in e:
                    mode = e['mode']
                if 'harness' in e:
                    harness = e['harness']
            if 'scope_files' in e:
                scope_files = e['scope_files']
            if 'scope_lines' in e:
                scope_lines = e['scope_lines']
            groups += e.get('groups', 0)
            if e['event'] == 'flow:ingest-round':
                dispatches += e.get('dispatch_count', 0)
                if 'dispatch_seconds' in e:
                    dispatch_seconds_sum += float(e['dispatch_seconds'])
            if 'dispatch_seconds_max' in e:
                dispatch_seconds_max = max(
                    dispatch_seconds_max, float(e['dispatch_seconds_max'])
                )
            if e['event'] == 'flow:result' and e['status'] == 'ok':
                inspectors += 1
                duration = _dispatch_duration(e)
                if duration is not None:
                    inspector_seconds += duration
            if (
                e['event'] == 'flow:dispatch'
                and e['status'] == 'ok'
                and e.get('role') == 'worker'
            ):
                workers += 1
                duration = _dispatch_duration(e)
                if duration is not None:
                    worker_seconds += duration
            if e['event'] != 'flow:dispatch':
                engine_seconds += float(e['seconds'])
            if e['status'] == 'fail':
                failed_events += 1
            if 'outcome' in e:
                final_outcome = e['outcome']
        run_checks = checks_by_run.get(run, ())
        checks = len(run_checks)
        check_seconds = sum(float(e['seconds']) for e in run_checks)
        review_wait_minutes = _review_wait_minutes(ordered)
        summaries.append(
            (
                first_dt,
                run,
                {
                    'run': run,
                    'mode': mode,
                    'harness': harness,
                    'first_ts': ordered[0]['ts'],
                    'last_ts': ordered[-1]['ts'],
                    'span_minutes': span_minutes,
                    'rounds': rounds,
                    'scope_files': scope_files,
                    'scope_lines': scope_lines,
                    'groups': groups,
                    'dispatches': dispatches,
                    'dispatch_seconds_sum': round(dispatch_seconds_sum, 3),
                    'dispatch_seconds_max': round(dispatch_seconds_max, 3),
                    'inspectors': inspectors,
                    'inspector_seconds': round(inspector_seconds, 3),
                    'workers': workers,
                    'worker_seconds': round(worker_seconds, 3),
                    'checks': checks,
                    'check_seconds': round(check_seconds, 3),
                    'engine_seconds': round(engine_seconds, 3),
                    'review_wait_minutes': review_wait_minutes,
                    'failed_events': failed_events,
                    'final_outcome': final_outcome,
                },
            )
        )
    summaries.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in summaries]


def build_usage_report(events, skipped_lines, total_lines, file_count=None):
    plugin_counts = {}
    surface_durations = {}
    rounds_by_run = {}
    dispatches_by_run = {}
    for entry in events:
        plugin = entry['plugin']
        plugin_counts[plugin] = plugin_counts.get(plugin, 0) + 1
        durations = surface_durations.setdefault((plugin, entry['event']), [])
        durations.append(entry['seconds'])
        if 'round_kind' in entry:
            rounds_by_run.setdefault(entry['run'], []).append(entry)
        if 'role' in entry or 'model' in entry:
            dispatches_by_run.setdefault(entry['run'], []).append(entry)
    for grouped in (rounds_by_run, dispatches_by_run):
        for entries in grouped.values():
            entries.sort(key=event_timestamp)
    closeout_runs = build_closeout_runs(events)
    dispatch_durations = build_dispatch_durations(events)
    closeout_runs_by_mode = build_closeout_runs_by_mode(closeout_runs)
    return {
        'file_count': file_count,
        'total_lines': total_lines,
        'valid_events': len(events),
        'skipped_lines': skipped_lines,
        'plugin_counts': plugin_counts,
        'surface_durations': surface_durations,
        'rounds_by_run': rounds_by_run,
        'dispatches_by_run': dispatches_by_run,
        'dispatch_durations': dispatch_durations,
        'closeout_runs': closeout_runs,
        'closeout_runs_by_mode': closeout_runs_by_mode,
    }


def build_recommendations(events, usage_report):
    recommendations = []

    by_role_model = {}
    for entry in events:
        if 'role' in entry or 'model' in entry:
            key = (entry.get('role', '-'), entry.get('model', '-'))
            by_role_model.setdefault(key, []).append(entry)
    for (role, model), group in sorted(by_role_model.items()):
        if len(group) < 5:
            continue
        fail_rate = sum(1 for e in group if e['status'] == 'fail') / len(group)
        avg_retries = sum(e.get('retries', 0) for e in group) / len(group)
        if fail_rate >= 0.30 or avg_retries >= 1.0:
            recommendations.append(
                {
                    'category': 'high_failure_rate',
                    'subject': f'{role}={model}',
                    'evidence': f'{len(group)} runs, fail_rate={fail_rate:.2f}, avg_retries={avg_retries:.2f}',
                    'suggestion': 'Inspect failing dispatches or upgrade model/effort in harnesses/mapping.json.',
                }
            )

    style_events = [
        e
        for e in events
        if (e.get('role') == 'style-reviewer' or e.get('round_kind') == 'final-style')
        and any(field in e for field in FINDING_COUNT_FIELDS)
    ]
    if len(style_events) >= 5:
        total_style_findings = sum(
            e.get(field, 0) for e in style_events for field in FINDING_COUNT_FIELDS
        )
        if total_style_findings == 0:
            recommendations.append(
                {
                    'category': 'zero_finding_style_review',
                    'subject': 'style-reviewer',
                    'evidence': f'{len(style_events)} style dispatches with 0 findings',
                    'suggestion': 'Ensure style-gate.py covers these extensions so low-effort or skip routing applies.',
                }
            )

    for (plugin, event), durations in sorted(usage_report['surface_durations'].items()):
        if len(durations) < 3:
            continue
        p95 = nearest_rank(sorted(durations), 95)
        if p95 >= 30.0:
            recommendations.append(
                {
                    'category': 'slow_surface',
                    'subject': f'{plugin}/{event}',
                    'evidence': f'{len(durations)} runs, p95={p95:.2f}s',
                    'suggestion': 'Profile check scope or tool caching to reduce tail latency.',
                }
            )

    guard_events = {}
    for entry in events:
        if entry['plugin'] == 'local-guards':
            guard_events.setdefault(entry['event'], []).append(entry)
    for event_name, group in sorted(guard_events.items()):
        if len(group) < 5:
            continue
        deny_count = sum(1 for e in group if e.get('outcome') == 'deny')
        deny_rate = deny_count / len(group)
        if deny_rate >= 0.25:
            recommendations.append(
                {
                    'category': 'high_guard_deny_rate',
                    'subject': f'local-guards/{event_name}',
                    'evidence': f'{deny_count}/{len(group)} denied ({deny_rate:.2f})',
                    'suggestion': 'Review .agents-guards.toml allow_paths/rules or prompt rules for frequent denials.',
                }
            )

    churn_runs = [
        run
        for run, entries in usage_report['rounds_by_run'].items()
        if len(entries) > 2
    ]
    if len(churn_runs) >= 3:
        recommendations.append(
            {
                'category': 'high_round_churn',
                'subject': 'code-flow',
                'evidence': f'{len(churn_runs)} runs exceeded 2 rounds',
                'suggestion': 'Run style-gate.py earlier in worker steps or tighten preflight checks.',
            }
        )

    return recommendations


def build_json_report(log_path, usage_report, events, recommendations):
    surfaces = {}
    for (plugin, event), durations in sorted(usage_report['surface_durations'].items()):
        ordered = sorted(durations)
        surfaces[f'{plugin}/{event}'] = {
            'count': len(ordered),
            'p50': nearest_rank(ordered, 50),
            'p95': nearest_rank(ordered, 95),
        }
    outcomes = {}
    for entry in events:
        out = entry.get('outcome')
        if out:
            outcomes[out] = outcomes.get(out, 0) + 1
    rounds_by_run = {
        run: [entry['round_kind'] for entry in rounds]
        for run, rounds in usage_report['rounds_by_run'].items()
    }
    dispatches_by_run = {
        run: [
            {'role': entry.get('role', '-'), 'model': entry.get('model', '-')}
            for entry in dispatches
        ]
        for run, dispatches in usage_report['dispatches_by_run'].items()
    }
    payload = {
        'usage_log': str(log_path),
        'total_lines': usage_report['total_lines'],
        'valid_events': usage_report['valid_events'],
        'skipped_lines': usage_report['skipped_lines'],
        'plugin_counts': usage_report['plugin_counts'],
        'surfaces': surfaces,
        'outcomes': outcomes,
        'rounds_by_run': rounds_by_run,
        'dispatches_by_run': dispatches_by_run,
        'dispatch_durations': usage_report['dispatch_durations'],
        'closeout_runs': usage_report['closeout_runs'],
        'recommendations': recommendations,
    }
    if usage_report['closeout_runs_by_mode']:
        payload['closeout_runs_by_mode'] = usage_report['closeout_runs_by_mode']
    return payload


def render_usage_report(log_path, usage_report, recommendations=None):
    file_count = usage_report.get('file_count')
    if file_count is not None:
        unit = 'file' if file_count == 1 else 'files'
        header = f'usage log: {log_path} ({file_count} {unit})'
    else:
        header = f'usage log: {log_path}'
    lines = [
        header,
        f"lines read: {usage_report['total_lines']}",
        f"valid events: {usage_report['valid_events']}",
        f"skipped lines: {usage_report['skipped_lines']}",
        '',
        'invocations by plugin',
    ]
    for plugin, count in sorted(usage_report['plugin_counts'].items()):
        lines.append(f'  {plugin}: {count}')
    lines.append('')
    lines.append('invocations by surface: count, p50 seconds, p95 seconds')
    for (plugin, event), durations in sorted(usage_report['surface_durations'].items()):
        ordered = sorted(durations)
        p50 = nearest_rank(ordered, 50)
        p95 = nearest_rank(ordered, 95)
        lines.append(
            f'  {plugin} / {event}: {len(ordered)}, p50 {p50:.3f}, p95 {p95:.3f}'
        )
    lines.append('')
    lines.append('rounds per run')
    for run, rounds in usage_report['rounds_by_run'].items():
        kinds = ', '.join(entry['round_kind'] for entry in rounds)
        lines.append(f'  {run}: {len(rounds)} ({kinds})')
    lines.append('')
    lines.append('dispatches per run')
    for run, dispatches in usage_report['dispatches_by_run'].items():
        pairs = ', '.join(
            f"{entry.get('role', '-')}={entry.get('model', '-')}"
            for entry in dispatches
        )
        lines.append(f'  {run}: {pairs}')
    lines.append('')
    lines.append('dispatch durations: count, p50 seconds, p95 seconds')
    for item in usage_report['dispatch_durations']:
        lines.append(
            f"  {item['role']} / {item['round_kind']} / {item['model']} / {item['effort']}: "
            f"{item['count']}, p50 {item['p50']:.3f}, p95 {item['p95']:.3f}"
        )
    lines.append('')
    lines.append('close-out runs')
    for item in usage_report['closeout_runs']:
        mode = '-' if item['mode'] is None else item['mode']
        scope_files = '-' if item['scope_files'] is None else str(item['scope_files'])
        scope_lines = '-' if item['scope_lines'] is None else str(item['scope_lines'])
        lines.append(
            f"  {item['run']}: {item['first_ts']}..{item['last_ts']} "
            f"({item['span_minutes']:.2f}m), mode={mode}, rounds={item['rounds']}, "
            f'scope={scope_files}/{scope_lines}, '
            f"groups={item['groups']}, dispatches={item['dispatches']}, "
            f"inspectors={item['inspectors']}, workers={item['workers']}, "
            f"checks={item['checks']}, check_seconds={item['check_seconds']:.2f}, "
            f"dispatch_s={item['dispatch_seconds_sum']:.2f}/max={item['dispatch_seconds_max']:.2f}, "
            f"review_wait={item['review_wait_minutes']:.2f}m, "
            f"failed={item['failed_events']}, outcome={item['final_outcome']}"
        )
    if usage_report['closeout_runs_by_mode']:
        lines.append('')
        lines.append('close-out runs by mode')
        for mode, stats in sorted(usage_report['closeout_runs_by_mode'].items()):
            lines.append(
                f"  {mode}: runs={stats['runs']}, "
                f"median_span={stats['median_span_minutes']:.2f}m, "
                f"median_inspectors={stats['median_inspectors']}, "
                f"median_workers={stats['median_workers']}"
            )
    if recommendations is not None:
        lines.append('')
        lines.append('recommendations')
        if not recommendations:
            lines.append('  none (all surfaces within thresholds)')
        else:
            for rec in recommendations:
                lines.append(
                    f"  [{rec['category']}] {rec['subject']}: {rec['evidence']} -> {rec['suggestion']}"
                )
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(prog='metrics-report.py')
    parser.add_argument(
        'usage_log',
        nargs='?',
        help=(
            'usage log file or directory to read; '
            'defaults to $AGENTS_METRICS_DIR or ~/.cache/agents-kit/metrics'
        ),
    )
    parser.add_argument(
        '--recommend',
        action='store_true',
        help='include tuning recommendations based on failure, finding, and latency patterns',
    )
    parser.add_argument(
        '--json',
        action='store_true',
        help='emit machine-readable JSON output',
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    log_path = (
        Path(os.path.expanduser(args.usage_log)) if args.usage_log else metrics_dir()
    )
    if not log_path.is_file() and not log_path.is_dir():
        print(f'usage log not found: {log_path}', file=sys.stderr)
        return 1
    try:
        events, skipped_lines, total_lines, file_count = collect_events_from_path(
            log_path
        )
    except OSError as error:
        print(f'cannot read usage log {log_path}: {error}', file=sys.stderr)
        return 1
    usage_report = build_usage_report(events, skipped_lines, total_lines, file_count)
    recommendations = (
        build_recommendations(events, usage_report)
        if (args.recommend or args.json)
        else None
    )
    if args.json:
        print(
            json.dumps(
                build_json_report(log_path, usage_report, events, recommendations),
                ensure_ascii=True,
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(render_usage_report(log_path, usage_report, recommendations))
    return 0


if __name__ == '__main__':
    sys.exit(main())
