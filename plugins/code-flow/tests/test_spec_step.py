import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT

SPEC_STEP_SCRIPT = ROOT / 'skills' / 'spec-flow' / 'scripts' / 'spec-step.py'


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _run_spec_step(args, env=None):
    merged = os.environ.copy()
    merged['AGENTS_METRICS'] = 'off'
    if env:
        merged.update(env)
    proc = subprocess.run(
        [sys.executable, str(SPEC_STEP_SCRIPT), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged,
        timeout=30,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, payload, proc.stderr


class SpecStepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.name', 'Spec Step Test')
        _git(self.repo, 'config', 'user.email', 'specstep@example.test')

        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'a.py').write_text(
            'def a():\n    return 1\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'b.py').write_text(
            'def b():\n    return 2\n', encoding='utf-8'
        )

        change_dir = self.repo / 'openspec' / 'changes' / 'demo-change'
        (change_dir / 'specs' / 'core').mkdir(parents=True)
        (change_dir / 'specs' / 'core' / 'spec.md').write_text(
            '# Core\n\n#### Scenario: Returns updated values\n- **WHEN** called\n- **THEN** returns 10 and 20\n',
            encoding='utf-8',
        )
        (change_dir / 'tasks.md').write_text(
            '# Tasks\n\n- [ ] 1.1 Update `src/a.py`.\n- [ ] 1.2 Update `src/b.py`.\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'init')
        self.run_dir = self.root / 'run'
        self.env = {
            'AGENTS_REPO_FACTS_DIR': str(self.root / 'facts-cache'),
            'AGENTS_PRIOR_VERDICTS_DIR': str(self.root / 'verdicts-cache'),
        }

    def test_start_finish_and_wrapup_prep_lifecycle(self):
        code, start_out, stderr = _run_spec_step(
            [
                'start',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--repo',
                str(self.repo),
                '--skip-preflight',
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (start_out, stderr))
        self.assertEqual(start_out['status'], 'dispatch')
        self.assertEqual(start_out['pending_tasks'], ['1.1', '1.2'])
        prompt_path = Path(start_out['prompt_path'])
        self.assertEqual(
            hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
            start_out['prompt_sha256'],
        )
        self.assertIn(
            'pre_verified_by_engine: true', prompt_path.read_text(encoding='utf-8')
        )

        (self.repo / 'src' / 'a.py').write_text(
            'def a():\n    return 10\n', encoding='utf-8'
        )
        log_path = self.run_dir / 'check.log'
        log_path.write_text('ok\n', encoding='utf-8')
        code, fin1, stderr = _run_spec_step(
            [
                'finish',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--repo',
                str(self.repo),
                '--task',
                '1.1',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Completed 1.1',
                        'changed_files': ['src/a.py'],
                        'checks': [
                            {
                                'argv': ['python3', '-m', 'unittest'],
                                'exit_status': 0,
                                'log_path': str(log_path),
                            }
                        ],
                    }
                ),
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (fin1, stderr))
        self.assertTrue(fin1['ticked'])
        self.assertFalse(fin1['all_done'])
        self.assertEqual(fin1['streaming_review_ready'], ['src/a.py'])
        self.assertTrue(any('flow.py' in arg for arg in fin1['streaming_review_argv']))
        self.assertIn('--isolated-worktree', fin1['streaming_review_argv'])

        (self.repo / 'src' / 'b.py').write_text(
            'def b():\n    return 20\n', encoding='utf-8'
        )
        code, fin2, stderr = _run_spec_step(
            [
                'finish',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--repo',
                str(self.repo),
                '--task',
                '1.2',
                '--handback',
                json.dumps(
                    {'handback': 'Completed 1.2', 'changed_files': ['src/b.py']}
                ),
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (fin2, stderr))
        self.assertTrue(fin2['all_done'])
        tasks_text = (
            self.repo / 'openspec' / 'changes' / 'demo-change' / 'tasks.md'
        ).read_text(encoding='utf-8')
        self.assertIn('- [x] 1.1', tasks_text)
        self.assertIn('- [x] 1.2', tasks_text)

        code, prep_out, stderr = _run_spec_step(
            [
                'wrapup-prep',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--repo',
                str(self.repo),
                '--run-start',
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (prep_out, stderr))
        self.assertEqual(prep_out['status'], 'started')
        self.assertIn('--no-commit', prep_out['flow_start_argv'])
        scope = json.loads(Path(prep_out['scope_path']).read_text(encoding='utf-8'))
        self.assertIn('openspec/changes/demo-change/tasks.md', scope)
        self.assertIn('src/a.py', scope)
        self.assertEqual(prep_out['flow_start']['action'], 'dispatch')
        acceptance = json.loads(
            Path(prep_out['acceptance_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(acceptance[0]['text'], 'Returns updated values')

    def test_wrapup_prep_forwards_verify_regression_to_flow_start(self):
        code, _, stderr = self._start()
        self.assertEqual(code, 0, stderr)
        for extra, expected in (([], False), (['--verify-regression'], True)):
            with self.subTest(extra=extra):
                code, prep_out, stderr = _run_spec_step(
                    [
                        'wrapup-prep',
                        '--change',
                        'demo-change',
                        '--run-dir',
                        str(self.run_dir),
                        '--harness',
                        'claude',
                        '--repo',
                        str(self.repo),
                        *extra,
                    ],
                    env=self.env,
                )
                self.assertEqual(code, 0, (prep_out, stderr))
                self.assertEqual(
                    '--verify-regression' in prep_out['flow_start_argv'], expected
                )

    def _start(self):
        return _run_spec_step(
            [
                'start',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--repo',
                str(self.repo),
                '--skip-preflight',
            ],
            env=self.env,
        )

    def _finish(self, task_id, handback):
        return _run_spec_step(
            [
                'finish',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--repo',
                str(self.repo),
                '--task',
                task_id,
                '--handback',
                json.dumps(handback),
            ],
            env=self.env,
        )

    def _tasks_text(self):
        return (
            self.repo / 'openspec' / 'changes' / 'demo-change' / 'tasks.md'
        ).read_text(encoding='utf-8')

    def _state(self):
        return json.loads(
            (self.run_dir / 'spec-state.json').read_text(encoding='utf-8')
        )

    def test_finish_ticks_synthetic_ids_and_exact_ids_only(self):
        (self.repo / 'openspec' / 'changes' / 'demo-change' / 'tasks.md').write_text(
            '# Tasks\n\n- [ ] 1.1.2 Child task.\n- [ ] 1.1 Parent task.\n- [ ] Write docs.\n',
            encoding='utf-8',
        )
        code, start_out, stderr = self._start()
        self.assertEqual(code, 0, (start_out, stderr))
        self.assertEqual(start_out['pending_tasks'], ['1.1.2', '1.1', 't3'])

        code, fin, stderr = self._finish(
            '1.1', {'handback': 'parent', 'changed_files': []}
        )
        self.assertEqual(code, 0, (fin, stderr))
        self.assertIn('- [ ] 1.1.2 Child task.', self._tasks_text())
        self.assertIn('- [x] 1.1 Parent task.', self._tasks_text())

        code, fin, stderr = self._finish(
            't3', {'handback': 'docs', 'changed_files': []}
        )
        self.assertEqual(code, 0, (fin, stderr))
        self.assertIn('- [x] Write docs.', self._tasks_text())
        self.assertEqual(self._state()['tasks']['t3']['status'], 'done')

    def test_finish_rejects_check_without_integer_exit_status(self):
        code, start_out, stderr = self._start()
        self.assertEqual(code, 0, (start_out, stderr))
        log_path = self.run_dir / 'check.log'
        log_path.write_text('ok\n', encoding='utf-8')
        code, fin, stderr = self._finish(
            '1.1',
            {
                'handback': 'no status',
                'changed_files': [],
                'checks': [
                    {'argv': ['python3', '-m', 'unittest'], 'log_path': str(log_path)}
                ],
            },
        )
        self.assertEqual(code, 2, (fin, stderr))
        self.assertIn('exit_status', json.loads(stderr)['error']['message'])
        self.assertIn('- [ ] 1.1', self._tasks_text())
        self.assertEqual(self._state()['checks'], [])

    def test_start_rerun_keeps_recorded_tasks_and_checks(self):
        code, start_out, stderr = self._start()
        self.assertEqual(code, 0, (start_out, stderr))
        self.assertFalse(start_out['resumed'])
        log_path = self.run_dir / 'check.log'
        log_path.write_text('ok\n', encoding='utf-8')
        code, fin, stderr = self._finish(
            '1.1',
            {
                'handback': 'done',
                'changed_files': [],
                'checks': [
                    {
                        'argv': ['python3', '-m', 'unittest'],
                        'exit_status': 0,
                        'log_path': str(log_path),
                    }
                ],
            },
        )
        self.assertEqual(code, 0, (fin, stderr))

        code, again, stderr = self._start()
        self.assertEqual(code, 0, (again, stderr))
        self.assertTrue(again['resumed'])
        self.assertEqual(again['pending_tasks'], ['1.2'])
        state = self._state()
        self.assertEqual(state['tasks']['1.1']['status'], 'done')
        self.assertEqual(len(state['checks']), 1)

    def test_finish_verify_regression_blocks_decorative_and_passes_real_fix(self):
        (self.repo / 'src' / '__init__.py').write_text('', encoding='utf-8')
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests' / 'test_a.py').write_text(
            'import unittest\n'
            'from src.a import a\n\n\n'
            'class ATests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(a(), 1)\n',
            encoding='utf-8',
        )
        (self.repo / 'tests' / 'test_b.py').write_text(
            'import unittest\n'
            'from src.b import b\n\n\n'
            'class BTests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(b(), 2)\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'add baseline tests')

        code, start_out, stderr = self._start()
        self.assertEqual(code, 0, (start_out, stderr))

        (self.repo / 'src' / 'a.py').write_text(
            'def a():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_a.py').write_text(
            'import unittest\n'
            'from src.a import a\n\n\n'
            'class ATests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(a(), 1)\n\n'
            '    def test_decorative(self):\n'
            '        self.assertEqual(1 + 1, 2)\n',
            encoding='utf-8',
        )
        handback_a = {
            'handback': 'Task 1.1 decorative test.',
            'changed_files': ['src/a.py', 'tests/test_a.py'],
        }

        # --verify-regression blocks decorative tests before recording or ticking [x]
        code, fin_blocked, stderr = _run_spec_step(
            [
                'finish',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--repo',
                str(self.repo),
                '--task',
                '1.1',
                '--handback',
                json.dumps(handback_a),
                '--verify-regression',
            ],
            env=self.env,
        )
        self.assertEqual(code, 1, (fin_blocked, stderr))
        err_payload = json.loads(stderr)
        self.assertEqual(err_payload['status'], 'decorative_tests')
        self.assertEqual(err_payload['blocker']['code'], 'decorative_tests')
        self.assertIn('- [ ] 1.1', self._tasks_text())
        self.assertEqual(self._state()['tasks']['1.1']['status'], 'pending')

        # Default omission preserves prior behavior
        code, fin_default, stderr = self._finish('1.1', handback_a)
        self.assertEqual(code, 0, (fin_default, stderr))
        self.assertTrue(fin_default['ticked'])
        self.assertIn('- [x] 1.1', self._tasks_text())
        self.assertEqual(self._state()['tasks']['1.1']['status'], 'done')

        # Real regression fix passes --verify-regression
        (self.repo / 'src' / 'b.py').write_text(
            'def b():\n    return 20\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_b.py').write_text(
            'import unittest\n'
            'from src.b import b\n\n\n'
            'class BTests(unittest.TestCase):\n'
            '    def test_updated(self):\n'
            '        self.assertEqual(b(), 20)\n',
            encoding='utf-8',
        )
        handback_b = {
            'handback': 'Task 1.2 real regression test.',
            'changed_files': ['src/b.py', 'tests/test_b.py'],
        }
        code, fin_verified, stderr = _run_spec_step(
            [
                'finish',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--repo',
                str(self.repo),
                '--task',
                '1.2',
                '--handback',
                json.dumps(handback_b),
                '--verify-regression',
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (fin_verified, stderr))
        self.assertEqual(fin_verified['status'], 'recorded')
        self.assertTrue(fin_verified['ticked'])
        self.assertIn('- [x] 1.2', self._tasks_text())
        self.assertEqual(self._state()['tasks']['1.2']['status'], 'done')

    def test_streaming_review_argv_isolated_worktree_prevents_mutation_and_reuses_verdicts(
        self,
    ):
        (self.repo / 'src' / 'keep.py').write_text(
            'def keep():\n    return 1\n', encoding='utf-8'
        )
        tasks_path = self.repo / 'openspec' / 'changes' / 'demo-change' / 'tasks.md'
        tasks_path.write_text(
            '# Tasks\n\n'
            '- [ ] 1.1 Update `src/a.py` and `src/keep.py`.\n'
            '- [ ] 1.2 Update `src/b.py`.\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'add keep file')

        code, start_out, stderr = self._start()
        self.assertEqual(code, 0, (start_out, stderr))

        (self.repo / 'src' / 'a.py').write_text(
            'def a():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'keep.py').write_text(
            'def keep():\n    return 10\n', encoding='utf-8'
        )
        log_path = self.run_dir / 'task1.log'
        log_path.write_text('ok\n', encoding='utf-8')
        code, fin1, stderr = self._finish(
            '1.1',
            {
                'handback': 'Completed 1.1',
                'changed_files': ['src/a.py', 'src/keep.py'],
                'checks': [
                    {
                        'argv': [sys.executable, '-m', 'unittest'],
                        'exit_status': 0,
                        'log_path': str(log_path),
                    }
                ],
            },
        )
        self.assertEqual(code, 0, (fin1, stderr))
        stream_argv = fin1['streaming_review_argv']
        self.assertIn('--isolated-worktree', stream_argv)

        merged_env = dict(os.environ, AGENTS_METRICS='off', **self.env)
        stream_proc = subprocess.run(
            stream_argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=merged_env,
            timeout=30,
        )
        self.assertEqual(
            stream_proc.returncode, 0, (stream_proc.stdout, stream_proc.stderr)
        )
        stream_started = json.loads(stream_proc.stdout)
        self.assertEqual(stream_started['action'], 'dispatch')
        wt_path = Path(stream_started['review_worktree']['path'])
        self.assertTrue(wt_path.is_dir())

        # Concurrent task 1.2 edits in main repo (including mutating src/a.py)
        (self.repo / 'src' / 'a.py').write_text(
            'def a():\n    return 99\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'b.py').write_text(
            'def b():\n    return 20\n', encoding='utf-8'
        )

        flow_script = ROOT / 'scripts' / 'flow.py'
        stream_run_dir = self.run_dir / 'stream-review-task-1.1'
        ingest_proc = subprocess.run(
            [
                sys.executable,
                str(flow_script),
                'ingest-round',
                '--run-dir',
                str(stream_run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/a.py', 'src/keep.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=merged_env,
            timeout=30,
        )
        self.assertEqual(
            ingest_proc.returncode, 0, (ingest_proc.stdout, ingest_proc.stderr)
        )
        ingested = json.loads(ingest_proc.stdout)
        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertFalse(wt_path.exists())
        self.assertNotIn(
            str(wt_path), _git(self.repo, 'worktree', 'list', '--porcelain')
        )

        code, fin2, stderr = self._finish(
            '1.2',
            {'handback': 'Completed 1.2', 'changed_files': ['src/b.py']},
        )
        self.assertEqual(code, 0, (fin2, stderr))

        code, prep_out, stderr = _run_spec_step(
            [
                'wrapup-prep',
                '--change',
                'demo-change',
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--repo',
                str(self.repo),
                '--run-start',
            ],
            env=self.env,
        )
        self.assertEqual(code, 0, (prep_out, stderr))
        self.assertEqual(prep_out['status'], 'started')
        self.assertIn(
            'src/keep.py', prep_out['flow_start']['init']['prior_verified_paths']
        )
        self.assertNotIn(
            'src/a.py', prep_out['flow_start']['init']['prior_verified_paths']
        )


if __name__ == '__main__':
    unittest.main()
