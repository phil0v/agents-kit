import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import ANY, Mock, call, patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/run-check.py'
RECORDER = (
    Path(__file__).resolve().parents[2] / 'usage-metrics' / 'scripts' / 'metrics.py'
)


class RunCheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.repo = self.directory / 'repository with spaces'
        self.repo.mkdir()
        self.metrics_dir = self.directory / 'metrics'
        env_patch = patch.dict(
            os.environ,
            {
                'AGENTS_HOME': str(self.directory / 'metrics home'),
                'AGENTS_METRICS_DIR': str(self.metrics_dir),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop('AGENTS_CHECK_CACHE_DIR', None)

    def cli(self, *arguments, env_overrides=None):
        env = dict(
            os.environ,
            AGENTS_HOME=str(self.directory / 'metrics home'),
            AGENTS_METRICS_DIR=str(self.metrics_dir),
        )
        if env_overrides:
            for key, value in env_overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
        )
        data = json.loads(result.stdout)
        if data.get('log_path'):
            self.addCleanup(Path(data['log_path']).unlink, missing_ok=True)
        return result.returncode, data

    def run_child(self, code, *arguments):
        return self.cli(
            '--cwd', self.repo, '--', sys.executable, '-c', code, *arguments
        )

    def test_preserves_argv_cwd_output_environment_and_closed_stdin(self):
        arguments = ['a b', '$(touch injected)', 'semi;colon', 'quote"', '--flag']
        command = (
            'import json, os, sys; '
            'print(json.dumps({"arguments": sys.argv[1:], "cwd": os.getcwd(), '
            '"env": {key: os.environ[key] for key in '
            '("CI", "NO_COLOR", "TERM", "PAGER")}, "stdin": sys.stdin.read()})); '
            'print("stderr entry", file=sys.stderr)'
        )
        code, result = self.run_child(command, *arguments)
        self.assertEqual(code, 0)
        self.assertEqual(result['command'], [sys.executable, '-c', command, *arguments])
        self.assertEqual(result['cwd'], str(self.repo.resolve()))
        self.assertEqual(result['exit_status'], 0)
        self.assertFalse(result['timed_out'])
        lines = Path(result['log_path']).read_text().splitlines()
        self.assertIn('stderr entry', lines)
        payload = json.loads(next(line for line in lines if line.startswith('{')))
        self.assertEqual(
            payload,
            {
                'arguments': arguments,
                'cwd': str(self.repo.resolve()),
                'env': {'CI': '1', 'NO_COLOR': '1', 'TERM': 'dumb', 'PAGER': 'cat'},
                'stdin': '',
            },
        )
        self.assertEqual(list(self.repo.iterdir()), [])

    def test_started_ns_records_the_wall_clock_time_before_the_child_runs(self):
        module = runpy.run_path(str(SCRIPT))
        manager = Mock()
        clock = Mock(return_value=1_234)
        launch = Mock(return_value=Mock(pid=12345, returncode=0))
        manager.attach_mock(clock, 'time_ns')
        manager.attach_mock(launch, 'Popen')
        output = io.StringIO()
        with (
            patch.object(
                sys, 'argv', [str(SCRIPT), '--cwd', str(self.repo), '--', 'fixture']
            ),
            patch('time.time_ns', clock),
            patch('subprocess.Popen', launch),
            patch('os.killpg'),
            contextlib.redirect_stdout(output),
        ):
            code = module['main']()
        result = json.loads(output.getvalue())
        self.addCleanup(Path(result['log_path']).unlink, missing_ok=True)
        calls = [name for name, _, _ in manager.mock_calls]

        self.assertEqual(code, 0)
        self.assertEqual(result['started_ns'], 1_234)
        self.assertLess(calls.index('time_ns'), calls.index('Popen'))

    def test_unwritable_output_reports_output_error_json_and_exit_2(self):
        blocker = self.directory / 'blocker'
        blocker.write_text('not a directory\n', encoding='utf-8')
        code, data = self.cli(
            '--cwd',
            self.repo,
            '--output',
            blocker / 'result.json',
            '--',
            sys.executable,
            '-c',
            'pass',
        )
        self.assertEqual(code, 2)
        self.assertEqual(data['exit_status'], 0)
        self.assertIn('output_error', data)
        self.assertFalse((blocker / 'result.json').exists())

    def test_failed_check_runs_once_and_preserves_actual_exit_status(self):
        counter = self.directory / 'execution count'
        command = (
            'from pathlib import Path; import sys; '
            'path = Path(sys.argv[1]); '
            'path.write_text(path.read_text() + "run\\n" if path.exists() else "run\\n"); '
            'print("failure: fixture.py:4"); sys.exit(2)'
        )
        code, result = self.run_child(command, str(counter))
        self.assertEqual(code, 1)
        self.assertEqual(result['exit_status'], 2)
        self.assertFalse(result['timed_out'])
        self.assertEqual(counter.read_text(), 'run\n')
        self.assertEqual(
            Path(result['log_path']).read_text(), 'failure: fixture.py:4\n'
        )

    @unittest.skipUnless(os.name == 'posix', 'requires Unix signal exit statuses')
    def test_signal_exit_is_a_check_failure(self):
        code, result = self.run_child(
            'import os, signal; os.kill(os.getpid(), signal.SIGTERM)'
        )
        self.assertEqual(code, 1)
        self.assertEqual(result['exit_status'], -signal.SIGTERM)
        self.assertFalse(result['timed_out'])

    @unittest.skipUnless(os.name == 'posix', 'requires Unix process groups')
    def test_successful_leader_exit_terminates_its_surviving_descendant(self):
        fifo = self.directory / 'descendant.fifo'
        os.mkfifo(fifo)
        reader = os.fdopen(
            os.open(fifo, os.O_RDONLY | os.O_NONBLOCK), 'rb', buffering=0
        )
        self.addCleanup(reader.close)
        command = '''import os, signal, sys
read_fd, write_fd = os.pipe()
if os.fork() == 0:
    os.close(read_fd)
    output = os.open(sys.argv[1], os.O_WRONLY)
    os.write(output, (str(os.getpgrp()) + "\\n").encode())
    os.write(write_fd, b"ready")
    os.close(write_fd)
    signal.pause()
os.close(write_fd)
assert os.read(read_fd, 5) == b"ready"
os.close(read_fd)
'''

        code, result = self.run_child(command, str(fifo))

        group = int(reader.read(4096))
        self.addCleanup(self.kill_group_if_present, group)
        self.assertEqual(code, 0)
        self.assertEqual(result['exit_status'], 0)
        self.assertFalse(result['timed_out'])
        self.assertEqual(select.select([reader], [], [], 5)[0], [reader])
        self.assertEqual(reader.read(1), b'')

    def kill_group_if_present(self, group):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)

    def test_each_execution_gets_a_unique_log_outside_the_repository(self):
        first_code, first = self.run_child('print("first")')
        second_code, second = self.run_child('print("second")')
        self.assertEqual((first_code, second_code), (0, 0))
        self.assertNotEqual(first['log_path'], second['log_path'])
        self.assertFalse(Path(first['log_path']).is_relative_to(self.repo))
        self.assertEqual(Path(first['log_path']).read_text(), 'first\n')
        self.assertEqual(Path(second['log_path']).read_text(), 'second\n')

    def test_binary_output_is_preserved(self):
        code, result = self.run_child('import os; os.write(1, b"\\xff\\x00")')
        self.assertEqual(code, 0)
        self.assertEqual(Path(result['log_path']).read_bytes(), b'\xff\x00')

    def test_shell_syntax_requires_an_explicit_shell(self):
        code, result = self.cli(
            '--cwd', self.repo, '--', 'bash', '-c', 'printf "%s" "two words"'
        )
        self.assertEqual(code, 0)
        self.assertEqual(Path(result['log_path']).read_text(), 'two words')

    def test_launch_error_is_distinct_from_a_failed_check(self):
        code, result = self.cli(
            '--cwd', self.repo, '--', self.directory / 'missing executable'
        )
        self.assertEqual(code, 2)
        self.assertIsNone(result['exit_status'])
        self.assertFalse(result['timed_out'])
        self.assertIn('error', result)
        self.assertTrue(Path(result['log_path']).is_file())

    def test_usage_errors_emit_json_without_running_a_command(self):
        cases = [
            (),
            ('--cwd', self.repo),
            ('--cwd', self.repo, '--'),
            ('--cwd', self.repo, sys.executable),
            ('--cwd', self.directory / 'missing', '--', sys.executable),
            ('--cwd', SCRIPT, '--', sys.executable),
            ('--cwd', self.repo, '--timeout', '0', '--', sys.executable),
            ('--cwd', self.repo, '--timeout', '-1', '--', sys.executable),
            ('--cwd', self.repo, '--timeout', 'nan', '--', sys.executable),
            ('--cwd', self.repo, '--timeout', 'inf', '--', sys.executable),
            ('--cwd', self.repo, '--timeout', 'invalid', '--', sys.executable),
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                code, result = self.cli(*arguments)
                self.assertEqual(code, 2)
                self.assertIn('error', result)
        self.assertEqual(list(self.repo.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'requires Unix process groups')
    def test_timeout_kills_the_process_group_and_reaps_the_child_once(self):
        module = runpy.run_path(str(SCRIPT))
        process = Mock(pid=12345, returncode=-signal.SIGKILL)
        process.wait.side_effect = [
            subprocess.TimeoutExpired(['fixture'], 7),
            -signal.SIGKILL,
        ]
        output = io.StringIO()
        with (
            patch.object(
                sys,
                'argv',
                [
                    str(SCRIPT),
                    '--cwd',
                    str(self.repo),
                    '--timeout',
                    '7',
                    '--',
                    'fixture',
                ],
            ),
            patch('subprocess.Popen', return_value=process) as launch,
            patch('os.killpg') as kill_group,
            contextlib.redirect_stdout(output),
        ):
            code = module['main']()
        result = json.loads(output.getvalue())
        self.addCleanup(Path(result['log_path']).unlink, missing_ok=True)
        self.assertEqual(code, 1)
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['exit_status'], -signal.SIGKILL)
        launch.assert_called_once_with(
            ['fixture'],
            cwd=self.repo.resolve(),
            env=os.environ
            | {
                'CI': '1',
                'NO_COLOR': '1',
                'TERM': 'dumb',
                'PAGER': 'cat',
            },
            stdin=subprocess.DEVNULL,
            stdout=ANY,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log = launch.call_args.kwargs['stdout']
        self.assertEqual(log.name, result['log_path'])
        kill_group.assert_called_once_with(12345, signal.SIGKILL)
        self.assertEqual(process.wait.call_args_list, [call(timeout=7), call()])

    def test_timeout_kills_the_immediate_child_on_non_posix_systems(self):
        module = runpy.run_path(str(SCRIPT))
        process = Mock(pid=12345, returncode=-9)
        process.wait.side_effect = [subprocess.TimeoutExpired(['fixture'], 7), -9]
        output = io.StringIO()
        with (
            patch.object(
                sys,
                'argv',
                [
                    str(SCRIPT),
                    '--cwd',
                    str(self.repo),
                    '--timeout',
                    '7',
                    '--',
                    'fixture',
                ],
            ),
            patch('subprocess.Popen', return_value=process) as launch,
            patch.dict(module['main'].__globals__, {'Path': type(self.repo)}),
            patch('os.name', 'nt'),
            patch('os.killpg', create=True) as kill_group,
            contextlib.redirect_stdout(output),
        ):
            code = module['main']()
        result = json.loads(output.getvalue())
        self.addCleanup(Path(result['log_path']).unlink, missing_ok=True)
        self.assertEqual(code, 1)
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['exit_status'], -9)
        launch.assert_called_once_with(
            ['fixture'],
            cwd=self.repo.resolve(),
            env=os.environ
            | {
                'CI': '1',
                'NO_COLOR': '1',
                'TERM': 'dumb',
                'PAGER': 'cat',
            },
            stdin=subprocess.DEVNULL,
            stdout=ANY,
            stderr=subprocess.STDOUT,
            start_new_session=False,
        )
        process.kill.assert_called_once_with()
        kill_group.assert_not_called()
        self.assertEqual(process.wait.call_args_list, [call(timeout=7), call()])

    def test_default_timeout_is_300_seconds(self):
        module = runpy.run_path(str(SCRIPT))
        process = Mock(pid=12345, returncode=0)
        output = io.StringIO()
        with (
            patch.object(
                sys, 'argv', [str(SCRIPT), '--cwd', str(self.repo), '--', 'fixture']
            ),
            patch('subprocess.Popen', return_value=process) as launch,
            patch('os.killpg', create=True),
            contextlib.redirect_stdout(output),
        ):
            code = module['main']()
        result = json.loads(output.getvalue())
        self.addCleanup(Path(result['log_path']).unlink, missing_ok=True)
        self.assertEqual(code, 0)
        launch.assert_called_once()
        process.wait.assert_called_once_with(timeout=300)

    @unittest.skipUnless(os.name == 'posix', 'requires Unix process groups')
    def test_process_group_that_already_exited_is_still_reported_as_timed_out(self):
        module = runpy.run_path(str(SCRIPT))
        process = Mock(pid=12345, returncode=0)
        process.wait.side_effect = [subprocess.TimeoutExpired(['fixture'], 300), 0]
        output = io.StringIO()
        with (
            patch.object(
                sys, 'argv', [str(SCRIPT), '--cwd', str(self.repo), '--', 'fixture']
            ),
            patch('subprocess.Popen', return_value=process) as launch,
            patch('os.killpg', side_effect=ProcessLookupError) as kill_group,
            contextlib.redirect_stdout(output),
        ):
            code = module['main']()
        result = json.loads(output.getvalue())
        self.addCleanup(Path(result['log_path']).unlink, missing_ok=True)
        self.assertEqual(code, 1)
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['exit_status'], 0)
        launch.assert_called_once()
        kill_group.assert_called_once_with(12345, signal.SIGKILL)
        self.assertEqual(process.wait.call_args_list, [call(timeout=300), call()])

    @unittest.skipUnless(
        RECORDER.is_file(), 'usage-metrics package is not installed alongside'
    )
    def test_run_id_and_command_are_recorded_in_metrics_without_changing_json_schema(
        self,
    ):
        long_arg = 'x' * 250
        code, result = self.cli(
            '--cwd',
            self.repo,
            '--run-id',
            'run-check-explicit-42',
            '--',
            sys.executable,
            '-c',
            'print("ok")',
            long_arg,
            env_overrides={
                'AGENTS_METRICS': None,
                'AGENTS_METRICS_MODULE': '',
                'AGENTS_RUN_ID': None,
            },
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            set(result),
            {'command', 'cwd', 'exit_status', 'timed_out', 'log_path', 'started_ns'},
        )
        raw = ''.join(
            path.read_text(encoding='utf-8')
            for path in sorted(self.metrics_dir.glob('usage-*.jsonl'))
        )
        events = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['run'], 'run-check-explicit-42')
        self.assertEqual(events[0]['event'], 'run-check')
        self.assertEqual(events[0]['status'], 'ok')
        self.assertEqual(len(events[0]['command']), 200)
        self.assertTrue(
            events[0]['command'].startswith(f'{sys.executable} -c print("ok") ')
        )

    def _init_git_repo(self):
        subprocess.run(['git', 'init', '-q'], cwd=self.repo, check=True)
        subprocess.run(
            ['git', 'config', 'user.email', 'test@example.com'],
            cwd=self.repo,
            check=True,
        )
        subprocess.run(
            ['git', 'config', 'user.name', 'Test User'],
            cwd=self.repo,
            check=True,
        )
        tracked = self.repo / 'app.py'
        tracked.write_text('x = 1\n', encoding='utf-8')
        subprocess.run(['git', 'add', 'app.py'], cwd=self.repo, check=True)
        subprocess.run(
            ['git', 'commit', '-q', '-m', 'init'],
            cwd=self.repo,
            check=True,
        )
        return tracked

    def test_cache_hit_reuses_passing_check_and_invalidates_on_edit(self):
        tracked = self._init_git_repo()
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'run-count.txt'
        script = (
            'from pathlib import Path; import sys; '
            'p = Path(sys.argv[1]); '
            'p.write_text((p.read_text() if p.exists() else "") + "run\\n"); '
            'print("checked")'
        )
        code1, res1 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual(code1, 0)
        self.assertNotIn('cached', res1)
        self.assertEqual(counter.read_text(), 'run\n')

        code2, res2 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual(code2, 0)
        self.assertTrue(res2.get('cached'))
        self.assertEqual(res2['log_path'], res1['log_path'])
        self.assertEqual(res2['started_ns'], res1['started_ns'])
        self.assertEqual(counter.read_text(), 'run\n')

        code3, res3 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--no-cache',
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual(code3, 0)
        self.assertNotIn('cached', res3)
        self.assertEqual(counter.read_text(), 'run\nrun\n')

        tracked.write_text('x = 2\n', encoding='utf-8')
        code4, res4 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual(code4, 0)
        self.assertNotIn('cached', res4)
        self.assertEqual(counter.read_text(), 'run\nrun\nrun\n')

        (self.repo / 'extra.txt').write_text('hi\n', encoding='utf-8')
        code5, res5 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual(code5, 0)
        self.assertNotIn('cached', res5)
        self.assertEqual(counter.read_text(), 'run\nrun\nrun\nrun\n')

    def test_cache_from_subdirectory_invalidates_on_edit_of_dirty_file(self):
        self._init_git_repo()
        package = self.repo / 'pkg'
        package.mkdir()
        module = package / 'mod.py'
        module.write_text('y = 1\n', encoding='utf-8')
        subprocess.run(['git', 'add', 'pkg'], cwd=self.repo, check=True)
        subprocess.run(['git', 'commit', '-q', '-m', 'pkg'], cwd=self.repo, check=True)
        module.write_text('y = 2\n', encoding='utf-8')
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'run-count.txt'
        script = (
            'from pathlib import Path; import sys; '
            'p = Path(sys.argv[1]); '
            'p.write_text((p.read_text() if p.exists() else "") + "run\\n")'
        )

        def run():
            return self.cli(
                '--cwd',
                package,
                '--cache-dir',
                cache_dir,
                '--',
                sys.executable,
                '-c',
                script,
                str(counter),
            )

        self.assertNotIn('cached', run()[1])
        self.assertTrue(run()[1].get('cached'))
        module.write_text('y = 3\n', encoding='utf-8')
        code, result = run()
        self.assertEqual(code, 0)
        self.assertNotIn('cached', result)
        self.assertEqual(counter.read_text(), 'run\nrun\n')

    def _counting_check(self, cache_dir, counter):
        script = (
            'from pathlib import Path; import sys; '
            'p = Path(sys.argv[1]); '
            'p.write_text((p.read_text() if p.exists() else "") + "run\\n")'
        )
        return self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )

    def test_cache_invalidates_on_staged_content_change_with_same_worktree(self):
        tracked = self._init_git_repo()
        tracked.write_text('x = 2\n', encoding='utf-8')
        subprocess.run(['git', 'add', 'app.py'], cwd=self.repo, check=True)
        tracked.write_text('x = 3\n', encoding='utf-8')
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'run-count.txt'
        self.assertNotIn('cached', self._counting_check(cache_dir, counter)[1])
        self.assertTrue(self._counting_check(cache_dir, counter)[1].get('cached'))

        tracked.write_text('x = 4\n', encoding='utf-8')
        subprocess.run(['git', 'add', 'app.py'], cwd=self.repo, check=True)
        tracked.write_text('x = 3\n', encoding='utf-8')
        code, result = self._counting_check(cache_dir, counter)

        self.assertEqual(code, 0)
        self.assertNotIn('cached', result)
        self.assertEqual(counter.read_text(), 'run\nrun\n')

    def test_cache_invalidates_on_executable_bit_change_of_dirty_file(self):
        tracked = self._init_git_repo()
        subprocess.run(
            ['git', 'config', 'core.fileMode', 'false'], cwd=self.repo, check=True
        )
        tracked.write_text('x = 2\n', encoding='utf-8')
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'run-count.txt'
        self.assertNotIn('cached', self._counting_check(cache_dir, counter)[1])
        self.assertTrue(self._counting_check(cache_dir, counter)[1].get('cached'))

        tracked.chmod(0o755)
        code, result = self._counting_check(cache_dir, counter)

        self.assertEqual(code, 0)
        self.assertNotIn('cached', result)
        self.assertEqual(counter.read_text(), 'run\nrun\n')

    def test_failed_checks_are_never_cached(self):
        self._init_git_repo()
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'fail-count.txt'
        script = (
            'from pathlib import Path; import sys; '
            'p = Path(sys.argv[1]); '
            'p.write_text((p.read_text() if p.exists() else "") + "fail\\n"); '
            'sys.exit(1)'
        )
        code1, res1 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        code2, res2 = self.cli(
            '--cwd',
            self.repo,
            '--cache-dir',
            cache_dir,
            '--',
            sys.executable,
            '-c',
            script,
            str(counter),
        )
        self.assertEqual((code1, code2), (1, 1))
        self.assertNotIn('cached', res1)
        self.assertNotIn('cached', res2)
        self.assertEqual(counter.read_text(), 'fail\nfail\n')

    def test_unreadable_dirty_file_bypasses_cache(self):
        self._init_git_repo()
        secret = self.repo / 'unreadable.txt'
        secret.write_text('locked\n', encoding='utf-8')
        cache_dir = self.directory / 'check-cache'
        counter = self.directory / 'unreadable-count.txt'
        script = (
            'from pathlib import Path; import sys; '
            'p = Path(sys.argv[1]); '
            'p.write_text((p.read_text() if p.exists() else "") + "run\\n")'
        )
        if os.geteuid() != 0:
            secret.chmod(0o000)
            self.addCleanup(lambda: secret.chmod(0o644) if secret.exists() else None)
            code1, res1 = self.cli(
                '--cwd',
                self.repo,
                '--cache-dir',
                cache_dir,
                '--',
                sys.executable,
                '-c',
                script,
                str(counter),
            )
            code2, res2 = self.cli(
                '--cwd',
                self.repo,
                '--cache-dir',
                cache_dir,
                '--',
                sys.executable,
                '-c',
                script,
                str(counter),
            )
        else:
            from _support import load_script_module

            module = load_script_module(SCRIPT, 'run_check_unreadable')
            with patch.object(
                module, '_file_sha256', side_effect=PermissionError(13, 'denied')
            ):
                stdout1 = io.StringIO()
                with contextlib.redirect_stdout(stdout1):
                    code1 = module.main(
                        [
                            '--cwd',
                            str(self.repo),
                            '--cache-dir',
                            str(cache_dir),
                            '--',
                            sys.executable,
                            '-c',
                            script,
                            str(counter),
                        ]
                    )
                res1 = json.loads(stdout1.getvalue())
                stdout2 = io.StringIO()
                with contextlib.redirect_stdout(stdout2):
                    code2 = module.main(
                        [
                            '--cwd',
                            str(self.repo),
                            '--cache-dir',
                            str(cache_dir),
                            '--',
                            sys.executable,
                            '-c',
                            script,
                            str(counter),
                        ]
                    )
                res2 = json.loads(stdout2.getvalue())

        self.assertEqual((code1, code2), (0, 0))
        self.assertNotIn('error', res1)
        self.assertNotIn('cached', res1)
        self.assertNotIn('cached', res2)
        self.assertEqual(counter.read_text(), 'run\nrun\n')


if __name__ == '__main__':
    unittest.main()
