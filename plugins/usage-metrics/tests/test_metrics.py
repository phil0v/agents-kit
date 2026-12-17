import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
RECORDER_PATH = PACKAGE_ROOT / 'scripts' / 'metrics.py'
SPEC = importlib.util.spec_from_file_location('usage_metrics_recorder', RECORDER_PATH)
recorder = importlib.util.module_from_spec(SPEC)
sys.modules['usage_metrics_recorder'] = recorder
SPEC.loader.exec_module(recorder)

METRICS_ENV_KEYS = (
    'AGENTS_HOME',
    'AGENTS_METRICS',
    'AGENTS_METRICS_DIR',
    'AGENTS_METRICS_MODULE',
    'AGENTS_RUN_ID',
)
EVENT_SCHEMA = {'ts', 'run', 'plugin', 'event', 'status', 'seconds'}


class MetricsTestCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in METRICS_ENV_KEYS:
            os.environ.pop(key, None)
        self.agents_home = Path(tempfile.mkdtemp(prefix='usage-metrics-home-'))
        self.addCleanup(shutil.rmtree, self.agents_home, True)
        self.metrics_dir = self.agents_home / 'metrics-dir'
        os.environ['AGENTS_HOME'] = str(self.agents_home)
        os.environ['AGENTS_METRICS_DIR'] = str(self.metrics_dir)

    def usage_log(self):
        return recorder.usage_log_path()

    def recorded_events(self):
        if not self.metrics_dir.is_dir():
            return []
        events = []
        for path in sorted(self.metrics_dir.glob('usage-*.jsonl')):
            for line in path.read_text(encoding='utf-8').splitlines():
                events.append(json.loads(line))
        return events

    def run_cli(self, arguments):
        return subprocess.run(
            [sys.executable, str(RECORDER_PATH)] + arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )

    def block_target(self):
        blocker = self.agents_home / 'blocker'
        blocker.write_text('occupied', encoding='utf-8')
        os.environ['AGENTS_METRICS_DIR'] = str(blocker / 'nested')


class NewRunIdTest(MetricsTestCase):
    def test_ids_are_distinct_hex_strings(self):
        self.assertRegex(recorder.new_run_id(), r'^[0-9a-f]{32}$')
        self.assertNotEqual(recorder.new_run_id(), recorder.new_run_id())


