import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = PACKAGE_ROOT / 'scripts' / 'metrics-report.py'
SPEC = importlib.util.spec_from_file_location('usage_metrics_report', REPORT_PATH)
metrics_report = importlib.util.module_from_spec(SPEC)
sys.modules['usage_metrics_report'] = metrics_report
SPEC.loader.exec_module(metrics_report)


def usage_event(ts, run, plugin, event, seconds, status='ok', **optional):
    entry = {
        'ts': ts,
        'run': run,
        'plugin': plugin,
        'event': event,
        'status': status,
        'seconds': seconds,
    }
    entry.update(optional)
    return json.dumps(entry)


def fixture_lines():
    return [
        usage_event(
            '2026-12-16T10:00:05+00:00',
            'run-a',
            'code-flow',
            'context-pack',
            0.5,
            role='worker',
            model='gpt-6.1',
        ),
        usage_event(
            '2026-12-16T10:00:03+00:00',
            'run-a',
            'code-flow',
            'review-manifest',
            1.5,
            round_kind='final-style',
        ),
        usage_event(
            '2026-12-16T10:00:04+00:00', 'run-b', 'local-guards', 'backup-ref', 0.2
        ),
        usage_event(
            '2026-12-16T10:00:01+00:00',
            'run-a',
            'code-flow',
            'review-manifest',
            1.0,
            round_kind='initial-correctness',
        ),
        usage_event(
            '2026-12-16T10:00:07+00:00', 'run-b', 'code-flow', 'run-check', 0.3
        ),
        usage_event(
            '2026-12-16T10:00:02+00:00',
            'run-a',
            'code-flow',
            'context-pack',
            2.0,
            role='reviewer',
            model='glm-4.7',
        ),
        usage_event(
            '2026-12-16T10:00:06+00:00',
            'run-b',
            'local-guards',
            'backup-ref',
            0.4,
            status='fail',
        ),
    ]


class ReportTestCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('AGENTS_HOME', None)
        os.environ.pop('AGENTS_METRICS_DIR', None)
        self.agents_home = Path(tempfile.mkdtemp(prefix='usage-metrics-home-'))
        self.addCleanup(shutil.rmtree, self.agents_home, True)
        self.metrics_dir = self.agents_home / 'metrics-dir'
        os.environ['AGENTS_HOME'] = str(self.agents_home)
        os.environ['AGENTS_METRICS_DIR'] = str(self.metrics_dir)

    def write_log(self, directory, lines, name='usage.jsonl'):
        log_path = directory / name
        log_path.write_text(''.join(line + '\n' for line in lines), encoding='utf-8')
        return log_path

    def write_default_log(self, lines, name='usage-2026-12-16.jsonl'):
        self.metrics_dir.mkdir(parents=True, exist_ok=True)
        return self.write_log(self.metrics_dir, lines, name=name)

    def write_explicit_log(self, lines):
        directory = Path(tempfile.mkdtemp(prefix='usage-metrics-log-'))
        self.addCleanup(shutil.rmtree, directory, True)
        return self.write_log(directory, lines)

    def run_report(self, arguments=()):
        return subprocess.run(
            [sys.executable, str(REPORT_PATH)] + list(arguments),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )


class ReportViewsTest(ReportTestCase):
    def setUp(self):
        super().setUp()
        self.log_path = self.write_explicit_log(fixture_lines())
        self.result = self.run_report([str(self.log_path)])

    def test_exits_zero_over_a_fixture_log(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.assertIn('lines read: 7', self.result.stdout)
        self.assertIn('valid events: 7', self.result.stdout)
        self.assertIn('skipped lines: 0', self.result.stdout)

    def test_counts_invocations_by_plugin_and_surface(self):
        output = self.result.stdout
        self.assertIn('code-flow: 5', output)
        self.assertIn('local-guards: 2', output)
        self.assertIn('code-flow / review-manifest: 2', output)
        self.assertIn('code-flow / context-pack: 2', output)
        self.assertIn('local-guards / backup-ref: 2', output)
        self.assertIn('code-flow / run-check: 1', output)

    def test_reports_duration_percentiles_per_surface(self):
        output = self.result.stdout
        self.assertIn('code-flow / review-manifest: 2, p50 1.000, p95 1.500', output)
        self.assertIn('code-flow / context-pack: 2, p50 0.500, p95 2.000', output)
        self.assertIn('local-guards / backup-ref: 2, p50 0.200, p95 0.400', output)
        self.assertIn('code-flow / run-check: 1, p50 0.300, p95 0.300', output)

    def test_rounds_per_run_summarizes_average_counts(self):
        output = self.result.stdout
        self.assertIn('rounds per run: runs=1, mean=2.00, median=2, max=2', output)
        self.assertIn('round kinds: final-style=1, initial-correctness=1', output)
        self.assertNotIn('run-a: 2 (', output)

    def test_dispatches_per_run_summarize_average_counts(self):
        output = self.result.stdout
        self.assertIn(
            'dispatches per run: runs=1, total=2, mean=2.00, median=2, max=2',
            output,
        )
        self.assertIn('dispatch roles: reviewer=1, worker=1', output)
        self.assertNotIn('run-a: reviewer=glm-4.7', output)

    def test_full_flag_lists_rounds_and_dispatches_per_run(self):
        full_result = self.run_report([str(self.log_path), '--full'])
        self.assertEqual(full_result.returncode, 0, full_result.stderr)
        self.assertIn('run-a: 2 (initial-correctness, final-style)', full_result.stdout)
        self.assertNotIn('run-b:', full_result.stdout)
        self.assertIn('run-a: reviewer=glm-4.7, worker=gpt-6.1', full_result.stdout)
        self.assertNotIn('round kinds:', full_result.stdout)
        self.assertNotIn('dispatch roles:', full_result.stdout)


class MalformedLinesTest(ReportTestCase):
    def test_malformed_and_old_schema_lines_are_skipped_and_counted(self):
        lines = [
            'not a JSON line',
            json.dumps({'plugin': 'code-flow'}),
            json.dumps(42),
            usage_event(
                '2026-12-16T10:00:01+00:00', 'run-a', 'code-flow', 'run-check', 0.4
            ),
            usage_event('yesterday', 'run-a', 'code-flow', 'run-check', 0.4),
            usage_event(
                '2026-12-16T10:00:02+00:00',
                'run-a',
                'code-flow',
                'run-check',
                0.4,
                status='success',
            ),
            usage_event(
                '2026-12-16T10:00:03+00:00', 'run-a', 'code-flow', 'run-check', 'fast'
            ),
            usage_event(
                '2026-12-16T10:00:04+00:00', 'run-a', 'code-flow', 'run-check', -1
            ),
            usage_event(
                '2026-12-16T10:00:05+00:00',
                'run-a',
                'code-flow',
                'run-check',
                0.4,
                role='',
            ),
            usage_event('2026-12-16T10:00:06', 'run-a', 'code-flow', 'run-check', 0.4),
            '',
            '[' * 1500 + ']' * 1500,
        ]
        log_path = self.write_explicit_log(lines)
        result = self.run_report([str(log_path)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('lines read: 12', result.stdout)
        self.assertIn('valid events: 1', result.stdout)
        self.assertIn('skipped lines: 11', result.stdout)
        self.assertIn('code-flow / run-check: 1', result.stdout)

    def test_unreadable_log_exits_one_with_single_stderr_line(self):
        log_path = self.write_explicit_log(fixture_lines())
        stderr = io.StringIO()
        with (
            mock.patch.object(
                Path, 'open', side_effect=PermissionError('permission denied')
            ),
            mock.patch.object(sys, 'stderr', stderr),
        ):
            code = metrics_report.main([str(log_path)])
        self.assertEqual(code, 1)
        lines = stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(str(log_path), lines[0])


class NonFiniteSecondsTest(ReportTestCase):
    def test_non_finite_lines_are_skipped_not_in_any_view(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:01+00:00', 'run-a', 'code-flow', 'run-check', 0.4
            ),
            usage_event(
                '2026-12-16T10:00:02+00:00',
                'run-b',
                'code-flow',
                'review-manifest',
                float('nan'),
                round_kind='initial-correctness',
            ),
            usage_event(
                '2026-12-16T10:00:03+00:00',
                'run-c',
                'code-flow',
                'context-pack',
                float('inf'),
                role='reviewer',
                model='glm-4.7',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        result = self.run_report([str(log_path)])
        full_result = self.run_report([str(log_path), '--full'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(full_result.returncode, 0, full_result.stderr)
        self.assertIn('lines read: 3', result.stdout)
        self.assertIn('valid events: 1', result.stdout)
        self.assertIn('skipped lines: 2', result.stdout)
        self.assertIn('code-flow: 1', result.stdout)
        self.assertIn('code-flow / run-check: 1, p50 0.400, p95 0.400', result.stdout)
        self.assertNotIn('review-manifest', result.stdout)
        self.assertNotIn('context-pack', result.stdout)
        self.assertNotIn('run-b: ', full_result.stdout)
        self.assertNotIn('run-c: ', full_result.stdout)
        self.assertNotIn('reviewer=glm-4.7', full_result.stdout)
        self.assertIn('rounds per run: none', result.stdout)
        self.assertIn('dispatches per run: none', result.stdout)


class HugeIntegerSecondsTest(ReportTestCase):
    def test_huge_integer_seconds_are_skipped_not_in_any_view(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:01+00:00', 'run-a', 'code-flow', 'run-check', 0.4
            ),
            usage_event(
                '2026-12-16T10:00:02+00:00',
                'run-huge',
                'code-flow',
                'context-pack',
                10**400,
                role='worker',
                model='gpt-6.1',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        result = self.run_report([str(log_path)])
        full_result = self.run_report([str(log_path), '--full'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(full_result.returncode, 0, full_result.stderr)
        self.assertIn('lines read: 2', result.stdout)
        self.assertIn('valid events: 1', result.stdout)
        self.assertIn('skipped lines: 1', result.stdout)
        self.assertIn('code-flow / run-check: 1', result.stdout)
        self.assertNotIn('context-pack', result.stdout)
        self.assertNotIn('run-huge: ', full_result.stdout)


class EmptyLogTest(ReportTestCase):
    def test_empty_log_exits_zero_with_zero_counts(self):
        log_path = self.write_explicit_log([])
        result = self.run_report([str(log_path)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('lines read: 0', result.stdout)
        self.assertIn('valid events: 0', result.stdout)
        self.assertIn('rounds per run: none', result.stdout)
        self.assertIn('dispatches per run: none', result.stdout)
        self.assertIn('close-out runs: none', result.stdout)


class LogLocationTest(ReportTestCase):
    def test_default_path_resolves_from_agents_metrics_dir(self):
        self.write_default_log(fixture_lines())
        result = self.run_report()
        self.assertEqual(result.returncode, 0, result.stderr)
        first_line = result.stdout.splitlines()[0]
        self.assertEqual(first_line, f'usage log: {self.metrics_dir} (1 file)')
        self.assertIn('code-flow / review-manifest: 2', result.stdout)

    def test_default_path_uses_home_cache_when_agents_metrics_dir_unset(self):
        os.environ['HOME'] = str(self.agents_home)
        os.environ.pop('AGENTS_METRICS_DIR')
        cache_dir = self.agents_home / '.cache' / 'agents-kit' / 'metrics'
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.write_log(cache_dir, fixture_lines()[:1], name='usage-2026-12-16.jsonl')
        result = self.run_report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines()[0], f'usage log: {cache_dir} (1 file)'
        )
        self.assertIn('valid events: 1', result.stdout)

    def test_directory_argument_merges_daily_files_in_timestamp_order(self):
        directory = Path(tempfile.mkdtemp(prefix='usage-metrics-dir-'))
        self.addCleanup(shutil.rmtree, directory, True)
        self.write_log(
            directory,
            [
                usage_event(
                    '2026-12-17T08:00:00+00:00',
                    'run-span',
                    'code-flow',
                    'review-manifest',
                    1.2,
                    round_kind='final-style',
                    role='style-reviewer',
                    model='m2',
                ),
            ],
            name='usage-2026-12-17.jsonl',
        )
        self.write_log(
            directory,
            [
                usage_event(
                    '2026-12-16T22:00:00+00:00',
                    'run-span',
                    'code-flow',
                    'review-manifest',
                    0.8,
                    round_kind='initial-correctness',
                    role='reviewer',
                    model='m1',
                ),
                'not-json',
            ],
            name='usage-2026-12-16.jsonl',
        )
        (directory / 'ignore.jsonl').write_text('ignored\n', encoding='utf-8')
        result = self.run_report([str(directory)])
        self.assertEqual(result.returncode, 0, result.stderr)
        first_line = result.stdout.splitlines()[0]
        self.assertEqual(first_line, f'usage log: {directory} (2 files)')
        self.assertIn('lines read: 3', result.stdout)
        self.assertIn('valid events: 2', result.stdout)
        self.assertIn('skipped lines: 1', result.stdout)
        self.assertIn(
            'rounds per run: runs=1, mean=2.00, median=2, max=2', result.stdout
        )
        self.assertIn('dispatch roles: reviewer=1, style-reviewer=1', result.stdout)
        full_result = self.run_report([str(directory), '--full'])
        self.assertEqual(full_result.returncode, 0, full_result.stderr)
        self.assertIn(
            'run-span: 2 (initial-correctness, final-style)', full_result.stdout
        )
        self.assertIn('run-span: reviewer=m1, style-reviewer=m2', full_result.stdout)

    def test_explicit_path_argument_wins_over_the_default(self):
        explicit = self.write_explicit_log(fixture_lines()[:1])
        result = self.run_report([str(explicit)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], f'usage log: {explicit}')
        self.assertIn('valid events: 1', result.stdout)

    def test_missing_log_exits_nonzero_and_names_the_path(self):
        missing = self.agents_home / 'metrics' / 'usage.jsonl'
        result = self.run_report([str(missing)])
        self.assertEqual(result.returncode, 1)
        self.assertIn(str(missing), result.stderr)


class ReadOnlyTest(ReportTestCase):
    def test_report_leaves_the_usage_log_bytes_unchanged(self):
        log_path = self.write_explicit_log(fixture_lines() + ['torn line'])
        bytes_before = log_path.read_bytes()
        result = self.run_report([str(log_path)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log_path.read_bytes(), bytes_before)


class NearestRankTest(unittest.TestCase):
    def test_nearest_rank_takes_the_ceil_rank_of_sorted_values(self):
        values = list(range(1, 21))
        self.assertEqual(metrics_report.nearest_rank(values, 50), 10)
        self.assertEqual(metrics_report.nearest_rank(values, 95), 19)

    def test_nearest_rank_of_ten_values(self):
        values = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
        self.assertEqual(metrics_report.nearest_rank(values, 50), 0.5)
        self.assertEqual(metrics_report.nearest_rank(values, 95), 1.0)

    def test_single_value_serves_every_percentile(self):
        self.assertEqual(metrics_report.nearest_rank([3.5], 50), 3.5)
        self.assertEqual(metrics_report.nearest_rank([3.5], 95), 3.5)


class EventErrorTest(unittest.TestCase):
    def test_schema_event_with_optional_fields_passes_validation(self):
        entry = json.loads(
            usage_event(
                '2026-12-16T10:00:01+00:00',
                'run-a',
                'code-flow',
                'run-check',
                0.4,
                role='reviewer',
                model='glm-4.7',
                round_kind='initial-correctness',
            )
        )
        self.assertIsNone(metrics_report.event_error(entry))

    def test_invalid_entries_carry_a_reason(self):
        base = json.loads(
            usage_event(
                '2026-12-16T10:00:01+00:00', 'run-a', 'code-flow', 'run-check', 0.4
            )
        )
        invalid_entries = [
            42,
            {'plugin': 'code-flow'},
            {**base, 'status': 'success'},
            {**base, 'seconds': 'fast'},
            {**base, 'seconds': -1},
            {**base, 'seconds': float('nan')},
            {**base, 'seconds': float('inf')},
            {**base, 'seconds': 10**400},
            {**base, 'ts': 'yesterday'},
            {**base, 'ts': '2026-12-16T10:00:01'},
            {**base, 'role': ''},
        ]
        for entry in invalid_entries:
            self.assertTrue(metrics_report.event_error(entry))

        self.assertTrue(metrics_report.event_error({**base, 'outcome': ''}))
        self.assertTrue(metrics_report.event_error({**base, 'findings_major': True}))
        self.assertTrue(metrics_report.event_error({**base, 'retries': -1}))
        for bad_optional in (
            {'error': ''},
            {'error': 7},
            {'command': ''},
            {'command': ['git']},
            {'scope_files': -1},
            {'scope_files': True},
            {'scope_lines': 1.5},
            {'groups': -2},
            {'dispatch_count': False},
            {'dispatch_seconds': -0.5},
            {'dispatch_seconds': float('nan')},
            {'dispatch_seconds': float('inf')},
            {'dispatch_seconds': True},
            {'dispatch_seconds': 10**400},
            {'dispatch_seconds_max': -1},
            {'dispatch_seconds_max': 'slow'},
        ):
            with self.subTest(bad_optional=bad_optional):
                self.assertTrue(metrics_report.event_error({**base, **bad_optional}))
        self.assertIsNone(
            metrics_report.event_error(
                {
                    **base,
                    'outcome': 'checks_and_ready',
                    'findings_minor': 0,
                    'error': 'timeout',
                    'command': 'pytest -q',
                    'scope_files': 5,
                    'scope_lines': 120,
                    'groups': 2,
                    'dispatch_count': 3,
                    'dispatch_seconds': 10,
                    'dispatch_seconds_max': 4.5,
                }
            )
        )


class RecommendAndJsonTest(ReportTestCase):
    def test_recommend_flags_all_categories_and_json_emits_structured_report(self):
        lines = []
        for i in range(5):
            lines.append(
                usage_event(
                    f'2026-12-16T10:00:0{i}+00:00',
                    f'fail-run-{i}',
                    'code-flow',
                    'dispatch',
                    1.0,
                    status='fail' if i < 2 else 'ok',
                    role='worker',
                    model='weak-model',
                )
            )
            lines.append(
                usage_event(
                    f'2026-12-16T10:01:0{i}+00:00',
                    f'style-run-{i}',
                    'code-flow',
                    'dispatch',
                    0.5,
                    role='style-reviewer',
                    model='sonnet',
                    findings_critical=0,
                    findings_major=0,
                    findings_minor=0,
                )
            )
            lines.append(
                usage_event(
                    f'2026-12-16T10:02:0{i}+00:00',
                    f'guard-run-{i}',
                    'local-guards',
                    'policy-guard',
                    0.1,
                    outcome='deny' if i < 2 else 'allow',
                )
            )
        for i in range(3):
            lines.append(
                usage_event(
                    f'2026-12-16T10:03:0{i}+00:00',
                    f'slow-run-{i}',
                    'code-flow',
                    'style-gate',
                    45.0,
                )
            )
            for r in range(3):
                lines.append(
                    usage_event(
                        f'2026-12-16T10:04:{i}{r}+00:00',
                        f'churn-run-{i}',
                        'code-flow',
                        'review-manifest',
                        0.3,
                        round_kind='post-exit-correctness',
                    )
                )

        log_path = self.write_explicit_log(lines)
        text_res = self.run_report([str(log_path), '--recommend'])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn('recommendations', text_res.stdout)

        json_res = self.run_report([str(log_path), '--recommend', '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(data['total_lines'], 27)
        self.assertEqual(data['valid_events'], 27)
        self.assertEqual(data['skipped_lines'], 0)
        self.assertEqual(data['plugin_counts'], {'code-flow': 22, 'local-guards': 5})
        self.assertEqual(data['outcomes'], {'deny': 2, 'allow': 3})
        self.assertEqual(
            data['surfaces'],
            {
                'code-flow/dispatch': {'count': 10, 'p50': 0.5, 'p95': 1.0},
                'code-flow/review-manifest': {'count': 9, 'p50': 0.3, 'p95': 0.3},
                'code-flow/style-gate': {'count': 3, 'p50': 45.0, 'p95': 45.0},
                'local-guards/policy-guard': {'count': 5, 'p50': 0.1, 'p95': 0.1},
            },
        )
        self.assertEqual(
            data['rounds_by_run'],
            {
                'churn-run-0': ['post-exit-correctness'] * 3,
                'churn-run-1': ['post-exit-correctness'] * 3,
                'churn-run-2': ['post-exit-correctness'] * 3,
            },
        )
        self.assertEqual(
            data['dispatches_by_run'],
            {
                'fail-run-0': [{'role': 'worker', 'model': 'weak-model'}],
                'fail-run-1': [{'role': 'worker', 'model': 'weak-model'}],
                'fail-run-2': [{'role': 'worker', 'model': 'weak-model'}],
                'fail-run-3': [{'role': 'worker', 'model': 'weak-model'}],
                'fail-run-4': [{'role': 'worker', 'model': 'weak-model'}],
                'style-run-0': [{'role': 'style-reviewer', 'model': 'sonnet'}],
                'style-run-1': [{'role': 'style-reviewer', 'model': 'sonnet'}],
                'style-run-2': [{'role': 'style-reviewer', 'model': 'sonnet'}],
                'style-run-3': [{'role': 'style-reviewer', 'model': 'sonnet'}],
                'style-run-4': [{'role': 'style-reviewer', 'model': 'sonnet'}],
            },
        )
        categories = {rec['category'] for rec in data['recommendations']}
        self.assertEqual(
            categories,
            {
                'high_failure_rate',
                'zero_finding_style_review',
                'slow_surface',
                'high_guard_deny_rate',
                'high_round_churn',
            },
        )

    def test_json_without_recommend_emits_all_summary_fields(self):
        lines = fixture_lines() + [
            usage_event(
                '2026-12-16T10:00:08+00:00',
                'run-c',
                'local-guards',
                'policy-guard',
                0.1,
                outcome='allow',
            ),
            'not-json',
        ]
        log_path = self.write_explicit_log(lines)
        res = self.run_report([str(log_path), '--json'])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data['total_lines'], 9)
        self.assertEqual(data['valid_events'], 8)
        self.assertEqual(data['skipped_lines'], 1)
        self.assertEqual(data['plugin_counts'], {'code-flow': 5, 'local-guards': 3})
        self.assertEqual(data['outcomes'], {'allow': 1})
        self.assertEqual(
            data['surfaces'],
            {
                'code-flow/context-pack': {'count': 2, 'p50': 0.5, 'p95': 2.0},
                'code-flow/review-manifest': {'count': 2, 'p50': 1.0, 'p95': 1.5},
                'code-flow/run-check': {'count': 1, 'p50': 0.3, 'p95': 0.3},
                'local-guards/backup-ref': {'count': 2, 'p50': 0.2, 'p95': 0.4},
                'local-guards/policy-guard': {'count': 1, 'p50': 0.1, 'p95': 0.1},
            },
        )
        self.assertEqual(
            data['rounds_by_run'],
            {'run-a': ['initial-correctness', 'final-style']},
        )
        self.assertEqual(
            data['dispatches_by_run'],
            {
                'run-a': [
                    {'role': 'reviewer', 'model': 'glm-4.7'},
                    {'role': 'worker', 'model': 'gpt-6.1'},
                ]
            },
        )
        self.assertEqual(
            data['rounds_summary'],
            {
                'runs': 1,
                'mean': 2.0,
                'median': 2,
                'max': 2,
                'kinds': {'final-style': 1, 'initial-correctness': 1},
            },
        )
        self.assertEqual(
            data['dispatch_summary'],
            {
                'runs': 1,
                'total': 2,
                'mean': 2.0,
                'median': 2,
                'max': 2,
                'roles': {'reviewer': 1, 'worker': 1},
            },
        )
        self.assertEqual(
            data['closeout_summary'],
            {
                'runs': 0,
                'mean_span': 0.0,
                'median_span': 0.0,
                'max_span': 0.0,
                'mean_rounds': 0.0,
                'total_dispatches': 0,
                'total_failed': 0,
                'failed_by_surface': {},
                'failed_with_error': 0,
            },
        )
        self.assertEqual(data['recommendations'], [])

    def test_recommend_flags_avg_retries_at_threshold_without_failures(self):
        lines = [
            usage_event(
                f'2026-12-16T10:00:0{i}+00:00',
                f'retry-run-{i}',
                'code-flow',
                'dispatch',
                1.0,
                status='ok',
                role='worker',
                model='retry-model',
                retries=retries,
            )
            for i, retries in enumerate((0, 1, 1, 1, 2))
        ]
        log_path = self.write_explicit_log(lines)
        res = self.run_report([str(log_path), '--recommend', '--json'])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(len(data['recommendations']), 1)
        rec = data['recommendations'][0]
        self.assertEqual(rec['category'], 'high_failure_rate')
        self.assertEqual(rec['subject'], 'worker=retry-model')
        self.assertIn('avg_retries=1.00', rec['evidence'])

    def test_recommend_ignores_style_events_without_finding_telemetry(self):
        lines = [
            usage_event(
                f'2026-12-16T10:00:0{i}+00:00',
                f'style-no-telemetry-{i}',
                'code-flow',
                'dispatch',
                0.5,
                role='style-reviewer',
                model='sonnet',
            )
            for i in range(3)
        ] + [
            usage_event(
                f'2026-12-16T10:01:0{i}+00:00',
                f'final-style-no-telemetry-{i}',
                'code-flow',
                'review-manifest',
                0.5,
                round_kind='final-style',
            )
            for i in range(3)
        ]
        log_path = self.write_explicit_log(lines)
        res = self.run_report([str(log_path), '--recommend', '--json'])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data['recommendations'], [])

    def test_recommend_does_not_flag_style_review_when_minor_findings_exist(self):
        lines = [
            usage_event(
                f'2026-12-16T10:00:0{i}+00:00',
                f'style-minor-{i}',
                'code-flow',
                'dispatch',
                0.5,
                role='style-reviewer',
                model='sonnet',
                findings_critical=0,
                findings_major=0,
                findings_minor=1 if i == 0 else 0,
            )
            for i in range(5)
        ]
        log_path = self.write_explicit_log(lines)
        res = self.run_report([str(log_path), '--recommend', '--json'])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data['recommendations'], [])

    def test_recommend_clean_log_reports_none(self):
        log_path = self.write_explicit_log(
            [
                usage_event(
                    '2026-12-16T10:00:01+00:00',
                    'r1',
                    'code-flow',
                    'flow:init',
                    0.1,
                )
            ]
        )
        res = self.run_report([str(log_path), '--recommend'])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('none (all surfaces within thresholds)', res.stdout)


class CloseoutRunsTest(ReportTestCase):
    def test_closeout_runs_section_and_json_summarize_flow_runs(self):
        lines = [
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'run-late',
                'code-flow',
                'flow:init',
                0.2,
            ),
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-early',
                'code-flow',
                'flow:init',
                0.1,
                scope_files=6,
                scope_lines=140,
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-early',
                'code-flow',
                'flow:prepare-round',
                0.3,
                groups=2,
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-early',
                'code-flow',
                'flow:ingest-round',
                0.4,
                dispatch_count=2,
                dispatch_seconds=30.5,
                dispatch_seconds_max=18.0,
                outcome='fix',
            ),
            usage_event(
                '2026-12-16T10:02:30+00:00',
                'run-early',
                'code-flow',
                'flow:prepare-round',
                0.1,
                status='fail',
                error='dirty tree',
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-early',
                'code-flow',
                'flow:prepare-round',
                0.2,
                scope_files=7,
                scope_lines=155,
                groups=1,
            ),
            usage_event(
                '2026-12-16T10:06:00+00:00',
                'run-early',
                'code-flow',
                'flow:ingest-round',
                0.2,
                dispatch_count=1,
                dispatch_seconds=12.0,
                dispatch_seconds_max=12.0,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T10:07:00+00:00',
                'run-early',
                'local-guards',
                'policy-guard',
                0.05,
                outcome='allow',
            ),
            usage_event(
                '2026-12-16T09:00:00+00:00',
                'run-non-flow',
                'local-guards',
                'policy-guard',
                0.1,
                outcome='deny',
            ),
        ]
        log_path = self.write_explicit_log(lines)

        text_res = self.run_report([str(log_path)])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn(
            'close-out runs: runs=2, mean_span=3.00m, median_span=0.00m, '
            'max_span=6.00m, mean_rounds=1.00, total_dispatches=3, total_failed=1',
            text_res.stdout,
        )
        self.assertNotIn('run-early: 2026-12-16', text_res.stdout)
        self.assertNotIn('close-out runs by mode', text_res.stdout)
        self.assertNotIn('run-non-flow:', text_res.stdout)

        full_res = self.run_report([str(log_path), '--full'])
        self.assertEqual(full_res.returncode, 0, full_res.stderr)
        self.assertIn(
            'run-early: 2026-12-16T10:00:00+00:00..2026-12-16T10:06:00+00:00 '
            '(6.00m), mode=-, rounds=2, scope=7/155, groups=3, dispatches=3, '
            'inspectors=0, workers=0, worker_s=0.00, worker_tools=0, checks=0, check_seconds=0.00, '
            'dispatch_s=42.50/max=18.00, review_wait=0.00m, failed=1, outcome=clean',
            full_res.stdout,
        )
        self.assertIn(
            'run-late: 2026-12-16T11:00:00+00:00..2026-12-16T11:00:00+00:00 '
            '(0.00m), mode=-, rounds=0, scope=-/-, groups=0, dispatches=0, '
            'inspectors=0, workers=0, worker_s=0.00, worker_tools=0, checks=0, check_seconds=0.00, '
            'dispatch_s=0.00/max=0.00, review_wait=0.00m, failed=0, outcome=-',
            full_res.stdout,
        )
        self.assertNotIn('close-out runs: runs=', full_res.stdout)
        self.assertNotIn('run-non-flow:', full_res.stdout)

        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertNotIn('closeout_runs_by_mode', data)
        self.assertEqual(data['dispatch_durations'], [])
        self.assertEqual(
            data['closeout_runs'],
            [
                {
                    'run': 'run-early',
                    'mode': None,
                    'harness': None,
                    'first_ts': '2026-12-16T10:00:00+00:00',
                    'last_ts': '2026-12-16T10:06:00+00:00',
                    'span_minutes': 6.0,
                    'rounds': 2,
                    'scope_files': 7,
                    'scope_lines': 155,
                    'groups': 3,
                    'dispatches': 3,
                    'dispatch_seconds_sum': 42.5,
                    'dispatch_seconds_max': 18.0,
                    'inspectors': 0,
                    'inspector_seconds': 0.0,
                    'workers': 0,
                    'worker_seconds': 0.0,
                    'worker_tool_calls': 0,
                    'checks': 0,
                    'check_seconds': 0.0,
                    'engine_seconds': 1.3,
                    'review_wait_minutes': 0.0,
                    'failed_events': 1,
                    'failed_by_surface': {'flow:prepare-round': 1},
                    'failed_with_error': 1,
                    'final_outcome': 'clean',
                },
                {
                    'run': 'run-late',
                    'mode': None,
                    'harness': None,
                    'first_ts': '2026-12-16T11:00:00+00:00',
                    'last_ts': '2026-12-16T11:00:00+00:00',
                    'span_minutes': 0.0,
                    'rounds': 0,
                    'scope_files': None,
                    'scope_lines': None,
                    'groups': 0,
                    'dispatches': 0,
                    'dispatch_seconds_sum': 0.0,
                    'dispatch_seconds_max': 0.0,
                    'inspectors': 0,
                    'inspector_seconds': 0.0,
                    'workers': 0,
                    'worker_seconds': 0.0,
                    'worker_tool_calls': 0,
                    'checks': 0,
                    'check_seconds': 0.0,
                    'engine_seconds': 0.2,
                    'review_wait_minutes': 0.0,
                    'failed_events': 0,
                    'failed_by_surface': {},
                    'failed_with_error': 0,
                    'final_outcome': '-',
                },
            ],
        )
        self.assertEqual(
            data['closeout_summary'],
            {
                'runs': 2,
                'mean_span': 3.0,
                'median_span': 0.0,
                'max_span': 6.0,
                'mean_rounds': 1.0,
                'total_dispatches': 3,
                'total_failed': 1,
                'failed_by_surface': {'flow:prepare-round': 1},
                'failed_with_error': 1,
            },
        )
        self.assertEqual(
            data['rounds_summary'],
            {'runs': 0, 'mean': 0.0, 'median': 0, 'max': 0, 'kinds': {}},
        )
        self.assertEqual(
            data['dispatch_summary'],
            {'runs': 0, 'total': 0, 'mean': 0.0, 'median': 0, 'max': 0, 'roles': {}},
        )

    def test_closeout_failed_events_break_down_by_surface(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-fail',
                'code-flow',
                'flow:init',
                0.1,
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-fail',
                'code-flow',
                'run-check',
                1.5,
                status='fail',
                command='ruff check plugins/usage-metrics',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-fail',
                'code-flow',
                'flow:prepare-round',
                0.2,
                status='fail',
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-fail',
                'code-flow',
                'flow:record-fixes',
                0.3,
                status='fail',
                error='dirty tree',
            ),
            usage_event(
                '2026-12-16T10:04:00+00:00',
                'run-fail',
                'local-guards',
                'backup-ref',
                0.05,
                status='fail',
            ),
            usage_event(
                '2026-12-16T10:05:00+00:00',
                'run-fail',
                'code-flow',
                'run-check',
                0.4,
            ),
            usage_event(
                '2026-12-16T10:06:00+00:00',
                'run-fail',
                'code-flow',
                'flow:ingest-round',
                0.2,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T09:30:00+00:00',
                'run-outside',
                'code-flow',
                'run-check',
                0.9,
                status='fail',
                error='outside any close-out run',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        expected = {
            'backup-ref': 1,
            'flow:prepare-round': 1,
            'flow:record-fixes': 1,
            'run-check': 1,
        }

        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual([item['run'] for item in data['closeout_runs']], ['run-fail'])
        run = data['closeout_runs'][0]
        self.assertEqual(run['failed_events'], 2)
        self.assertEqual(run['failed_by_surface'], expected)
        self.assertEqual(run['failed_with_error'], 1)
        summary = data['closeout_summary']
        self.assertEqual(summary['total_failed'], 2)
        self.assertEqual(summary['failed_by_surface'], expected)
        self.assertEqual(summary['failed_with_error'], 1)

        text_res = self.run_report([str(log_path)])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn('total_failed=2', text_res.stdout)
        self.assertIn(
            'failed events by surface (all plugins): backup-ref=1, '
            'flow:prepare-round=1, flow:record-fixes=1, run-check=1 '
            '(total=4, with_error=1)',
            text_res.stdout,
        )

    def test_review_wait_minutes_sums_pairs_and_ignores_unmatched_prepares(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-wait',
                'code-flow',
                'flow:init',
                0.1,
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-wait',
                'code-flow',
                'flow:prepare-round',
                0.2,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:02:30+00:00',
                'run-wait',
                'code-flow',
                'flow:ingest-round',
                0.3,
                dispatch_seconds=30.0,
                outcome='fix',
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-wait',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T10:03:10+00:00',
                'run-wait',
                'code-flow',
                'flow:prepare-round',
                0.1,
                status='fail',
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:04:00+00:00',
                'run-wait',
                'code-flow',
                'flow:prepare-round',
                0.2,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:05:30+00:00',
                'run-wait',
                'code-flow',
                'flow:ingest-round',
                0.2,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T10:06:00+00:00',
                'run-wait',
                'code-flow',
                'flow:prepare-round',
                0.2,
                outcome='dispatch',
            ),
        ]
        log_path = self.write_explicit_log(lines)

        text_res = self.run_report([str(log_path), '--full'])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn(
            'dispatch_s=30.00/max=0.00, review_wait=2.50m, failed=1',
            text_res.stdout,
        )

        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(len(data['closeout_runs']), 1)
        self.assertEqual(data['closeout_runs'][0]['review_wait_minutes'], 2.5)

    def test_review_wait_minutes_clamps_negative_raw_gap_to_zero(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-clamp',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:00:20+00:00',
                'run-clamp',
                'code-flow',
                'flow:ingest-round',
                0.1,
                dispatch_seconds=45.0,
                outcome='fix',
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-clamp',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-clamp',
                'code-flow',
                'flow:ingest-round',
                0.1,
                dispatch_seconds=15.0,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'run-clamp-only',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T11:00:10+00:00',
                'run-clamp-only',
                'code-flow',
                'flow:ingest-round',
                0.1,
                dispatch_seconds=30.0,
                outcome='clean',
            ),
        ]
        log_path = self.write_explicit_log(lines)

        text_res = self.run_report([str(log_path), '--full'])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn(
            'dispatch_s=60.00/max=0.00, review_wait=0.75m, failed=0',
            text_res.stdout,
        )
        self.assertIn(
            'dispatch_s=30.00/max=0.00, review_wait=0.00m, failed=0',
            text_res.stdout,
        )

        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['run-clamp']['review_wait_minutes'], 0.75)
        self.assertEqual(by_run['run-clamp-only']['review_wait_minutes'], 0.0)

    def test_dispatches_counted_only_on_ingest_round(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-dispatch-once',
                'code-flow',
                'flow:prepare-round',
                0.2,
                outcome='dispatch',
                groups=2,
                dispatch_count=2,
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-dispatch-once',
                'code-flow',
                'flow:ingest-round',
                0.2,
                outcome='clean',
                dispatch_count=3,
                dispatch_seconds=15.0,
                dispatch_seconds_max=8.0,
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(len(data['closeout_runs']), 1)
        run = data['closeout_runs'][0]
        self.assertEqual(run['dispatches'], 3)
        self.assertEqual(run['rounds'], 1)

    def test_review_wait_minutes_skips_failed_ingest_before_succeeding_one(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-retry-ingest',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:00:30+00:00',
                'run-retry-ingest',
                'code-flow',
                'flow:ingest-round',
                0.1,
                status='fail',
                dispatch_seconds=10.0,
                error='invalid payload',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-retry-ingest',
                'code-flow',
                'flow:ingest-round',
                0.2,
                status='ok',
                dispatch_seconds=30.0,
                outcome='clean',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(len(data['closeout_runs']), 1)
        run = data['closeout_runs'][0]
        self.assertEqual(run['review_wait_minutes'], 1.5)
        self.assertEqual(run['failed_events'], 1)

    def test_review_wait_minutes_handles_consecutive_prepare_rounds(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-consec-dispatch',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-consec-dispatch',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:04:30+00:00',
                'run-consec-dispatch',
                'code-flow',
                'flow:ingest-round',
                0.1,
                dispatch_seconds=30.0,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'run-consec-cleared',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T11:01:00+00:00',
                'run-consec-cleared',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='fix_style_gate',
            ),
            usage_event(
                '2026-12-16T11:02:00+00:00',
                'run-consec-cleared',
                'code-flow',
                'flow:ingest-round',
                0.1,
                outcome='clean',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['run-consec-dispatch']['review_wait_minutes'], 1.0)
        self.assertEqual(by_run['run-consec-cleared']['review_wait_minutes'], 0.0)

    def test_rounds_excludes_fix_style_gate_prepare_round(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-style-gate',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='fix_style_gate',
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-style-gate',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-style-gate',
                'code-flow',
                'flow:prepare-round',
                0.1,
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-style-gate',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='clean',
            ),
            usage_event(
                '2026-12-16T10:04:00+00:00',
                'run-style-gate',
                'code-flow',
                'flow:prepare-round',
                0.1,
                status='fail',
                outcome='dispatch',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(len(data['closeout_runs']), 1)
        self.assertEqual(data['closeout_runs'][0]['rounds'], 2)

    def test_review_wait_minutes_ignores_retry_ingest_outcomes(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-retry-cov',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-retry-cov',
                'code-flow',
                'flow:ingest-round',
                0.1,
                outcome='retry_coverage',
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-retry-cov',
                'code-flow',
                'flow:ingest-round',
                0.1,
                outcome='checks_and_ready',
                dispatch_count=1,
                dispatch_seconds=30.0,
                dispatch_seconds_max=30.0,
            ),
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'run-retry-acc',
                'code-flow',
                'flow:prepare-round',
                0.1,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T11:00:30+00:00',
                'run-retry-acc',
                'code-flow',
                'flow:ingest-round',
                0.1,
                outcome='retry_acceptance',
            ),
            usage_event(
                '2026-12-16T11:02:30+00:00',
                'run-retry-acc',
                'code-flow',
                'flow:ingest-round',
                0.1,
                outcome='fix',
                dispatch_count=2,
                dispatch_seconds=30.0,
                dispatch_seconds_max=20.0,
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['run-retry-cov']['review_wait_minutes'], 2.5)
        self.assertEqual(by_run['run-retry-cov']['dispatches'], 1)
        self.assertEqual(by_run['run-retry-acc']['review_wait_minutes'], 2.0)
        self.assertEqual(by_run['run-retry-acc']['dispatches'], 2)

    def test_closeout_runs_dispatch_durations_and_modes_with_new_and_old_runs(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-new',
                'code-flow',
                'flow:init',
                0.1,
                mode='standard',
                harness='claude',
                scope_files=4,
                scope_lines=80,
            ),
            usage_event(
                '2026-12-16T10:00:10+00:00',
                'run-new',
                'code-flow',
                'flow:prepare-round',
                0.3,
                round_kind='initial-correctness',
                groups=2,
                outcome='dispatch',
            ),
            usage_event(
                '2026-12-16T10:00:30+00:00',
                'run-new',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='claude-opus-4-6',
                effort='high',
                dispatch_seconds=12.0,
                tool_calls=5,
            ),
            usage_event(
                '2026-12-16T10:00:50+00:00',
                'run-new',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='claude-opus-4-6',
                effort='high',
                dispatch_seconds=24.0,
                tool_calls=9,
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-new',
                'code-flow',
                'flow:ingest-round',
                0.2,
                round_kind='initial-correctness',
                dispatch_count=2,
                dispatch_seconds=36.0,
                dispatch_seconds_max=24.0,
                outcome='fix',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-new',
                'code-flow',
                'flow:dispatch',
                18.5,
                role='worker',
                model='claude-sonnet-4-6',
                effort='medium',
                outcome='done',
                tool_calls=7,
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-new',
                'code-flow',
                'run-check',
                4.5,
                status='ok',
            ),
            usage_event(
                '2026-12-16T10:03:30+00:00',
                'run-new',
                'code-flow',
                'run-check',
                1.5,
                status='fail',
            ),
            usage_event(
                '2026-12-16T10:04:00+00:00',
                'run-check-only',
                'code-flow',
                'run-check',
                3.0,
                status='ok',
            ),
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'run-old',
                'code-flow',
                'flow:init',
                0.2,
                scope_files=2,
                scope_lines=40,
            ),
            usage_event(
                '2026-12-16T11:01:00+00:00',
                'run-old',
                'code-flow',
                'flow:prepare-round',
                0.3,
                groups=1,
            ),
            usage_event(
                '2026-12-16T11:03:00+00:00',
                'run-old',
                'code-flow',
                'flow:ingest-round',
                0.4,
                dispatch_count=1,
                dispatch_seconds=10.0,
                dispatch_seconds_max=10.0,
                outcome='clean',
            ),
        ]
        log_path = self.write_explicit_log(lines)

        text_res = self.run_report([str(log_path), '--full'])
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn(
            'dispatch durations: count, p50 seconds, p95 seconds', text_res.stdout
        )
        self.assertIn(
            'reviewer / initial-correctness / claude-opus-4-6 / high: 2, p50 12.000, p95 24.000',
            text_res.stdout,
        )
        self.assertIn(
            'worker / - / claude-sonnet-4-6 / medium: 1, p50 18.500, p95 18.500',
            text_res.stdout,
        )
        self.assertIn(
            'run-new: 2026-12-16T10:00:00+00:00..2026-12-16T10:02:00+00:00 '
            '(2.00m), mode=standard, rounds=1, scope=4/80, groups=2, dispatches=2, '
            'inspectors=2, workers=1, worker_s=18.50, worker_tools=7, checks=2, check_seconds=6.00, '
            'dispatch_s=36.00/max=24.00, review_wait=0.23m, failed=0, outcome=done',
            text_res.stdout,
        )
        self.assertIn(
            'run-old: 2026-12-16T11:00:00+00:00..2026-12-16T11:03:00+00:00 '
            '(3.00m), mode=-, rounds=1, scope=2/40, groups=1, dispatches=1, '
            'inspectors=0, workers=0, worker_s=0.00, worker_tools=0, checks=0, check_seconds=0.00, '
            'dispatch_s=10.00/max=10.00, review_wait=0.00m, failed=0, outcome=clean',
            text_res.stdout,
        )
        self.assertIn('close-out runs by mode', text_res.stdout)
        self.assertIn(
            'standard: runs=1, median_span=2.00m, median_inspectors=2, median_workers=1',
            text_res.stdout,
        )
        self.assertNotIn('run-check-only:', text_res.stdout)

        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        self.assertEqual(
            data['dispatch_durations'],
            [
                {
                    'role': 'reviewer',
                    'round_kind': 'initial-correctness',
                    'model': 'claude-opus-4-6',
                    'effort': 'high',
                    'count': 2,
                    'p50': 12.0,
                    'p95': 24.0,
                },
                {
                    'role': 'worker',
                    'round_kind': '-',
                    'model': 'claude-sonnet-4-6',
                    'effort': 'medium',
                    'count': 1,
                    'p50': 18.5,
                    'p95': 18.5,
                },
            ],
        )
        self.assertEqual(
            data['closeout_runs_by_mode'],
            {
                'standard': {
                    'runs': 1,
                    'median_span_minutes': 2.0,
                    'median_inspectors': 2,
                    'median_workers': 1,
                }
            },
        )
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(set(by_run), {'run-new', 'run-old'})
        self.assertEqual(by_run['run-new']['mode'], 'standard')
        self.assertEqual(by_run['run-new']['harness'], 'claude')
        self.assertEqual(by_run['run-new']['inspectors'], 2)
        self.assertEqual(by_run['run-new']['inspector_seconds'], 36.0)
        self.assertEqual(by_run['run-new']['workers'], 1)
        self.assertEqual(by_run['run-new']['worker_seconds'], 18.5)
        self.assertEqual(by_run['run-new']['worker_tool_calls'], 7)
        self.assertEqual(by_run['run-new']['checks'], 2)
        self.assertEqual(by_run['run-new']['check_seconds'], 6.0)
        self.assertEqual(by_run['run-new']['engine_seconds'], 0.7)
        self.assertEqual(by_run['run-new']['dispatches'], 2)
        self.assertEqual(by_run['run-new']['dispatch_seconds_sum'], 36.0)
        self.assertIsNone(by_run['run-old']['mode'])
        self.assertIsNone(by_run['run-old']['harness'])
        self.assertEqual(by_run['run-old']['inspectors'], 0)
        self.assertEqual(by_run['run-old']['inspector_seconds'], 0.0)
        self.assertEqual(by_run['run-old']['workers'], 0)
        self.assertEqual(by_run['run-old']['worker_seconds'], 0.0)
        self.assertEqual(by_run['run-old']['worker_tool_calls'], 0)
        self.assertEqual(by_run['run-old']['checks'], 0)
        self.assertEqual(by_run['run-old']['check_seconds'], 0.0)
        self.assertEqual(by_run['run-old']['engine_seconds'], 0.9)
        self.assertEqual(by_run['run-old']['dispatches'], 1)
        self.assertEqual(by_run['run-old']['dispatch_seconds_sum'], 10.0)

    def test_modes_medians_and_non_worker_or_failed_dispatch_filtering(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'fast-1',
                'code-flow',
                'flow:init',
                0.1,
                mode='fast',
                harness='codex',
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'fast-1',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=10.0,
            ),
            usage_event(
                '2026-12-16T10:01:30+00:00',
                'fast-1',
                'code-flow',
                'flow:result',
                0.05,
                status='fail',
                error='bad payload',
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'fast-1',
                'code-flow',
                'flow:dispatch',
                8.0,
                role='scout',
                model='gpt-5.4-mini',
                effort='low',
            ),
            usage_event(
                '2026-12-16T10:02:10+00:00',
                'fast-1',
                'code-flow',
                'flow:dispatch',
                0.01,
                status='fail',
                error='invalid seconds',
            ),
            usage_event(
                '2026-12-16T11:00:00+00:00',
                'fast-2',
                'code-flow',
                'flow:init',
                0.1,
                mode='fast',
                harness='codex',
            ),
            usage_event(
                '2026-12-16T11:02:00+00:00',
                'fast-2',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=20.0,
            ),
            usage_event(
                '2026-12-16T11:03:00+00:00',
                'fast-2',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=30.0,
            ),
            usage_event(
                '2026-12-16T11:06:00+00:00',
                'fast-2',
                'code-flow',
                'flow:dispatch',
                15.0,
                role='worker',
                model='gpt-5.4',
                effort='medium',
            ),
            usage_event(
                '2026-12-16T12:00:00+00:00',
                'fast-3',
                'code-flow',
                'flow:init',
                0.1,
                mode='fast',
                harness='codex',
            ),
            usage_event(
                '2026-12-16T12:01:00+00:00',
                'fast-3',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=40.0,
            ),
            usage_event(
                '2026-12-16T12:02:00+00:00',
                'fast-3',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=50.0,
            ),
            usage_event(
                '2026-12-16T12:03:00+00:00',
                'fast-3',
                'code-flow',
                'flow:result',
                0.05,
                role='reviewer',
                round_kind='initial-correctness',
                model='gpt-5.4',
                effort='high',
                dispatch_seconds=60.0,
            ),
            usage_event(
                '2026-12-16T12:08:00+00:00',
                'fast-3',
                'code-flow',
                'flow:dispatch',
                0.02,
                role='worker',
                model='gpt-5.4',
                effort='medium',
                dispatch_seconds=25.0,
            ),
            usage_event(
                '2026-12-16T12:10:00+00:00',
                'fast-3',
                'code-flow',
                'flow:dispatch',
                35.0,
                role='worker',
                model='gpt-5.4',
                effort='medium',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        json_res = self.run_report([str(log_path), '--json'])
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        data = json.loads(json_res.stdout)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['fast-1']['inspectors'], 1)
        self.assertEqual(by_run['fast-1']['workers'], 0)
        self.assertEqual(by_run['fast-1']['worker_seconds'], 0.0)
        self.assertEqual(by_run['fast-1']['failed_events'], 2)
        self.assertEqual(by_run['fast-3']['workers'], 2)
        self.assertEqual(by_run['fast-3']['worker_seconds'], 60.0)
        self.assertEqual(
            data['closeout_runs_by_mode'],
            {
                'fast': {
                    'runs': 3,
                    'median_span_minutes': 6.0,
                    'median_inspectors': 2,
                    'median_workers': 1,
                }
            },
        )
        self.assertEqual(
            data['dispatch_durations'],
            [
                {
                    'role': 'reviewer',
                    'round_kind': 'initial-correctness',
                    'model': 'gpt-5.4',
                    'effort': 'high',
                    'count': 6,
                    'p50': 30.0,
                    'p95': 60.0,
                },
                {
                    'role': 'scout',
                    'round_kind': '-',
                    'model': 'gpt-5.4-mini',
                    'effort': 'low',
                    'count': 1,
                    'p50': 8.0,
                    'p95': 8.0,
                },
                {
                    'role': 'worker',
                    'round_kind': '-',
                    'model': 'gpt-5.4',
                    'effort': 'medium',
                    'count': 3,
                    'p50': 25.0,
                    'p95': 35.0,
                },
            ],
        )

    def test_precision_and_cache_savings_summarizes_cached_checks_findings_and_retries(
        self,
    ):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-p',
                'code-flow',
                'run-check',
                0.05,
                cached=True,
            ),
            usage_event(
                '2026-12-16T10:00:01+00:00',
                'run-p',
                'code-flow',
                'run-check',
                1.20,
                cached=False,
            ),
            usage_event(
                '2026-12-16T10:00:02+00:00',
                'run-p',
                'code-flow',
                'flow:ingest-round',
                0.20,
                outcome='retry_coverage',
                retries=1,
                retry_reason='coverage',
            ),
            usage_event(
                '2026-12-16T10:00:03+00:00',
                'run-p',
                'code-flow',
                'flow:record-fixes',
                0.30,
                outcome='checks_and_ready',
                findings_fixed=3,
                findings_declined=1,
                worker_seconds=4.5,
                worker_tool_calls=9,
            ),
        ]
        log_path = self.write_explicit_log(lines)
        res_json = self.run_report([str(log_path), '--json'])
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        summary = data['precision_and_cache']
        self.assertEqual(summary['run_check_total'], 2)
        self.assertEqual(summary['run_check_cached'], 1)
        self.assertEqual(summary['cache_hit_rate'], 0.5)
        self.assertEqual(summary['findings_fixed'], 3)
        self.assertEqual(summary['findings_declined'], 1)
        self.assertEqual(summary['finding_fix_rate'], 0.75)
        self.assertEqual(summary['retry_reasons'], {'coverage': 1})
        self.assertEqual(summary['worker_seconds'], 4.5)
        self.assertEqual(summary['worker_tool_calls'], 9)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['run-p']['worker_seconds'], 4.5)
        self.assertEqual(by_run['run-p']['worker_tool_calls'], 9)

        res_text = self.run_report([str(log_path), '--full'])
        self.assertEqual(res_text.returncode, 0, res_text.stderr)
        self.assertIn('worker_s=4.50, worker_tools=9', res_text.stdout)
        self.assertIn('review precision and cache savings', res_text.stdout)
        self.assertIn('cache_hits=1/2 (50.0%)', res_text.stdout)
        self.assertIn('findings_fixed=3, findings_declined=1 (75.0%)', res_text.stdout)
        self.assertIn('worker_seconds=4.50, worker_tool_calls=9', res_text.stdout)
        self.assertIn('retry_reasons: coverage=1', res_text.stdout)

    def test_worker_telemetry_aggregates_dispatch_and_record_fixes(self):
        lines = [
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'run-mix',
                'code-flow',
                'flow:init',
                0.1,
                mode='standard',
            ),
            usage_event(
                '2026-12-16T10:01:00+00:00',
                'run-mix',
                'code-flow',
                'flow:dispatch',
                10.0,
                role='worker',
                tool_calls=4,
            ),
            usage_event(
                '2026-12-16T10:02:00+00:00',
                'run-mix',
                'code-flow',
                'flow:record-fixes',
                0.2,
                outcome='checks_and_ready',
                findings_fixed=2,
                findings_declined=0,
                worker_seconds=4.5,
                worker_tool_calls=9,
            ),
            usage_event(
                '2026-12-16T10:03:00+00:00',
                'run-mix',
                'code-flow',
                'flow:record-fixes',
                0.1,
                status='fail',
                worker_seconds=99.0,
                worker_tool_calls=99,
            ),
        ]
        log_path = self.write_explicit_log(lines)
        res_json = self.run_report([str(log_path), '--json'])
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        by_run = {item['run']: item for item in data['closeout_runs']}
        self.assertEqual(by_run['run-mix']['worker_seconds'], 14.5)
        self.assertEqual(by_run['run-mix']['worker_tool_calls'], 13)
        self.assertEqual(data['precision_and_cache']['worker_seconds'], 14.5)
        self.assertEqual(data['precision_and_cache']['worker_tool_calls'], 13)

        res_text = self.run_report([str(log_path), '--full'])
        self.assertEqual(res_text.returncode, 0, res_text.stderr)
        self.assertIn('worker_s=14.50, worker_tools=13', res_text.stdout)
        self.assertIn('worker_seconds=14.50, worker_tool_calls=13', res_text.stdout)

    def test_closeout_runs_ignore_cli_only_runs(self):
        lines = [
            usage_event(
                '2026-12-16T09:59:00+00:00',
                'cli-only-run',
                'code-flow',
                'flow:cli',
                0.001,
            ),
            usage_event(
                '2026-12-16T10:00:00+00:00',
                'real-run',
                'code-flow',
                'flow:init',
                0.1,
                mode='standard',
            ),
            usage_event(
                '2026-12-16T10:10:00+00:00',
                'real-run',
                'code-flow',
                'flow:ingest-round',
                0.2,
                outcome='clean',
            ),
        ]
        log_path = self.write_explicit_log(lines)
        res_json = self.run_report([str(log_path), '--json'])
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        self.assertEqual([r['run'] for r in data['closeout_runs']], ['real-run'])
        self.assertEqual(data['closeout_runs_by_mode']['standard']['runs'], 1)
        self.assertEqual(
            data['closeout_runs_by_mode']['standard']['median_span_minutes'], 10.0
        )


if __name__ == '__main__':
    unittest.main()
