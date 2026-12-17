import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
RECORDER = (
    Path(__file__).resolve().parents[2] / 'usage-metrics' / 'scripts' / 'metrics.py'
)
EVENT_FIELDS = {'ts', 'run', 'plugin', 'event', 'status', 'seconds'}


class MetricsEmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'agents-home'
        self.home.mkdir()
        self.metrics_dir = self.root / 'metrics'
        self.repo = self.root / 'repository'
        (self.repo / 'src').mkdir(parents=True)
        (self.repo / 'src' / 'alpha.py').write_text('base\n')
        (self.repo / 'docs.md').write_text('docs\n')
        for arguments in (
            ('init', '-q', '-b', 'main'),
            ('config', 'user.name', 'Metrics Test'),
            ('config', 'user.email', 'metrics@example.test'),
            ('add', '.'),
            ('commit', '-qm', 'Initial fixture'),
        ):
            subprocess.run(
                ['git', '-C', str(self.repo), *arguments],
                check=True,
                capture_output=True,
            )
        (self.repo / 'src' / 'alpha.py').write_text('changed\n')
        self.tmpdir = self.root / 'tmp'
        self.tmpdir.mkdir()
        self.environment = dict(
            os.environ,
            AGENTS_HOME=str(self.home),
            AGENTS_METRICS_DIR=str(self.metrics_dir),
            AGENTS_METRICS_MODULE='',
            TMPDIR=str(self.tmpdir),
        )
        self.environment.pop('AGENTS_RUN_ID', None)
        self.environment.pop('AGENTS_METRICS', None)
        self.environment.pop('AGENTS_CHECK_CACHE_DIR', None)

    def run_script(self, name, *arguments, scripts=None, **overrides):
        return subprocess.run(
            [sys.executable, str((scripts or SCRIPTS) / name), *map(str, arguments)],
            env=dict(self.environment, **overrides),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def raw_metrics(self):
        if not self.metrics_dir.is_dir():
            return ''
        return ''.join(
            path.read_text(encoding='utf-8')
            for path in sorted(self.metrics_dir.glob('usage-*.jsonl'))
        )

    def events(self):
        raw = self.raw_metrics()
        if not raw:
            return []
        return [json.loads(line) for line in raw.splitlines()]

    def install_cache_layout(self):
        scripts = self.root / 'cache' / 'phil0v' / 'code-flow' / '0.3.0' / 'scripts'
        shutil.copytree(SCRIPTS.parent, scripts.parent)
        return scripts

    def install_cache_recorder(self, version, source=RECORDER):
        target = (
            self.root
            / 'cache'
            / 'phil0v'
            / 'usage-metrics'
            / version
            / 'scripts'
            / 'metrics.py'
        )
        target.parent.mkdir(parents=True)
        shutil.copy(source, target)

    def spy_recorder(self, version):
        log = self.root / f'{version}.log'
        stub = self.root / f'{version}.py'
        stub.write_text(
            'import json, sys\n'
            "if __name__ == '__main__':\n"
            f"    with open({str(log)!r}, 'a') as log_file:\n"
            "        log_file.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            'def record(*arguments, **options):\n'
            f"    with open({str(log)!r}, 'a') as log_file:\n"
            "        log_file.write(json.dumps(['record', *arguments]) + '\\n')\n"
        )
        return stub

    def spy_calls(self, version):
        log = self.root / f'{version}.log'
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def ok_invocations(self):
        return {
            'run-check.py': (
                '--cwd',
                self.repo,
                '--',
                sys.executable,
                '-c',
                'print("ok")',
            ),
            'style-gate.py': ('--repo', self.repo, 'docs.md'),
            'review-manifest.py': self.init_arguments(),
            'review-snapshot.py': ('--repo', self.repo),
            'context-pack.py': ('--repo', self.repo, 'docs.md'),
            'role-profile.py': ('--harness', 'codex', '--role', 'reviewer'),
        }

    def init_arguments(self, round_kind='initial-correctness'):
        return (
            'init',
            '--repo',
            self.repo,
            '--scope-from',
            '["src/alpha.py"]',
            '--round-kind',
            round_kind,
            '--group',
            'g1=src/alpha.py',
        )

    def clean_run_check_log(self, result):
        self.addCleanup(
            Path(json.loads(result.stdout)['log_path']).unlink, missing_ok=True
        )

    def assert_event(self, event, name, status, run=None):
        self.assertEqual(
            set(event) - {'round_kind', 'role', 'model', 'command'}, EVENT_FIELDS
        )
        self.assertEqual(
            (event['plugin'], event['event'], event['status']),
            ('code-flow', name, status),
        )
        self.assertRegex(event['ts'], r'^\d{4}-\d{2}-\d{2}T')
        if run is None:
            self.assertRegex(event['run'], r'^[0-9a-f]{32}$')
        else:
            self.assertEqual(event['run'], run)
        self.assertIsInstance(event['seconds'], float)
        self.assertGreaterEqual(event['seconds'], 0.0)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_each_script_records_exactly_one_ok_event(self):
        invocations = self.ok_invocations()
        for index, (name, arguments) in enumerate(invocations.items(), start=1):
            with self.subTest(script=name):
                result = self.run_script(name, *arguments)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if name == 'run-check.py':
                    self.clean_run_check_log(result)
                events = self.events()
                self.assertEqual(len(events), index)
                self.assert_event(events[-1], name[:-3], 'ok')

        run_dir = self.root / 'flow-one-event'
        init_res = self.run_script(
            'flow.py',
            'init',
            '--repo',
            self.repo,
            '--harness',
            'claude',
            '--mode',
            'fast',
            '--run-dir',
            run_dir,
            '--scope',
            'docs.md',
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        run_id = json.loads(init_res.stdout)['run_id']
        events = self.events()
        self.assertEqual(len(events), len(invocations) + 1)
        init_event = events[-1]
        self.assertEqual(init_event['event'], 'flow:init')
        self.assertEqual(init_event['status'], 'ok')
        self.assertEqual(init_event['run'], run_id)
        self.assertEqual(init_event['mode'], 'fast')
        self.assertEqual(init_event['harness'], 'claude')

        dispatch_res = self.run_script(
            'flow.py',
            'dispatch',
            '--run-dir',
            run_dir,
            '--role',
            'worker',
            '--seconds',
            '18.25',
            '--model',
            'claude-sonnet-4-6',
            '--effort',
            'medium',
            '--round-kind',
            'post-exit-correctness',
            '--outcome',
            'done',
            '--tool-calls',
            '11',
        )
        self.assertEqual(
            dispatch_res.returncode, 0, dispatch_res.stdout + dispatch_res.stderr
        )
        events = self.events()
        self.assertEqual(len(events), len(invocations) + 2)
        dispatch_event = events[-1]
        self.assertEqual(dispatch_event['event'], 'flow:dispatch')
        self.assertEqual(dispatch_event['status'], 'ok')
        self.assertEqual(dispatch_event['run'], run_id)
        self.assertEqual(dispatch_event['seconds'], 18.25)
        self.assertEqual(dispatch_event['role'], 'worker')
        self.assertEqual(dispatch_event['model'], 'claude-sonnet-4-6')
        self.assertEqual(dispatch_event['effort'], 'medium')
        self.assertEqual(dispatch_event['round_kind'], 'post-exit-correctness')
        self.assertEqual(dispatch_event['outcome'], 'done')
        self.assertEqual(dispatch_event['tool_calls'], 11)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_cache_layout_resolves_versioned_sibling_recorder(self):
        self.install_cache_recorder('0.2.0')
        scripts = self.install_cache_layout()
        for index, (name, arguments) in enumerate(
            self.ok_invocations().items(), start=1
        ):
            with self.subTest(script=name):
                result = self.run_script(name, *arguments, scripts=scripts)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if name == 'run-check.py':
                    self.clean_run_check_log(result)
                events = self.events()
                self.assertEqual(len(events), index)
                self.assert_event(events[-1], name[:-3], 'ok')

    def test_cache_layout_prefers_the_highest_numeric_version(self):
        versions = ('0.2.0', '0.10.0', '0.9.0', 'preview')
        for version in versions:
            self.install_cache_recorder(version, self.spy_recorder(version))
        scripts = self.install_cache_layout()
        result = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            scripts=scripts,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            [version for version in versions if self.spy_calls(version)], ['0.10.0']
        )
        calls = self.spy_calls('0.10.0')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], ['record', 'code-flow', 'role-profile', 'ok'])
        self.assertIsInstance(calls[0][4], float)
        self.assertEqual(self.events(), [])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_clone_layout_prefers_the_unversioned_sibling(self):
        clone = self.root / 'clone'
        scripts = clone / 'plugins' / 'code-flow' / 'scripts'
        shutil.copytree(SCRIPTS.parent, scripts.parent)
        sibling = clone / 'plugins' / 'usage-metrics' / 'scripts' / 'metrics.py'
        sibling.parent.mkdir(parents=True)
        shutil.copy(RECORDER, sibling)
        cached = clone / 'usage-metrics' / '9.9.9' / 'scripts' / 'metrics.py'
        cached.parent.mkdir(parents=True)
        shutil.copy(self.spy_recorder('cached'), cached)
        result = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            scripts=scripts,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_event(self.events()[0], 'role-profile', 'ok')
        self.assertEqual(self.spy_calls('cached'), [])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_failed_invocations_record_fail_events(self):
        failures = {
            'run-check.py': (
                '--cwd',
                self.repo,
                '--',
                sys.executable,
                '-c',
                'import sys; sys.exit(3)',
            ),
            'style-gate.py': ('--repo', self.root / 'missing', 'docs.md'),
            'review-manifest.py': (
                'validate',
                '--repo',
                self.repo,
                '--manifest',
                self.root / 'missing.json',
            ),
            'review-snapshot.py': ('--repo', self.root / 'missing'),
            'context-pack.py': ('--repo', self.repo, 'src/absent.py'),
            'role-profile.py': ('--harness', 'codex', '--role', 'archivist'),
        }
        for index, (name, arguments) in enumerate(failures.items(), start=1):
            with self.subTest(script=name):
                result = self.run_script(name, *arguments)
                self.assertNotEqual(result.returncode, 0)
                if name == 'run-check.py':
                    self.clean_run_check_log(result)
                events = self.events()
                self.assertEqual(len(events), index)
                self.assert_event(events[-1], name[:-3], 'fail')

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_init_event_carries_round_kind_and_shares_the_echoed_run(self):
        first = self.run_script('review-manifest.py', *self.init_arguments())
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        manifest = json.loads(first.stdout)
        self.assertRegex(manifest['run'], r'^[0-9a-f]{32}$')
        event = self.events()[0]
        self.assertEqual(event['round_kind'], 'initial-correctness')
        self.assertEqual(event['run'], manifest['run'])
        second = self.run_script(
            'review-manifest.py',
            *self.init_arguments('targeted-correctness'),
            AGENTS_RUN_ID=manifest['run'],
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)['run'], manifest['run'])
        events = self.events()
        self.assertEqual(events[1]['round_kind'], 'targeted-correctness')
        self.assertEqual(events[1]['run'], manifest['run'])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_inherited_run_id_is_echoed_and_recorded_verbatim(self):
        result = self.run_script(
            'review-manifest.py',
            *self.init_arguments(),
            AGENTS_RUN_ID='review-coordinate-42',
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['run'], 'review-coordinate-42')
        self.assert_event(
            self.events()[0], 'review-manifest', 'ok', run='review-coordinate-42'
        )

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_non_generating_invocations_emit_plain_events_without_run_echo(self):
        manifest = json.loads(
            self.run_script('review-manifest.py', *self.init_arguments()).stdout
        )
        manifest_path = self.root / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest))
        validated = self.run_script(
            'review-manifest.py',
            'validate',
            '--repo',
            self.repo,
            '--manifest',
            manifest_path,
        )
        self.assertEqual(validated.returncode, 0, validated.stdout + validated.stderr)
        self.assertNotIn('run', json.loads(validated.stdout))
        rendered = self.run_script(
            'review-manifest.py', 'render', '--manifest', manifest_path, '--group', 'g1'
        )
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        self.assertNotIn('run', json.loads(rendered.stdout))
        captured = self.run_script('review-snapshot.py', '--repo', self.repo)
        self.assertEqual(captured.returncode, 0, captured.stdout + captured.stderr)
        self.assertNotIn('run', json.loads(captured.stdout))
        events = self.events()
        self.assertEqual(
            [event['event'] for event in events],
            [
                'review-manifest',
                'review-manifest',
                'review-manifest',
                'review-snapshot',
            ],
        )
        for event in events[1:]:
            self.assertNotIn('round_kind', event)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_failed_init_prints_no_run_field_and_keeps_round_kind_on_the_event(self):
        result = self.run_script(
            'review-manifest.py',
            'init',
            '--repo',
            self.repo,
            '--scope-from',
            '["src/missing.py"]',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/missing.py',
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('run', json.loads(result.stdout))
        event = self.events()[0]
        self.assert_event(event, 'review-manifest', 'fail')
        self.assertEqual(event['round_kind'], 'initial-correctness')

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_metrics_off_records_no_events(self):
        checked = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            AGENTS_METRICS='off',
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.clean_run_check_log(checked)
        initialized = self.run_script(
            'review-manifest.py', *self.init_arguments(), AGENTS_METRICS='off'
        )
        self.assertEqual(
            initialized.returncode, 0, initialized.stdout + initialized.stderr
        )
        self.assertRegex(json.loads(initialized.stdout)['run'], r'^[0-9a-f]{32}$')
        self.assertEqual(self.events(), [])
        self.assertFalse(self.metrics_dir.exists())

    def local_recorder(self):
        stub = self.root / 'local_recorder.py'
        log = self.metrics_dir / 'usage-2026-01-01.jsonl'
        stub.write_text(
            'import json, uuid\n'
            'from pathlib import Path\n'
            'def new_run_id():\n'
            '    return uuid.uuid4().hex\n'
            'def record(plugin, event, status, seconds, **fields):\n'
            f'    log = Path({str(log)!r})\n'
            '    log.parent.mkdir(parents=True, exist_ok=True)\n'
            '    row = {"plugin": plugin, "event": event, "status": status, "seconds": seconds, **fields}\n'
            '    with log.open("a") as handle:\n'
            '        handle.write(json.dumps(row) + "\\n")\n'
        )
        return str(stub)

    def test_unresolved_recorder_is_a_silent_no_op(self):
        missing = '/nonexistent/metrics-emission/metrics.py'
        gate_unresolved = self.run_script(
            'style-gate.py',
            '--repo',
            self.repo,
            'docs.md',
            AGENTS_METRICS_MODULE=missing,
        )
        check_unresolved = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            AGENTS_METRICS_MODULE=missing,
        )
        init_unresolved = self.run_script(
            'review-manifest.py', *self.init_arguments(), AGENTS_METRICS_MODULE=missing
        )
        snapshot_unresolved = self.run_script(
            'review-snapshot.py', '--repo', self.repo, AGENTS_METRICS_MODULE=missing
        )
        self.assertEqual(self.events(), [])
        self.assertFalse(self.metrics_dir.exists())
        recorder = self.local_recorder()
        gate_resolved = self.run_script(
            'style-gate.py',
            '--repo',
            self.repo,
            'docs.md',
            AGENTS_METRICS_MODULE=recorder,
        )
        check_resolved = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            AGENTS_METRICS_MODULE=recorder,
        )
        init_resolved = self.run_script(
            'review-manifest.py',
            *self.init_arguments(),
            AGENTS_METRICS_MODULE=recorder,
        )
        snapshot_resolved = self.run_script(
            'review-snapshot.py',
            '--repo',
            self.repo,
            AGENTS_METRICS_MODULE=recorder,
        )
        self.assertEqual(
            (
                gate_unresolved.returncode,
                gate_unresolved.stdout,
                gate_unresolved.stderr,
            ),
            (gate_resolved.returncode, gate_resolved.stdout, gate_resolved.stderr),
        )
        unresolved_check = json.loads(check_unresolved.stdout)
        resolved_check = json.loads(check_resolved.stdout)
        self.clean_run_check_log(check_unresolved)
        self.clean_run_check_log(check_resolved)
        per_run_keys = {'log_path', 'started_ns'}
        self.assertEqual(unresolved_check.keys(), resolved_check.keys())
        self.assertEqual(
            {
                key: value
                for key, value in unresolved_check.items()
                if key not in per_run_keys
            },
            {
                key: value
                for key, value in resolved_check.items()
                if key not in per_run_keys
            },
        )
        self.assertEqual(check_unresolved.stderr, check_resolved.stderr)
        without_run = {
            key: value
            for key, value in json.loads(init_resolved.stdout).items()
            if key != 'run'
        }
        self.assertEqual(init_unresolved.returncode, init_resolved.returncode)
        self.assertEqual(init_unresolved.stderr, init_resolved.stderr)
        self.assertEqual(
            init_unresolved.stdout,
            json.dumps(without_run, ensure_ascii=True, sort_keys=True) + '\n',
        )
        unresolved_snapshot = json.loads(snapshot_unresolved.stdout)
        resolved_snapshot = json.loads(snapshot_resolved.stdout)
        for snapshot in (unresolved_snapshot, resolved_snapshot):
            snapshot['metrics'].pop('elapsed_seconds')
        self.assertEqual(unresolved_snapshot, resolved_snapshot)
        events = self.events()
        self.assertEqual(
            [event['event'] for event in events],
            ['style-gate', 'run-check', 'review-manifest', 'review-snapshot'],
        )

    def test_init_run_env_with_unresolved_recorder_prints_no_run_field(self):
        missing = '/nonexistent/metrics-emission/metrics.py'
        inherited = self.run_script(
            'review-manifest.py',
            *self.init_arguments(),
            AGENTS_METRICS_MODULE=missing,
            AGENTS_RUN_ID='review-unresolved-1',
        )
        self.assertEqual(inherited.returncode, 0, inherited.stdout + inherited.stderr)
        self.assertNotIn('run', json.loads(inherited.stdout))
        plain = self.run_script(
            'review-manifest.py', *self.init_arguments(), AGENTS_METRICS_MODULE=missing
        )
        self.assertEqual(
            (inherited.returncode, inherited.stdout, inherited.stderr),
            (plain.returncode, plain.stdout, plain.stderr),
        )
        self.assertEqual(self.events(), [])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_compare_answers_record_ok_and_compare_errors_record_fail(self):
        first = self.run_script('review-snapshot.py', '--repo', self.repo)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        before = self.root / 'before.json'
        before.write_text(first.stdout)
        (self.repo / 'src' / 'alpha.py').write_text('different\n')
        second = self.run_script('review-snapshot.py', '--repo', self.repo)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        after = self.root / 'after.json'
        after.write_text(second.stdout)
        differing = self.run_script('review-snapshot.py', 'compare', before, after)
        self.assertEqual(differing.returncode, 1, differing.stdout + differing.stderr)
        self.assertTrue(json.loads(differing.stdout)['changed'])
        failed = self.run_script(
            'review-snapshot.py', 'compare', before, self.root / 'missing-snapshot.json'
        )
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        self.assertIn('error', json.loads(failed.stdout))
        events = self.events()
        self.assertEqual(
            [event['status'] for event in events], ['ok', 'ok', 'ok', 'fail']
        )
        self.assert_event(events[2], 'review-snapshot', 'ok')
        self.assert_event(events[3], 'review-snapshot', 'fail')

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_role_profile_event_carries_resolved_role_and_model(self):
        result = self.run_script(
            'role-profile.py', '--harness', 'codex', '--role', 'reviewer'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        profile = json.loads(result.stdout)
        event = self.events()[0]
        self.assert_event(event, 'role-profile', 'ok')
        self.assertEqual(event['role'], 'reviewer')
        self.assertEqual(event['model'], profile['model'])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_role_profile_records_the_runtime_default_model_marker(self):
        result = self.run_script(
            'role-profile.py', '--harness', 'agentic', '--role', 'worker'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['model'], 'runtime-default')
        self.assertEqual(self.events()[0]['model'], 'runtime-default')

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_dispatch_events_share_one_run_and_order_by_timestamp(self):
        shared = 'review-dispatch-run-7'
        resolved = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            AGENTS_RUN_ID=shared,
        )
        model = json.loads(resolved.stdout)['model']
        packed = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            model,
            'src/alpha.py',
            AGENTS_RUN_ID=shared,
        )
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        self.assertEqual(packed.returncode, 0, packed.stdout + packed.stderr)
        events = self.events()
        self.assertEqual(
            [event['event'] for event in events], ['role-profile', 'context-pack']
        )
        self.assertEqual({event['run'] for event in events}, {shared})
        self.assertEqual(events, sorted(events, key=lambda event: event['ts']))
        self.assertEqual(
            [(event['role'], event['model']) for event in events],
            [('reviewer', model)] * 2,
        )

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_context_pack_without_flags_records_no_role_or_model(self):
        result = self.run_script('context-pack.py', '--repo', self.repo, 'src/alpha.py')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        event = self.events()[0]
        self.assert_event(event, 'context-pack', 'ok')
        self.assertNotIn('role', event)
        self.assertNotIn('model', event)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_context_pack_flags_leave_output_unchanged(self):
        plain = self.run_script(
            'context-pack.py', '--repo', self.repo, '--format', 'json', 'src/alpha.py'
        )
        flagged = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            '--format',
            'json',
            'src/alpha.py',
        )
        self.assertEqual(
            (plain.returncode, plain.stdout, plain.stderr),
            (flagged.returncode, flagged.stdout, flagged.stderr),
        )

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_failed_dispatch_records_fail_events(self):
        unresolved = self.run_script(
            'role-profile.py', '--harness', 'codex', '--role', 'archivist'
        )
        missing = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            'src/absent.py',
        )
        self.assertEqual(
            unresolved.returncode, 2, unresolved.stdout + unresolved.stderr
        )
        self.assertEqual(missing.returncode, 2, missing.stdout + missing.stderr)
        events = self.events()
        self.assertEqual(
            [(event['event'], event['status']) for event in events],
            [('role-profile', 'fail'), ('context-pack', 'fail')],
        )
        self.assertEqual(events[0]['role'], 'archivist')
        self.assertNotIn('model', events[0])
        self.assertEqual(
            (events[1]['role'], events[1]['model']), ('reviewer', 'runtime-default')
        )

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_dispatch_metrics_off_records_no_events(self):
        resolved = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            AGENTS_METRICS='off',
        )
        packed = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            'src/alpha.py',
            AGENTS_METRICS='off',
        )
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        self.assertEqual(packed.returncode, 0, packed.stdout + packed.stderr)
        self.assertEqual(self.events(), [])
        self.assertFalse(self.metrics_dir.exists())

    def test_dispatch_unresolved_recorder_is_a_silent_no_op(self):
        missing_module = '/nonexistent/metrics-emission/metrics.py'
        profile_unresolved = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            AGENTS_METRICS_MODULE=missing_module,
        )
        pack_unresolved = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            'src/alpha.py',
            AGENTS_METRICS_MODULE=missing_module,
        )
        self.assertEqual(self.events(), [])
        self.assertFalse(self.metrics_dir.exists())
        recorder = self.local_recorder()
        profile_resolved = self.run_script(
            'role-profile.py',
            '--harness',
            'codex',
            '--role',
            'reviewer',
            AGENTS_METRICS_MODULE=recorder,
        )
        pack_resolved = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            'src/alpha.py',
            AGENTS_METRICS_MODULE=recorder,
        )
        self.assertEqual(
            (
                profile_unresolved.returncode,
                profile_unresolved.stdout,
                profile_unresolved.stderr,
            ),
            (
                profile_resolved.returncode,
                profile_resolved.stdout,
                profile_resolved.stderr,
            ),
        )
        self.assertEqual(
            (
                pack_unresolved.returncode,
                pack_unresolved.stdout,
                pack_unresolved.stderr,
            ),
            (pack_resolved.returncode, pack_resolved.stdout, pack_resolved.stderr),
        )
        self.assertEqual(
            [event['event'] for event in self.events()],
            ['role-profile', 'context-pack'],
        )

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_dispatch_events_carry_no_paths_or_payloads(self):
        marker = 'dispatch-marker'
        (self.repo / f'{marker}.py').write_text('def marked():\n    pass\n')
        resolved = self.run_script(
            'role-profile.py', '--harness', 'codex', '--role', 'reviewer'
        )
        packed = self.run_script(
            'context-pack.py',
            '--repo',
            self.repo,
            '--role',
            'reviewer',
            '--model',
            'runtime-default',
            f'{marker}.py',
        )
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        self.assertEqual(packed.returncode, 0, packed.stdout + packed.stderr)
        raw = self.raw_metrics()
        self.assertNotIn(marker, raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn('src/alpha.py', raw)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_events_carry_no_paths_or_payloads(self):
        marker = 'metrics-emission-marker'
        (self.repo / f'{marker}.md').write_text('marked\n')
        checked = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--',
            sys.executable,
            '-c',
            'import os; print(os.environ["PAYLOAD_MARKER"])',
            PAYLOAD_MARKER=marker,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.clean_run_check_log(checked)
        gated = self.run_script('style-gate.py', '--repo', self.repo, f'{marker}.md')
        self.assertEqual(gated.returncode, 0, gated.stdout + gated.stderr)
        initialized = self.run_script(
            'review-manifest.py',
            'init',
            '--repo',
            self.repo,
            '--scope-from',
            json.dumps([f'{marker}.md']),
            '--round-kind',
            'final-style',
            '--group',
            f'g1={marker}.md',
        )
        self.assertEqual(
            initialized.returncode, 0, initialized.stdout + initialized.stderr
        )
        raw = self.raw_metrics()
        self.assertNotIn(marker, raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn('src/alpha.py', raw)
        self.assertEqual(len(self.events()), 3)

    def test_legacy_recorder_without_run_keyword_retries_once(self):
        legacy = self.root / 'legacy_recorder.py'
        log = self.root / 'legacy.log'
        legacy.write_text(
            'import json\n'
            'from pathlib import Path\n'
            'def record(plugin, event, status, seconds, outcome=None, error=None, command=None, role=None, model=None, round_kind=None):\n'
            f'    with Path({str(log)!r}).open("a") as handle:\n'
            '        handle.write(json.dumps({"plugin": plugin, "event": event, "status": status, "command": command}) + "\\n")\n',
            encoding='utf-8',
        )
        result = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--run-id',
            'legacy-run-1',
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            AGENTS_METRICS_MODULE=str(legacy),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.clean_run_check_log(result)
        rows = [
            json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['event'], 'run-check')
        self.assertEqual(rows[0]['status'], 'ok')
        self.assertIn('print("ok")', rows[0]['command'])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_flow_run_id_metrics_and_errors_without_agents_run_id_env(self):
        run_dir = self.root / 'flow-run'
        init_res = self.run_script(
            'flow.py',
            'init',
            '--repo',
            self.repo,
            '--harness',
            'claude',
            '--run-dir',
            run_dir,
            '--scope',
            'docs.md',
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        init_out = json.loads(init_res.stdout)
        run_id = init_out['run_id']
        self.assertEqual(init_out['scope_files'], 1)

        prep_res = self.run_script('flow.py', 'prepare-round', '--run-dir', run_dir)
        self.assertEqual(prep_res.returncode, 0, prep_res.stdout + prep_res.stderr)
        prep_out = json.loads(prep_res.stdout)
        self.assertEqual(prep_out['scope_files'], 1)
        self.assertEqual(prep_out['groups'], 1)
        self.assertEqual(prep_out['dispatch_count'], 1)
        self.assertGreaterEqual(prep_out['scope_lines'], 0)

        ingest_res = self.run_script(
            'flow.py',
            'ingest-round',
            '--run-dir',
            run_dir,
            '--results',
            json.dumps(
                [
                    {
                        'group': 'g1',
                        'read': ['docs.md'],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 12.5,
                    }
                ]
            ),
        )
        self.assertEqual(
            ingest_res.returncode, 0, ingest_res.stdout + ingest_res.stderr
        )
        ingest_out = json.loads(ingest_res.stdout)
        self.assertEqual(ingest_out['dispatch_count'], 1)
        self.assertEqual(ingest_out['dispatch_seconds'], 12.5)
        self.assertEqual(ingest_out['dispatch_seconds_max'], 12.5)

        status_res = self.run_script('flow.py', 'status', '--run-dir', run_dir)
        self.assertEqual(
            status_res.returncode, 0, status_res.stdout + status_res.stderr
        )

        fail_res = self.run_script(
            'flow.py',
            'record-fixes',
            '--run-dir',
            run_dir,
            '--dispositions',
            json.dumps([{'id': 'F999'}]),
        )
        self.assertEqual(fail_res.returncode, 2)

        flow_events = [
            event for event in self.events() if event['event'].startswith('flow:')
        ]
        self.assertEqual(
            [event['event'] for event in flow_events],
            [
                'flow:init',
                'flow:prepare-round',
                'flow:ingest-round',
                'flow:status',
                'flow:record-fixes',
            ],
        )
        self.assertEqual({event['run'] for event in flow_events}, {run_id})
        self.assertEqual(flow_events[0]['scope_files'], 1)
        self.assertEqual(flow_events[0]['mode'], 'standard')
        self.assertEqual(flow_events[0]['harness'], 'claude')
        self.assertEqual(flow_events[1]['scope_files'], 1)
        self.assertEqual(flow_events[1]['scope_lines'], prep_out['scope_lines'])
        self.assertEqual(flow_events[1]['groups'], 1)
        self.assertEqual(flow_events[1]['round_kind'], 'initial-correctness')
        self.assertNotIn('mode', flow_events[1])
        self.assertNotIn('dispatch_count', flow_events[1])
        self.assertEqual(flow_events[2]['round_kind'], 'initial-correctness')
        self.assertEqual(flow_events[2]['retries'], 0)
        self.assertEqual(flow_events[2]['dispatch_count'], 1)
        self.assertEqual(flow_events[2]['dispatch_seconds'], 12.5)
        self.assertEqual(flow_events[2]['dispatch_seconds_max'], 12.5)
        self.assertEqual(flow_events[4]['status'], 'fail')
        self.assertIn('unknown finding id: F999', flow_events[4]['error'])

    def test_empty_run_id_omits_run_keyword_when_recording(self):
        result = self.run_script(
            'run-check.py',
            '--cwd',
            self.repo,
            '--run-id',
            '',
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            AGENTS_METRICS_MODULE=self.local_recorder(),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.clean_run_check_log(result)
        events = self.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'run-check')
        self.assertEqual(events[0]['status'], 'ok')
        self.assertNotIn('run', events[0])

    def test_flow_empty_error_message_omits_error_field(self):
        code = (
            'import sys; '
            f'sys.path.insert(0, {str(SCRIPTS)!r}); '
            'import flow; '
            'flow.HANDLERS["status"] = lambda _args: (_ for _ in ()).throw(ValueError("")); '
            'sys.exit(flow.main(["status", "--run-dir", "unused"]))'
        )
        env = dict(self.environment, AGENTS_METRICS_MODULE=self.local_recorder())
        proc = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True,
            text=True,
            env=env,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 2)
        events = self.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'flow:status')
        self.assertEqual(events[0]['status'], 'fail')
        self.assertNotIn('error', events[0])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_flow_retry_ingest_omits_dispatch_metrics_until_closing_ingest(self):
        cases = (
            (
                'retry_coverage',
                (),
                [
                    {
                        'group': 'g1',
                        'read': [],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 5.0,
                    }
                ],
                [
                    {
                        'group': 'g1',
                        'read': ['docs.md'],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 12.5,
                    }
                ],
                5.0,
                12.5,
            ),
            (
                'retry_acceptance',
                (
                    '--acceptance',
                    json.dumps(
                        [
                            {
                                'id': 'A1',
                                'text': 'Docs cover change',
                                'source': 'spec#1',
                                'group': 'g1',
                            }
                        ]
                    ),
                ),
                [
                    {
                        'group': 'g1',
                        'read': ['docs.md'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A1',
                                'status': 'blocked',
                                'reason': 'missing evidence',
                            }
                        ],
                        'dispatch_seconds': 4.0,
                    }
                ],
                [
                    {
                        'group': 'g1',
                        'read': ['docs.md'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A1',
                                'status': 'met, untested',
                                'source': 'docs.md:1',
                            }
                        ],
                        'dispatch_seconds': 9.5,
                    }
                ],
                4.0,
                9.5,
            ),
        )
        for (
            retry_action,
            init_extra,
            retry_results,
            closing_results,
            retry_seconds,
            closing_seconds,
        ) in cases:
            with self.subTest(retry_action=retry_action):
                run_dir = self.root / f'flow-{retry_action}'
                init_res = self.run_script(
                    'flow.py',
                    'init',
                    '--repo',
                    self.repo,
                    '--harness',
                    'claude',
                    '--run-dir',
                    run_dir,
                    '--scope',
                    'docs.md',
                    *init_extra,
                )
                self.assertEqual(
                    init_res.returncode, 0, init_res.stdout + init_res.stderr
                )
                run_id = json.loads(init_res.stdout)['run_id']

                prep_res = self.run_script(
                    'flow.py', 'prepare-round', '--run-dir', run_dir
                )
                self.assertEqual(
                    prep_res.returncode, 0, prep_res.stdout + prep_res.stderr
                )

                retry_res = self.run_script(
                    'flow.py',
                    'ingest-round',
                    '--run-dir',
                    run_dir,
                    '--results',
                    json.dumps(retry_results),
                )
                self.assertEqual(
                    retry_res.returncode, 0, retry_res.stdout + retry_res.stderr
                )
                retry_out = json.loads(retry_res.stdout)
                self.assertEqual(retry_out['action'], retry_action)
                self.assertEqual(retry_out['dispatch_count'], 1)
                self.assertEqual(retry_out['dispatch_seconds'], retry_seconds)

                closing_res = self.run_script(
                    'flow.py',
                    'ingest-round',
                    '--run-dir',
                    run_dir,
                    '--results',
                    json.dumps(closing_results),
                )
                self.assertEqual(
                    closing_res.returncode,
                    0,
                    closing_res.stdout + closing_res.stderr,
                )
                closing_out = json.loads(closing_res.stdout)
                self.assertEqual(closing_out['action'], 'checks_and_ready')

                ingest_events = [
                    event
                    for event in self.events()
                    if event['run'] == run_id and event['event'] == 'flow:ingest-round'
                ]
                self.assertEqual(len(ingest_events), 2)
                retry_event, closing_event = ingest_events
                self.assertEqual(retry_event['outcome'], retry_action)
                self.assertEqual(retry_event['round_kind'], 'initial-correctness')
                self.assertEqual(retry_event['retries'], 1)
                for field in (
                    'dispatch_count',
                    'dispatch_seconds',
                    'dispatch_seconds_max',
                ):
                    self.assertNotIn(field, retry_event)
                self.assertEqual(closing_event['outcome'], 'checks_and_ready')
                self.assertEqual(closing_event['round_kind'], 'initial-correctness')
                self.assertEqual(closing_event['retries'], 0)
                self.assertEqual(closing_event['dispatch_count'], 1)
                self.assertEqual(closing_event['dispatch_seconds'], closing_seconds)
                self.assertEqual(closing_event['dispatch_seconds_max'], closing_seconds)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_flow_result_event_carries_profile_overrides_tool_calls_and_merge_retry(
        self,
    ):
        run_dir = self.root / 'flow-result-events'
        acceptance = [
            {
                'id': 'A1',
                'text': 'Docs cover change',
                'source': 'spec#1',
                'group': 'g1',
            }
        ]
        init_res = self.run_script(
            'flow.py',
            'init',
            '--repo',
            self.repo,
            '--harness',
            'codex',
            '--mode',
            'thorough',
            '--run-dir',
            run_dir,
            '--scope',
            'docs.md',
            '--acceptance',
            json.dumps(acceptance),
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        run_id = json.loads(init_res.stdout)['run_id']

        prep_res = self.run_script('flow.py', 'prepare-round', '--run-dir', run_dir)
        self.assertEqual(prep_res.returncode, 0, prep_res.stdout + prep_res.stderr)
        prep_out = json.loads(prep_res.stdout)
        dispatch_info = prep_out['dispatches'][0]

        before_result = len(self.events())
        first_res = self.run_script(
            'flow.py',
            'result',
            '--run-dir',
            run_dir,
            '--result',
            json.dumps(
                {
                    'group': 'g1',
                    'read': ['docs.md'],
                    'findings': [],
                    'acceptance': [
                        {
                            'id': 'A1',
                            'status': 'blocked',
                            'reason': 'missing check',
                        }
                    ],
                    'dispatch_seconds': 11.25,
                    'tool_calls': 7,
                }
            ),
        )
        self.assertEqual(first_res.returncode, 0, first_res.stdout + first_res.stderr)
        self.assertEqual(len(self.events()), before_result + 1)

        retry_ingest = self.run_script('flow.py', 'ingest-round', '--run-dir', run_dir)
        self.assertEqual(
            retry_ingest.returncode, 0, retry_ingest.stdout + retry_ingest.stderr
        )
        self.assertEqual(json.loads(retry_ingest.stdout)['action'], 'retry_acceptance')

        before_merge = len(self.events())
        merge_res = self.run_script(
            'flow.py',
            'result',
            '--run-dir',
            run_dir,
            '--merge',
            '--result',
            json.dumps(
                {
                    'group': 'g1',
                    'read': ['docs.md'],
                    'findings': [],
                    'acceptance': [
                        {
                            'id': 'A1',
                            'status': 'met, untested',
                            'source': 'docs.md:1',
                        }
                    ],
                    'dispatch_seconds': 4.5,
                    'model': 'custom-model',
                    'effort': 'low',
                    'tool_calls': 3,
                }
            ),
        )
        self.assertEqual(merge_res.returncode, 0, merge_res.stdout + merge_res.stderr)
        self.assertEqual(len(self.events()), before_merge + 1)

        result_events = [
            event
            for event in self.events()
            if event['run'] == run_id and event['event'] == 'flow:result'
        ]
        self.assertEqual(len(result_events), 2)
        first_event, retry_event = result_events
        self.assertEqual(first_event['role'], dispatch_info['role'])
        self.assertEqual(first_event['round_kind'], 'initial-correctness')
        self.assertEqual(first_event['model'], dispatch_info['model'])
        if dispatch_info['effort'] is not None:
            self.assertEqual(first_event['effort'], dispatch_info['effort'])
        self.assertEqual(first_event['dispatch_seconds'], 11.25)
        self.assertEqual(first_event['tool_calls'], 7)

        self.assertEqual(retry_event['role'], dispatch_info['role'])
        self.assertEqual(retry_event['round_kind'], 'initial-correctness')
        self.assertEqual(retry_event['model'], 'custom-model')
        self.assertEqual(retry_event['effort'], 'low')
        self.assertEqual(retry_event['dispatch_seconds'], 4.5)
        self.assertEqual(retry_event['tool_calls'], 3)

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_flow_dispatch_validates_inputs_and_records_explicit_seconds_including_zero(
        self,
    ):
        run_dir = self.root / 'flow-dispatch-run'
        init_res = self.run_script(
            'flow.py',
            'init',
            '--repo',
            self.repo,
            '--harness',
            'claude',
            '--run-dir',
            run_dir,
            '--scope',
            'docs.md',
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        run_id = json.loads(init_res.stdout)['run_id']

        before = len(self.events())
        zero_res = self.run_script(
            'flow.py',
            'dispatch',
            '--run-dir',
            run_dir,
            '--role',
            'worker',
            '--seconds',
            '0',
        )
        self.assertEqual(zero_res.returncode, 0, zero_res.stdout + zero_res.stderr)
        events = self.events()
        self.assertEqual(len(events), before + 1)
        zero_event = events[-1]
        self.assertEqual(zero_event['event'], 'flow:dispatch')
        self.assertEqual(zero_event['status'], 'ok')
        self.assertEqual(zero_event['run'], run_id)
        self.assertEqual(zero_event['role'], 'worker')
        self.assertEqual(zero_event['seconds'], 0.0)
        self.assertNotIn('outcome', zero_event)

        missing_dir = self.root / 'missing-run-dir'
        invalid_cases = (
            (
                'missing_run_dir',
                ('--run-dir', missing_dir, '--role', 'worker', '--seconds', '1'),
            ),
            ('empty_role', ('--run-dir', run_dir, '--role', '   ', '--seconds', '1')),
            (
                'negative_seconds',
                ('--run-dir', run_dir, '--role', 'worker', '--seconds', '-1'),
            ),
            (
                'nan_seconds',
                ('--run-dir', run_dir, '--role', 'worker', '--seconds', 'nan'),
            ),
            (
                'inf_seconds',
                ('--run-dir', run_dir, '--role', 'worker', '--seconds', 'inf'),
            ),
            (
                'empty_model',
                (
                    '--run-dir',
                    run_dir,
                    '--role',
                    'worker',
                    '--seconds',
                    '1',
                    '--model',
                    '',
                ),
            ),
            (
                'empty_effort',
                (
                    '--run-dir',
                    run_dir,
                    '--role',
                    'worker',
                    '--seconds',
                    '1',
                    '--effort',
                    ' ',
                ),
            ),
            (
                'empty_round_kind',
                (
                    '--run-dir',
                    run_dir,
                    '--role',
                    'worker',
                    '--seconds',
                    '1',
                    '--round-kind',
                    '',
                ),
            ),
            (
                'empty_outcome',
                (
                    '--run-dir',
                    run_dir,
                    '--role',
                    'worker',
                    '--seconds',
                    '1',
                    '--outcome',
                    '',
                ),
            ),
            (
                'negative_tool_calls',
                (
                    '--run-dir',
                    run_dir,
                    '--role',
                    'worker',
                    '--seconds',
                    '1',
                    '--tool-calls',
                    '-1',
                ),
            ),
        )
        for label, args in invalid_cases:
            with self.subTest(case=label):
                count_before = len(self.events())
                res = self.run_script('flow.py', 'dispatch', *args)
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                all_events = self.events()
                self.assertEqual(len(all_events), count_before + 1)
                self.assertEqual(all_events[-1]['event'], 'flow:dispatch')
                self.assertEqual(all_events[-1]['status'], 'fail')
                self.assertIn('error', all_events[-1])


if __name__ == '__main__':
    unittest.main()
