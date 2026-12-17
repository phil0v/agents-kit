import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, load_script_module  # noqa: E402

VERIFY_SCRIPT = ROOT / 'scripts' / 'verify-regression.py'


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _worktree_paths(repo):
    raw = _git(repo, 'worktree', 'list', '--porcelain')
    paths = []
    for line in raw.splitlines():
        if line.startswith('worktree '):
            paths.append(Path(line[len('worktree ') :]).resolve())
    return paths


class VerifyRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q', '-b', 'main')
        _git(self.repo, 'config', 'user.name', 'Verify Regression Test')
        _git(self.repo, 'config', 'user.email', 'verify@example.test')

        (self.repo / 'src').mkdir()
        (self.repo / 'src' / '__init__.py').write_text('', encoding='utf-8')
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a - b\n', encoding='utf-8'
        )
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n',
            encoding='utf-8',
        )
        (self.repo / 'tests' / 'test_obsolete.py').write_text(
            'import unittest\n\n\n'
            'class ObsoleteTests(unittest.TestCase):\n'
            '    def test_truth(self):\n'
            '        self.assertTrue(True)\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'baseline')

        self.tmpdir = self.root / 'tmpdir'
        self.tmpdir.mkdir()
        self.facts_dir = self.root / 'facts-cache'
        self.env = os.environ.copy()
        self.env['AGENTS_METRICS'] = 'off'
        self.env['AGENTS_REPO_FACTS_DIR'] = str(self.facts_dir)
        self.env['TMPDIR'] = str(self.tmpdir)

    def _run_cli(self, *args, env_overrides=None):
        merged = dict(self.env)
        if env_overrides:
            merged.update(env_overrides)
        proc = subprocess.run(
            [sys.executable, str(VERIFY_SCRIPT), '--repo', str(self.repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=merged,
            timeout=60,
        )
        payload = json.loads(proc.stdout) if proc.stdout.strip() else None
        return proc.returncode, payload, proc.stderr

    def _assert_no_leftover_worktrees(self):
        self.assertEqual(_worktree_paths(self.repo), [self.repo])
        leftovers = list(self.tmpdir.glob('code-flow-verify-reg-*'))
        self.assertEqual(leftovers, [])

    def test_real_regression_fix_passes_and_materializes_only_test_files(self):
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n\n'
            '    def test_positive(self):\n'
            '        self.assertEqual(add(2, 3), 5)\n',
            encoding='utf-8',
        )
        (self.repo / 'tests' / 'test_regression_new.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class RegressionTests(unittest.TestCase):\n'
            '    def test_add_negative(self):\n'
            '        self.assertEqual(add(5, -2), 3)\n',
            encoding='utf-8',
        )
        (self.repo / 'tests' / 'test_obsolete.py').unlink()

        code, payload, stderr = self._run_cli()

        self.assertEqual(code, 0, (payload, stderr))
        self.assertEqual(payload['status'], 'verified')
        self.assertEqual(payload['prod_paths'], ['src/calc.py'])
        self.assertEqual(
            payload['test_paths'],
            [
                'tests/test_calc.py',
                'tests/test_obsolete.py',
                'tests/test_regression_new.py',
            ],
        )
        self.assertTrue(any(c['exit_status'] != 0 for c in payload['checks']))
        self._assert_no_leftover_worktrees()

    def test_decorative_passing_test_is_rejected_and_worktree_removed(self):
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n\n'
            '    def test_decorative(self):\n'
            '        self.assertEqual(1 + 1, 2)\n',
            encoding='utf-8',
        )

        code, payload, stderr = self._run_cli()

        self.assertEqual(code, 1, (payload, stderr))
        self.assertEqual(payload['status'], 'decorative_tests')
        self.assertTrue(payload['checks'])
        self.assertTrue(all(c['exit_status'] == 0 for c in payload['checks']))
        self._assert_no_leftover_worktrees()

    def test_missing_production_or_test_scope_skips_cleanly(self):
        scope_file = self.root / 'empty-scope.json'
        scope_file.write_text('[]\n', encoding='utf-8')
        cases = (
            (
                'no-changes',
                (),
                (),
                'no_changes',
            ),
            (
                'empty-scope-file',
                (),
                ('--scope-from', f'@{scope_file}'),
                'no_changes',
            ),
            (
                'prod-only',
                ('src/calc.py',),
                (),
                'no_test_changes',
            ),
            (
                'tests-only',
                ('tests/test_calc.py',),
                (),
                'no_production_changes',
            ),
        )
        for name, scope_items, extra_args, expected_reason in cases:
            with self.subTest(case=name):
                args = []
                for item in scope_items:
                    args.extend(['--scope', item])
                args.extend(extra_args)

                code, payload, stderr = self._run_cli(*args)

                self.assertEqual(code, 0, (payload, stderr))
                self.assertEqual(payload['status'], 'skipped')
                self.assertEqual(payload['reason'], expected_reason)
                self._assert_no_leftover_worktrees()

    def test_baseline_flag_and_explicit_test_cmd_with_scope_from(self):
        baseline_sha = _git(self.repo, 'rev-parse', 'HEAD').strip()
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_add(self):\n'
            '        self.assertEqual(add(2, 3), 5)\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'fix add')

        scope_file = self.root / 'scope.json'
        scope_file.write_text(
            json.dumps(['src/calc.py', 'tests/test_calc.py']), encoding='utf-8'
        )

        code, payload, stderr = self._run_cli(
            '--baseline',
            baseline_sha,
            '--scope-from',
            f'@{scope_file}',
            '--test-cmd',
            f'{sys.executable} -m unittest tests/test_calc.py -v',
        )

        self.assertEqual(code, 0, (payload, stderr))
        self.assertEqual(payload['status'], 'verified')
        self.assertEqual(payload['baseline_commit'], baseline_sha)
        self._assert_no_leftover_worktrees()

    def test_deleted_test_file_absent_in_worktree_and_removed_on_runner_error(self):
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_obsolete.py').unlink()

        code, payload, stderr = self._run_cli(
            '--scope',
            'src/calc.py',
            '--scope',
            'tests/test_obsolete.py',
            '--test-cmd',
            'nonexistent-test-binary-xyz',
            '--timeout',
            '10',
        )

        self.assertEqual(code, 2, (payload, stderr))
        self.assertEqual(payload['status'], 'error')
        self._assert_no_leftover_worktrees()

    def test_worktree_removed_when_check_execution_raises(self):
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n\nclass T(unittest.TestCase):\n    pass\n',
            encoding='utf-8',
        )
        module = load_script_module(VERIFY_SCRIPT, 'verify_regression_mod')
        real_run = subprocess.run
        seen_cmds = []

        def fail_on_run_check(cmd, *args, **kwargs):
            seen_cmds.append(list(cmd))
            if any('run-check.py' in str(part) for part in cmd):
                raise RuntimeError('injected failure')
            return real_run(cmd, *args, **kwargs)

        with mock.patch.dict(
            os.environ,
            {'TMPDIR': str(self.tmpdir), 'AGENTS_REPO_FACTS_DIR': str(self.facts_dir)},
        ):
            with mock.patch.object(module.tempfile, 'tempdir', str(self.tmpdir)):
                with mock.patch.object(
                    module.subprocess,
                    'run',
                    side_effect=fail_on_run_check,
                ):
                    with self.assertRaisesRegex(RuntimeError, 'injected failure'):
                        module.verify_regression(repo=str(self.repo))

        self.assertTrue(
            any('run-check.py' in str(part) for cmd in seen_cmds for part in cmd)
        )
        worktree_dirs = [
            Path(cmd[cmd.index('add') + 2]).resolve()
            for cmd in seen_cmds
            if 'worktree' in cmd and 'add' in cmd
        ]
        self.assertEqual(len(worktree_dirs), 1, seen_cmds)
        self.assertEqual(worktree_dirs[0].parent.parent, self.tmpdir.resolve())
        self._assert_no_leftover_worktrees()

    def test_directory_replaced_by_file_and_symlink_to_dir_materialize_cleanly(self):
        (self.repo / 'tests' / 'dir_to_file').mkdir()
        (self.repo / 'tests' / 'dir_to_file' / 'old.py').write_text(
            'OLD = 1\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'dir_to_link').mkdir()
        (self.repo / 'tests' / 'dir_to_link' / 'old.py').write_text(
            'OLD = 2\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'target_dir').mkdir()
        (self.repo / 'tests' / 'target_dir' / 'marker.py').write_text(
            'MARKER = "ok"\n', encoding='utf-8'
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'add dir fixtures')

        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        shutil.rmtree(self.repo / 'tests' / 'dir_to_file')
        (self.repo / 'tests' / 'dir_to_file').write_text('replaced\n', encoding='utf-8')
        shutil.rmtree(self.repo / 'tests' / 'dir_to_link')
        os.symlink('target_dir', self.repo / 'tests' / 'dir_to_link')

        # Exit 1: the test path did not materialize; exit 3: it materialized on
        # the baseline tree; exit 0: it materialized next to the fixed source.
        outcome = (
            'fixed = "a + b" in Path("src/calc.py").read_text(); '
            'sys.exit(1 if not ok else 0 if fixed else 3)'
        )
        cases = (
            (
                'dir-to-file',
                'tests/dir_to_file',
                'from pathlib import Path; import sys; '
                'ok = Path("tests/dir_to_file").is_file(); ' + outcome,
            ),
            (
                'symlink-to-dir',
                'tests/dir_to_link',
                'from pathlib import Path; import sys; '
                'ok = Path("tests/dir_to_link").is_symlink() '
                'and (Path("tests/dir_to_link") / "marker.py").is_file(); ' + outcome,
            ),
        )
        for name, test_scope, check_script in cases:
            with self.subTest(case=name):
                code, payload, stderr = self._run_cli(
                    '--scope',
                    'src/calc.py',
                    '--scope',
                    test_scope,
                    '--test-cmd',
                    json.dumps([sys.executable, '-c', check_script]),
                )

                self.assertEqual(code, 0, (payload, stderr))
                self.assertEqual(payload['status'], 'verified')
                self.assertEqual(payload['checks'][0]['exit_status'], 3)
                self.assertEqual(payload['fixed_checks'][0]['exit_status'], 0)
                self._assert_no_leftover_worktrees()

    def test_failure_on_both_baseline_and_fixed_tree_is_inconclusive(self):
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_wrong_expectation(self):\n'
            '        self.assertEqual(add(2, 3), 6)\n',
            encoding='utf-8',
        )

        code, payload, stderr = self._run_cli(
            '--scope',
            'src/calc.py',
            '--scope',
            'tests/test_calc.py',
            '--test-cmd',
            f'{sys.executable} -m unittest tests/test_calc.py',
        )

        self.assertEqual(code, 0, (payload, stderr))
        self.assertEqual(payload['status'], 'inconclusive')
        self.assertNotEqual(payload['checks'][0]['exit_status'], 0)
        self.assertNotEqual(payload['fixed_checks'][0]['exit_status'], 0)
        self._assert_no_leftover_worktrees()

    def test_records_one_metrics_event_via_metrics_module(self):
        metrics_dir = self.root / 'metrics'
        (self.repo / 'src' / 'calc.py').write_text(
            'def add(a, b):\n    return a + b\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_calc.py').write_text(
            'import unittest\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_positive(self):\n'
            '        self.assertEqual(add(2, 3), 5)\n',
            encoding='utf-8',
        )
        env = {
            'AGENTS_METRICS': '',
            'AGENTS_METRICS_DIR': str(metrics_dir),
            'AGENTS_RUN_ID': 'run-verify-reg-1',
        }

        code, payload, stderr = self._run_cli(env_overrides=env)

        self.assertEqual(code, 0, (payload, stderr))
        events = [
            json.loads(line)
            for path in sorted(metrics_dir.glob('usage-*.jsonl'))
            for line in path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
        verify_events = [e for e in events if e.get('event') == 'verify-regression']
        self.assertEqual(len(verify_events), 1, events)
        self.assertEqual(verify_events[0]['status'], 'ok')
        self.assertEqual(verify_events[0]['outcome'], 'verified')
        self.assertEqual(verify_events[0]['run'], 'run-verify-reg-1')


if __name__ == '__main__':
    unittest.main()