class RecordTest(MetricsTestCase):
    def test_appends_one_schema_event_creating_the_directory(self):
        self.assertFalse(self.usage_log().exists())
        self.assertTrue(recorder.record('code-flow', 'run-check', 'ok', 1.25))
        event = self.recorded_events()[0]
        self.assertEqual(set(event), EVENT_SCHEMA)
        self.assertEqual(event['plugin'], 'code-flow')
        self.assertEqual(event['event'], 'run-check')
        self.assertEqual(event['status'], 'ok')
        self.assertEqual(event['seconds'], 1.25)
        self.assertEqual(datetime.fromisoformat(event['ts']).utcoffset(), timedelta(0))

    def test_uninherited_events_open_fresh_run_ids(self):
        recorder.record('local-guards', 'backup-ref', 'ok', 1)
        recorder.record('local-guards', 'backup-ref', 'ok', 1)
        first, second = self.recorded_events()
        self.assertNotEqual(first['run'], second['run'])

    def test_run_id_is_inherited_from_agents_run_id(self):
        os.environ['AGENTS_RUN_ID'] = 'run-42'
        recorder.record('local-guards', 'backup-ref', 'ok', 1)
        recorder.record('local-guards', 'deny-git-push', 'fail', 2)
        self.assertEqual(
            [event['run'] for event in self.recorded_events()], ['run-42', 'run-42']
        )

    def test_optional_fields_travel_and_payloads_are_dropped(self):
        recorder.record(
            'code-flow', 'role-profile', 'ok', 3, role='reviewer', model='glm-4.7'
        )
        recorder.record(
            'code-flow', 'review-manifest', 'ok', 4, round_kind='initial-correctness'
        )
        recorder.record(
            'code-flow',
            'run-check',
            'ok',
            5,
            payload='x',
            path='/repo/secret',
            filename='a.txt',
        )
        dispatch, manifest, plain = self.recorded_events()
        self.assertEqual(set(dispatch), EVENT_SCHEMA | {'role', 'model'})
        self.assertEqual(dispatch['role'], 'reviewer')
        self.assertEqual(dispatch['model'], 'glm-4.7')
        self.assertEqual(set(manifest), EVENT_SCHEMA | {'round_kind'})
        self.assertEqual(manifest['round_kind'], 'initial-correctness')
        self.assertEqual(set(plain), EVENT_SCHEMA)

    def test_default_metrics_dir_uses_home_cache_ignoring_agents_home(self):
        os.environ['HOME'] = str(self.agents_home)
        os.environ['AGENTS_HOME'] = str(self.agents_home / 'custom-agents')
        os.environ['AGENTS_METRICS_DIR'] = ''
        self.assertTrue(recorder.record('code-flow', 'run-check', 'ok', 1))
        os.environ.pop('AGENTS_METRICS_DIR')
        self.assertTrue(recorder.record('code-flow', 'run-check', 'ok', 1))
        default_dir = self.agents_home / '.cache' / 'agents-kit' / 'metrics'
        self.assertEqual(recorder.metrics_dir(), default_dir)
        files = list(default_dir.glob('usage-*.jsonl'))
        self.assertEqual(len(files), 1)
        lines = files[0].read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), 2)
        self.assertFalse((self.agents_home / 'custom-agents' / 'metrics').exists())

    def test_daily_rotation_uses_utc_calendar_day(self):
        day_one = datetime(2026, 4, 15, 23, 30, 0, tzinfo=timezone(timedelta(hours=-2)))
        day_two = datetime(2026, 4, 16, 1, 15, 0, tzinfo=timezone(timedelta(hours=3)))
        self.assertEqual(
            recorder.usage_log_path(day_one),
            self.metrics_dir / 'usage-2026-04-16.jsonl',
        )
        self.assertEqual(
            recorder.usage_log_path(day_two),
            self.metrics_dir / 'usage-2026-04-15.jsonl',
        )
        self.assertEqual(
            recorder.usage_log_path('2026-04-17T00:05:00Z'),
            self.metrics_dir / 'usage-2026-04-17.jsonl',
        )
        self.assertEqual(
            recorder.usage_log_path(date(2026, 4, 18)),
            self.metrics_dir / 'usage-2026-04-18.jsonl',
        )
        stamps = iter(
            [
                datetime(2026, 4, 15, 23, 59, 59, tzinfo=timezone.utc),
                datetime(2026, 4, 16, 0, 0, 1, tzinfo=timezone.utc),
            ]
        )

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return next(stamps)

        with mock.patch.object(recorder, 'datetime', FixedDateTime):
            self.assertTrue(recorder.record('code-flow', 'flow:init', 'ok', 0.1))
            self.assertTrue(recorder.record('code-flow', 'flow:status', 'ok', 0.2))
        self.assertEqual(
            [p.name for p in sorted(self.metrics_dir.glob('usage-*.jsonl'))],
            ['usage-2026-04-15.jsonl', 'usage-2026-04-16.jsonl'],
        )

    def test_explicit_run_argument_overrides_agents_run_id(self):
        os.environ['AGENTS_RUN_ID'] = 'env-run'
        self.assertTrue(
            recorder.record('code-flow', 'flow:init', 'ok', 0.2, run='explicit-run')
        )
        self.assertTrue(recorder.record('code-flow', 'flow:status', 'ok', 0.2))
        self.assertEqual(
            [event['run'] for event in self.recorded_events()],
            ['explicit-run', 'env-run'],
        )
        self.assertFalse(recorder.record('code-flow', 'flow:init', 'ok', 0.2, run=''))
        self.assertFalse(recorder.record('code-flow', 'flow:init', 'ok', 0.2, run=99))
        self.assertEqual(len(self.recorded_events()), 2)

    def test_new_optional_fields_store_truncate_and_validate(self):
        long_error = 'e' * 250
        long_command = 'c' * 230
        self.assertTrue(
            recorder.record(
                'code-flow',
                'flow:ingest-round',
                'fail',
                1.2,
                run='run-new',
                mode='full',
                harness='delta',
                effort='high',
                error=long_error,
                command=long_command,
                scope_files=12,
                scope_lines=340,
                groups=3,
                dispatch_count=4,
                tool_calls=17,
                dispatch_seconds=55.5,
                dispatch_seconds_max=20,
                unknown_extra='ignored',
            )
        )
        event = self.recorded_events()[0]
        self.assertEqual(event['run'], 'run-new')
        self.assertEqual(event['mode'], 'full')
        self.assertEqual(event['harness'], 'delta')
        self.assertEqual(event['effort'], 'high')
        self.assertEqual(event['error'], 'e' * 200)
        self.assertEqual(event['command'], 'c' * 200)
        self.assertEqual(event['scope_files'], 12)
        self.assertEqual(event['scope_lines'], 340)
        self.assertEqual(event['groups'], 3)
        self.assertEqual(event['dispatch_count'], 4)
        self.assertEqual(event['tool_calls'], 17)
        self.assertEqual(event['dispatch_seconds'], 55.5)
        self.assertEqual(event['dispatch_seconds_max'], 20.0)
        self.assertNotIn('unknown_extra', event)

        invalid_kwargs = [
            {'mode': ''},
            {'mode': True},
            {'mode': 1},
            {'harness': ''},
            {'harness': False},
            {'harness': 2},
            {'effort': ''},
            {'effort': True},
            {'effort': 3},
            {'error': ''},
            {'error': 123},
            {'command': ''},
            {'command': ['ls']},
            {'scope_files': -1},
            {'scope_files': True},
            {'scope_files': 1.5},
            {'scope_lines': -2},
            {'groups': False},
            {'dispatch_count': -1},
            {'tool_calls': -1},
            {'tool_calls': True},
            {'tool_calls': False},
            {'tool_calls': 1.5},
            {'tool_calls': '5'},
            {'dispatch_seconds': -0.1},
            {'dispatch_seconds': float('nan')},
            {'dispatch_seconds': float('inf')},
            {'dispatch_seconds': True},
            {'dispatch_seconds_max': -1.0},
            {'dispatch_seconds_max': float('-inf')},
            {'dispatch_seconds_max': 'fast'},
            {'dispatch_seconds_max': 10**400},
        ]
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs):
                self.assertFalse(
                    recorder.record('code-flow', 'flow:init', 'ok', 0.1, **kwargs)
                )
        self.assertEqual(len(self.recorded_events()), 1)
        self.assertTrue(
            recorder.record('code-flow', 'flow:init', 'ok', 0.1, tool_calls=0)
        )
        self.assertEqual(self.recorded_events()[1]['tool_calls'], 0)

    def test_precision_and_worker_telemetry_fields_record_and_validate(self):
        self.assertTrue(
            recorder.record(
                'code-flow',
                'flow:record-fixes',
                'ok',
                0.4,
                run='run-worker',
                retry_reason='coverage',
                findings_fixed=3,
                findings_declined=1,
                worker_tool_calls=9,
                worker_seconds=4.5,
                cached=True,
            )
        )
        self.assertTrue(
            recorder.record('code-flow', 'run-check', 'ok', 1.0, cached=False)
        )
        events = self.recorded_events()
        self.assertEqual(events[0]['retry_reason'], 'coverage')
        self.assertEqual(events[0]['findings_fixed'], 3)
        self.assertEqual(events[0]['findings_declined'], 1)
        self.assertEqual(events[0]['worker_tool_calls'], 9)
        self.assertEqual(events[0]['worker_seconds'], 4.5)
        self.assertIs(events[0]['cached'], True)
        self.assertIs(events[1]['cached'], False)

        for kwargs in (
            {'retry_reason': ''},
            {'retry_reason': 1},
            {'findings_fixed': -1},
            {'findings_fixed': True},
            {'findings_declined': -1},
            {'findings_declined': False},
            {'worker_tool_calls': -1},
            {'worker_tool_calls': True},
            {'worker_seconds': -0.5},
            {'worker_seconds': float('nan')},
            {'worker_seconds': True},
            {'cached': 'yes'},
            {'cached': 1},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(
                    recorder.record('code-flow', 'flow:init', 'ok', 0.1, **kwargs)
                )
        self.assertEqual(len(self.recorded_events()), 2)


class RecordNoopTest(MetricsTestCase):
    def test_metrics_off_disables_recording_entirely(self):
        os.environ['AGENTS_METRICS'] = 'off'
        self.assertFalse(recorder.record('code-flow', 'run-check', 'ok', 1))
        self.assertFalse(self.metrics_dir.exists())

    def test_unwritable_target_is_a_silent_noop(self):
        self.block_target()
        self.assertFalse(recorder.record('code-flow', 'run-check', 'ok', 1))
        self.assertFalse(self.usage_log().exists())

    def test_non_finite_seconds_is_a_silent_noop(self):
        for seconds in (float('nan'), float('inf'), float('-inf')):
            with self.subTest(seconds=seconds):
                self.assertFalse(
                    recorder.record('code-flow', 'run-check', 'ok', seconds)
                )
        self.assertFalse(self.usage_log().exists())

    def test_invalid_seconds_and_fields_are_silent_noops(self):
        invalid_calls = [
            ('code-flow', 'run-check', 'ok', True, {}),
            ('code-flow', 'run-check', 'ok', False, {}),
            ('code-flow', 'run-check', 'ok', -1, {}),
            ('code-flow', 'run-check', 'ok', -0.01, {}),
            ('code-flow', 'run-check', 'success', 1, {}),
            ('code-flow', 'run-check', '', 1, {}),
            ('', 'run-check', 'ok', 1, {}),
            ('code-flow', '', 'ok', 1, {}),
            (123, 'run-check', 'ok', 1, {}),
            ('code-flow', None, 'ok', 1, {}),
            ('code-flow', 'run-check', 'ok', 1, {'role': ''}),
            ('code-flow', 'run-check', 'ok', 1, {'model': 42}),
            ('code-flow', 'run-check', 'ok', 1, {'round_kind': ''}),
        ]
        for plugin, event, status, seconds, fields in invalid_calls:
            with self.subTest(
                plugin=plugin,
                event=event,
                status=status,
                seconds=seconds,
                fields=fields,
            ):
                self.assertFalse(
                    recorder.record(plugin, event, status, seconds, **fields)
                )
        self.assertFalse(self.usage_log().exists())


class RecordCliTest(MetricsTestCase):
    def test_cli_appends_the_event_with_optional_fields(self):
        result = self.run_cli(
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'backup-ref',
                '--status',
                'ok',
                '--seconds',
                '2.5',
                '--role',
                'worker',
                '--model',
                'glm-4.7',
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        event = self.recorded_events()[0]
        self.assertEqual(event['plugin'], 'local-guards')
        self.assertEqual(event['event'], 'backup-ref')
        self.assertEqual(event['status'], 'ok')
        self.assertEqual(event['seconds'], 2.5)
        self.assertEqual(event['role'], 'worker')
        self.assertEqual(event['model'], 'glm-4.7')

    def test_cli_records_round_kind(self):
        result = self.run_cli(
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'review-manifest',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--round-kind',
                'final-style',
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded_events()[0]['round_kind'], 'final-style')

    def test_cli_inherits_run_id_from_environment(self):
        os.environ['AGENTS_RUN_ID'] = 'run-7'
        result = self.run_cli(
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'run-check',
                '--status',
                'ok',
                '--seconds',
                '0.1',
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded_events()[0]['run'], 'run-7')

    def test_cli_exits_zero_when_recording_is_disabled(self):
        os.environ['AGENTS_METRICS'] = 'off'
        result = self.run_cli(
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'edit-checks',
                '--status',
                'ok',
                '--seconds',
                '1',
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.usage_log().exists())

    def test_cli_exits_zero_on_unwritable_target(self):
        self.block_target()
        result = self.run_cli(
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'edit-checks',
                '--status',
                'fail',
                '--seconds',
                '1',
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_non_finite_seconds_exits_zero_without_writing(self):
        for text in ('nan', 'inf'):
            with self.subTest(seconds=text):
                result = self.run_cli(
                    [
                        'record',
                        '--plugin',
                        'local-guards',
                        '--event',
                        'edit-checks',
                        '--status',
                        'ok',
                        '--seconds',
                        text,
                    ]
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.usage_log().exists())

    def test_cli_negative_seconds_and_empty_fields_exit_zero_without_writing(self):
        cases = (
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'edit-checks',
                '--status',
                'ok',
                '--seconds',
                '-1',
            ],
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'edit-checks',
                '--status',
                'ok',
                '--seconds',
                '-0.5',
            ],
            [
                'record',
                '--plugin',
                '',
                '--event',
                'edit-checks',
                '--status',
                'ok',
                '--seconds',
                '1',
            ],
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'edit-checks',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--role',
                '',
            ],
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:init',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--mode',
                '',
            ],
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:init',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--harness',
                '',
            ],
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:init',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--effort',
                '',
            ],
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:init',
                '--status',
                'ok',
                '--seconds',
                '1',
                '--tool-calls',
                '-1',
            ],
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):
                result = self.run_cli(arguments)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.usage_log().exists())

    def test_outcome_fields_record_via_api_and_cli_and_reject_invalid_types(self):
        self.assertTrue(
            recorder.record(
                'code-flow',
                'flow:ingest-round',
                'ok',
                1.5,
                outcome='fix',
                findings_critical=1,
                findings_major=2,
                findings_minor=0,
                retries=1,
            )
        )
        res = self.run_cli(
            [
                'record',
                '--plugin',
                'local-guards',
                '--event',
                'policy-guard',
                '--status',
                'ok',
                '--seconds',
                '0.2',
                '--outcome',
                'deny',
                '--findings-critical',
                '3',
                '--findings-major',
                '4',
                '--findings-minor',
                '5',
                '--retries',
                '2',
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        events = self.recorded_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]['outcome'], 'fix')
        self.assertEqual(events[0]['findings_critical'], 1)
        self.assertEqual(events[0]['findings_major'], 2)
        self.assertEqual(events[0]['findings_minor'], 0)
        self.assertEqual(events[0]['retries'], 1)
        self.assertEqual(events[1]['outcome'], 'deny')
        self.assertEqual(events[1]['findings_critical'], 3)
        self.assertEqual(events[1]['findings_major'], 4)
        self.assertEqual(events[1]['findings_minor'], 5)
        self.assertEqual(events[1]['retries'], 2)

        self.assertFalse(
            recorder.record('code-flow', 'flow', 'ok', 1.0, findings_major=True)
        )
        self.assertFalse(recorder.record('code-flow', 'flow', 'ok', 1.0, retries=-1))
        self.assertFalse(recorder.record('code-flow', 'flow', 'ok', 1.0, outcome=''))
        self.assertEqual(len(self.recorded_events()), 2)

    def test_cli_records_run_and_new_fields_with_truncation(self):
        os.environ['AGENTS_RUN_ID'] = 'env-ignored'
        res = self.run_cli(
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:prepare-round',
                '--status',
                'fail',
                '--seconds',
                '0.75',
                '--run',
                'cli-run-9',
                '--error',
                'x' * 250,
                '--command',
                'y' * 220,
                '--scope-files',
                '8',
                '--scope-lines',
                '160',
                '--groups',
                '2',
                '--dispatch-count',
                '3',
                '--tool-calls',
                '14',
                '--mode',
                'fast',
                '--harness',
                'delta',
                '--effort',
                'medium',
                '--dispatch-seconds',
                '19.5',
                '--dispatch-seconds-max',
                '8.25',
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        event = self.recorded_events()[0]
        self.assertEqual(event['run'], 'cli-run-9')
        self.assertEqual(event['mode'], 'fast')
        self.assertEqual(event['harness'], 'delta')
        self.assertEqual(event['effort'], 'medium')
        self.assertEqual(event['error'], 'x' * 200)
        self.assertEqual(event['command'], 'y' * 200)
        self.assertEqual(event['scope_files'], 8)
        self.assertEqual(event['scope_lines'], 160)
        self.assertEqual(event['groups'], 2)
        self.assertEqual(event['dispatch_count'], 3)
        self.assertEqual(event['tool_calls'], 14)
        self.assertEqual(event['dispatch_seconds'], 19.5)
        self.assertEqual(event['dispatch_seconds_max'], 8.25)

    def test_cli_records_worker_and_precision_fields(self):
        res = self.run_cli(
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'flow:record-fixes',
                '--status',
                'ok',
                '--seconds',
                '0.5',
                '--retry-reason',
                'coverage',
                '--findings-fixed',
                '3',
                '--findings-declined',
                '1',
                '--worker-tool-calls',
                '9',
                '--worker-seconds',
                '4.5',
                '--cached',
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        res_uncached = self.run_cli(
            [
                'record',
                '--plugin',
                'code-flow',
                '--event',
                'run-check',
                '--status',
                'ok',
                '--seconds',
                '1.2',
                '--no-cached',
            ]
        )
        self.assertEqual(res_uncached.returncode, 0, res_uncached.stderr)
        events = self.recorded_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]['retry_reason'], 'coverage')
        self.assertEqual(events[0]['findings_fixed'], 3)
        self.assertEqual(events[0]['findings_declined'], 1)
        self.assertEqual(events[0]['worker_tool_calls'], 9)
        self.assertEqual(events[0]['worker_seconds'], 4.5)
        self.assertIs(events[0]['cached'], True)
        self.assertIs(events[1]['cached'], False)

        for bad_args in (
            ['--retry-reason', ''],
            ['--findings-fixed', '-1'],
            ['--findings-declined', '-1'],
            ['--worker-tool-calls', '-1'],
            ['--worker-seconds', '-0.1'],
        ):
            with self.subTest(bad_args=bad_args):
                bad_res = self.run_cli(
                    [
                        'record',
                        '--plugin',
                        'code-flow',
                        '--event',
                        'flow:init',
                        '--status',
                        'ok',
                        '--seconds',
                        '0.1',
                    ]
                    + bad_args
                )
                self.assertEqual(bad_res.returncode, 0, bad_res.stderr)
        self.assertEqual(len(self.recorded_events()), 2)


class MigrateCliTest(MetricsTestCase):
    def write_legacy_log(self, lines, path=None):
        target = path or (self.agents_home / 'metrics' / 'usage.jsonl')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(''.join(line + '\n' for line in lines), encoding='utf-8')
        return target

    def test_migrate_splits_by_utc_day_skips_bad_lines_and_preserves_source(self):
        lines = [
            json.dumps(
                {
                    'ts': '2026-04-10T23:30:00-02:00',
                    'run': 'r1',
                    'plugin': 'code-flow',
                    'event': 'flow:init',
                    'status': 'ok',
                    'seconds': 0.1,
                }
            ),
            json.dumps(
                {
                    'ts': '2026-04-10T12:00:00Z',
                    'run': 'r2',
                    'plugin': 'local-guards',
                    'event': 'policy-guard',
                    'status': 'ok',
                    'seconds': 0.2,
                }
            ),
            'not-json',
            json.dumps([1, 2, 3]),
            json.dumps({'run': 'missing-ts', 'plugin': 'code-flow'}),
            json.dumps({'ts': 'not-a-timestamp', 'run': 'bad-ts'}),
            json.dumps(
                {
                    'ts': '2026-04-11T05:00:00+00:00',
                    'run': 'r3',
                    'plugin': 'code-flow',
                    'event': 'flow:status',
                    'status': 'ok',
                    'seconds': 0.3,
                }
            ),
        ]
        legacy = self.write_legacy_log(lines)
        before_bytes = legacy.read_bytes()

        res = self.run_cli(['migrate'])
        self.assertEqual(res.returncode, 0, res.stderr)
        summary = json.loads(res.stdout)
        self.assertEqual(
            summary,
            {
                'migrated': 3,
                'skipped': 4,
                'files': 2,
                'target': str(self.metrics_dir),
            },
        )
        self.assertEqual(legacy.read_bytes(), before_bytes)
        day10 = (
            (self.metrics_dir / 'usage-2026-04-10.jsonl')
            .read_text(encoding='utf-8')
            .splitlines()
        )
        day11 = (
            (self.metrics_dir / 'usage-2026-04-11.jsonl')
            .read_text(encoding='utf-8')
            .splitlines()
        )
        self.assertEqual([json.loads(line)['run'] for line in day10], ['r2'])
        self.assertEqual([json.loads(line)['run'] for line in day11], ['r1', 'r3'])

    def test_migrate_refuses_existing_daily_files_unless_forced(self):
        legacy = self.write_legacy_log(
            [
                json.dumps(
                    {
                        'ts': '2026-04-10T10:00:00+00:00',
                        'run': 'r-new',
                        'plugin': 'code-flow',
                        'event': 'flow:init',
                        'status': 'ok',
                        'seconds': 0.1,
                    }
                )
            ],
            path=self.agents_home / 'legacy.jsonl',
        )
        custom_target = self.agents_home / 'migrated'
        custom_target.mkdir()
        existing = custom_target / 'usage-2026-04-10.jsonl'
        existing.write_text(
            json.dumps(
                {
                    'ts': '2026-04-10T09:00:00+00:00',
                    'run': 'r-existing',
                    'plugin': 'code-flow',
                    'event': 'flow:init',
                    'status': 'ok',
                    'seconds': 0.1,
                }
            )
            + '\n',
            encoding='utf-8',
        )

        refused = self.run_cli(
            ['migrate', '--from', str(legacy), '--to', str(custom_target)]
        )
        self.assertEqual(refused.returncode, 2)
        self.assertTrue(refused.stderr.strip())
        self.assertEqual(len(existing.read_text(encoding='utf-8').splitlines()), 1)

        forced = self.run_cli(
            ['migrate', '--from', str(legacy), '--to', str(custom_target), '--force']
        )
        self.assertEqual(forced.returncode, 0, forced.stderr)
        summary = json.loads(forced.stdout)
        self.assertEqual(summary['migrated'], 1)
        self.assertEqual(summary['skipped'], 0)
        self.assertEqual(summary['files'], 1)
        self.assertEqual(summary['target'], str(custom_target))
        runs = [
            json.loads(line)['run']
            for line in existing.read_text(encoding='utf-8').splitlines()
        ]
        self.assertEqual(runs, ['r-existing', 'r-new'])

    def test_migrate_missing_source_exits_one(self):
        missing = self.agents_home / 'does-not-exist.jsonl'
        res = self.run_cli(['migrate', '--from', str(missing)])
        self.assertEqual(res.returncode, 1)
        self.assertIn(str(missing), res.stderr)


if __name__ == '__main__':
    unittest.main()
