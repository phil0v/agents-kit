import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, RUN_STATE_SCRIPT, load_plan_module, load_script_module


PLAN_STEP_SCRIPT = ROOT / 'skills' / 'plan-new' / 'scripts' / 'plan-step.py'
plan_module = load_plan_module()
run_state_module = load_script_module(RUN_STATE_SCRIPT, 'plan_step_test_run_state')


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _run_plan_step(args, env=None):
    merged = os.environ.copy()
    merged['AGENTS_METRICS'] = 'off'
    if env:
        merged.update(env)
    proc = subprocess.run(
        [sys.executable, str(PLAN_STEP_SCRIPT), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged,
        timeout=30,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, payload, proc.stderr


class PlanStepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.name', 'Plan Step Test')
        _git(self.repo, 'config', 'user.email', 'planstep@example.test')

        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 1\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'b.py').write_text(
            'def beta():\n    return 2\n', encoding='utf-8'
        )
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests' / 'test_ab.py').write_text(
            'import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n',
            encoding='utf-8',
        )

        self.plan = self.repo / 'plans' / 'demo.md'
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text(
            '# Demo Plan\n\n'
            '## Context\n\n'
            'Demo repository.\n\n'
            '## Summary\n\n'
            '| File | Change |\n'
            '| --- | --- |\n'
            '| `src/a.py` | update alpha |\n'
            '| `src/b.py` | update beta |\n\n'
            '## Steps\n\n'
            '1. [ ] Update alpha\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: alpha updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/a.py`.\n\n'
            '2. [ ] Update beta\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: beta updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/b.py`.\n\n'
            '3. [ ] Integrate alpha and beta\n'
            '   - depends on: 1, 2\n'
            '   - acceptance: A1\n'
            '   - done when: integration done\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Verify `src/a.py` and `src/b.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. Alpha and beta return updated values.\n\n'
            '## Verification\n\n'
            '- `python3 -m unittest discover -s tests -v`\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'init')

        self.state_root = self.root / 'state'
        self.run_dir = self.root / 'run'
        self.head = _git(self.repo, 'rev-parse', 'HEAD')
        self.branch = _git(self.repo, 'symbolic-ref', '--short', '-q', 'HEAD')
        self.identity = {
            'worktree_root': str(self.repo),
            'git_dir': str((self.repo / '.git').resolve()),
            'branch': self.branch,
            'head': self.head,
            'plan_realpath': str(self.plan.resolve()),
        }
        parsed = plan_module.parse_plan(str(self.plan))
        digest = plan_module.plan_digest(parsed)
        _, init_res = run_state_module.run(
            'init',
            {
                'identity': self.identity,
                'step_ids': [1, 2, 3],
                'step_dependencies': {'1': [], '2': [], '3': ['1', '2']},
            },
            str(self.state_root),
        )
        rev = init_res['revision']
        _, rev_res = run_state_module.run(
            'review',
            {
                'identity': self.identity,
                'expected_revision': rev,
                'digest': digest,
                'result': 'clean',
            },
            str(self.state_root),
        )
        rev = rev_res['revision']
        _, acc_res = run_state_module.run(
            'accept',
            {
                'identity': self.identity,
                'expected_revision': rev,
                'digest': digest,
                'criteria': ['A1'],
                'criterion_text': {'A1': 'Alpha and beta return updated values.'},
            },
            str(self.state_root),
        )
        rev = acc_res['revision']
        _, claim_res = run_state_module.run(
            'claim',
            {'identity': self.identity, 'expected_revision': rev},
            str(self.state_root),
        )
        self.owner = claim_res['owner']

    def test_next_finish_and_wrapup_prep_lifecycle(self):
        code, next_out, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(self.state_root),
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--max-parallel',
                '1',
            ]
        )
        self.assertEqual(code, 0, (next_out, stderr))
        self.assertEqual(next_out['status'], 'dispatch')
        self.assertEqual([s['step_id'] for s in next_out['started']], [1])
        prompt_path = Path(next_out['started'][0]['prompt_path'])
        self.assertTrue(prompt_path.is_file())
        self.assertEqual(
            hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
            next_out['started'][0]['prompt_sha256'],
        )
        prompt_text = prompt_path.read_text(encoding='utf-8')
        self.assertIn('pre_verified_by_engine: true', prompt_text)
        self.assertIn('Alpha and beta return updated values.', prompt_text)

        # Second next with max-parallel=2 starts step 2 without touching step 3
        code, next2, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(self.state_root),
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--max-parallel',
                '2',
            ]
        )
        self.assertEqual(code, 0, (next2, stderr))
        self.assertEqual([s['step_id'] for s in next2['started']], [2])
        self.assertEqual(next2['running'], [1, 2])

        # Edit files for step 1 and 2, run check log, finish step 1 & 2
        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'b.py').write_text(
            'def beta():\n    return 20\n', encoding='utf-8'
        )
        log_path = self.run_dir / 'step-check.log'
        log_path.write_text('OK\n', encoding='utf-8')

        for sid, rel_path in ((1, 'src/a.py'), (2, 'src/b.py')):
            file_sha = hashlib.sha256((self.repo / rel_path).read_bytes()).hexdigest()
            handback = {
                'handback': f'Step {sid} completed cleanly.',
                'changed_files': [rel_path],
                'checks': [
                    {
                        'command': 'python3 -m unittest tests.test_ab -v',
                        'argv': ['python3', '-m', 'unittest', 'tests.test_ab', '-v'],
                        'cwd': str(self.repo),
                        'exit_status': 0,
                        'log_path': str(log_path),
                        'input_hashes': {rel_path: file_sha},
                        'kind': 'auto',
                    }
                ],
            }
            code, fin, stderr = _run_plan_step(
                [
                    'finish',
                    '--plan',
                    str(self.plan),
                    '--state-root',
                    str(self.state_root),
                    '--run-dir',
                    str(self.run_dir),
                    '--step',
                    str(sid),
                    '--handback',
                    json.dumps(handback),
                ]
            )
            self.assertEqual(code, 0, (fin, stderr))
            self.assertEqual(fin['status'], 'recorded')
            self.assertTrue(fin['ticked'])

        self.assertEqual(fin['next_ready'], [3])
        _, shown = run_state_module.run(
            'show', {'identity': self.identity}, str(self.state_root)
        )
        gate_checks = [
            chk
            for ev in shown['steps']['1']['evidence']
            for chk in ev.get('checks') or []
            if chk.get('command') == 'style-gate'
        ]
        self.assertEqual(len(gate_checks), 1, gate_checks)
        gate_argv = gate_checks[0]['argv']
        self.assertIn('--autofix', gate_argv)
        files_from = Path(gate_argv[gate_argv.index('--files-from') + 1])
        self.assertEqual(
            json.loads(files_from.read_text(encoding='utf-8')), ['src/a.py']
        )
        re_parsed = plan_module.parse_plan(str(self.plan))
        self.assertTrue(re_parsed['steps'][0]['done'])
        self.assertTrue(re_parsed['steps'][1]['done'])
        self.assertFalse(re_parsed['steps'][2]['done'])

        # Start and finish step 3
        code, next3, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(self.state_root),
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
            ]
        )
        self.assertEqual(code, 0, (next3, stderr))
        self.assertEqual([s['step_id'] for s in next3['started']], [3])

        a_sha = hashlib.sha256((self.repo / 'src' / 'a.py').read_bytes()).hexdigest()
        b_sha = hashlib.sha256((self.repo / 'src' / 'b.py').read_bytes()).hexdigest()
        code, fin3, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(self.state_root),
                '--run-dir',
                str(self.run_dir),
                '--step',
                '3',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Step 3 verified integration.',
                        'changed_files': ['src/a.py', 'src/b.py'],
                        'checks': [
                            {
                                'command': 'python3 -m unittest tests.test_ab -v',
                                'argv': [
                                    'python3',
                                    '-m',
                                    'unittest',
                                    'tests.test_ab',
                                    '-v',
                                ],
                                'cwd': str(self.repo),
                                'exit_status': 0,
                                'log_path': str(log_path),
                                'input_hashes': {'src/a.py': a_sha, 'src/b.py': b_sha},
                                'kind': 'auto',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (fin3, stderr))
        self.assertTrue(fin3['all_done'])

        # Run wrapup-prep --run-start
        verdicts_dir = self.root / 'prior-verdicts'
        code, prep, stderr = _run_plan_step(
            [
                'wrapup-prep',
                '--plan',
                str(self.plan),
                '--state-root',
                str(self.state_root),
                '--run-dir',
                str(self.run_dir),
                '--harness',
                'claude',
                '--no-commit',
                '--run-start',
            ],
            env={'AGENTS_PRIOR_VERDICTS_DIR': str(verdicts_dir)},
        )
        self.assertEqual(code, 0, (prep, stderr))
        self.assertEqual(prep['status'], 'started')
        self.assertEqual(prep['flow_start']['action'], 'dispatch')
        self.assertEqual(
            json.loads(Path(prep['scope_path']).read_text(encoding='utf-8')),
            ['src/a.py', 'src/b.py'],
        )
        self.assertTrue(Path(prep['style_gate_report']).is_file())

    def test_warm_worker_resume_and_streaming_review(self):
        # Step 1 edits src/a.py, which steps 2 and 3 never touch (streaming review).
        # Step 2 depends on 1 in the same src/ area (warm resume).
        self.plan.write_text(
            '# Demo Plan\n\n'
            '## Context\n\nDemo repository.\n\n'
            '## Summary\n\n'
            '| File | Change |\n'
            '| --- | --- |\n'
            '| `src/a.py` | step 1 |\n'
            '| `src/b.py` | step 2 and 3 |\n\n'
            '## Steps\n\n'
            '1. [ ] Step one\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: a updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/a.py`.\n\n'
            '2. [ ] Step two\n'
            '   - depends on: 1\n'
            '   - acceptance: A1\n'
            '   - done when: b part 1\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/b.py`.\n\n'
            '3. [ ] Step three\n'
            '   - depends on: 2\n'
            '   - acceptance: A1\n'
            '   - done when: b part 2\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Finish `src/b.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. Works.\n\n'
            '## Verification\n\n'
            '- `python3 -m unittest discover -s tests -v`\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'update plan')
        self.head = _git(self.repo, 'rev-parse', 'HEAD')
        self.identity['head'] = self.head
        state_root2 = self.root / 'state2'
        run_dir2 = self.root / 'run2'
        parsed = plan_module.parse_plan(str(self.plan))
        digest = plan_module.plan_digest(parsed)
        _, i2 = run_state_module.run(
            'init',
            {
                'identity': self.identity,
                'step_ids': [1, 2, 3],
                'step_dependencies': {'1': [], '2': ['1'], '3': ['2']},
            },
            str(state_root2),
        )
        _, r2 = run_state_module.run(
            'review',
            {
                'identity': self.identity,
                'expected_revision': i2['revision'],
                'digest': digest,
                'result': 'clean',
            },
            str(state_root2),
        )
        _, a2 = run_state_module.run(
            'accept',
            {
                'identity': self.identity,
                'expected_revision': r2['revision'],
                'digest': digest,
                'criteria': ['A1'],
                'criterion_text': {'A1': 'Works.'},
            },
            str(state_root2),
        )
        run_state_module.run(
            'claim',
            {'identity': self.identity, 'expected_revision': a2['revision']},
            str(state_root2),
        )

        c1, n1, e1 = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root2),
                '--run-dir',
                str(run_dir2),
                '--harness',
                'claude',
            ]
        )
        self.assertEqual(c1, 0, (n1, e1))
        self.assertEqual(n1['started'][0]['dispatch_mode'], 'fresh')

        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 99\n', encoding='utf-8'
        )
        log_path = run_dir2 / 'check.log'
        log_path.write_text('OK\n', encoding='utf-8')
        a_sha = hashlib.sha256((self.repo / 'src' / 'a.py').read_bytes()).hexdigest()
        c2, f1, e2 = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root2),
                '--run-dir',
                str(run_dir2),
                '--step',
                '1',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Step 1 done',
                        'agent_id': 'worker-sess-1',
                        'changed_files': ['src/a.py'],
                        'checks': [
                            {
                                'command': 'python3 -m unittest tests.test_ab -v',
                                'argv': [
                                    'python3',
                                    '-m',
                                    'unittest',
                                    'tests.test_ab',
                                    '-v',
                                ],
                                'cwd': str(self.repo),
                                'exit_status': 0,
                                'log_path': str(log_path),
                                'input_hashes': {'src/a.py': a_sha},
                                'kind': 'auto',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(c2, 0, (f1, e2))
        self.assertEqual(f1['streaming_review_ready'], ['src/a.py'])
        self.assertTrue(any('flow.py' in arg for arg in f1['streaming_review_argv']))
        self.assertIn('--isolated-worktree', f1['streaming_review_argv'])

        c3, n2, e3 = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root2),
                '--run-dir',
                str(run_dir2),
                '--harness',
                'claude',
            ]
        )
        self.assertEqual(c3, 0, (n2, e3))
        self.assertEqual([s['step_id'] for s in n2['started']], [2])
        self.assertEqual(n2['started'][0]['dispatch_mode'], 'resume')
        self.assertEqual(n2['started'][0]['resume_agent_id'], 'worker-sess-1')

    def test_finish_verify_regression_blocks_decorative_and_passes_real_fix(self):
        (self.repo / 'src' / '__init__.py').write_text('', encoding='utf-8')
        (self.repo / 'tests' / 'test_a.py').write_text(
            'import unittest\n'
            'from src.a import alpha\n\n\n'
            'class ATests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(alpha(), 1)\n',
            encoding='utf-8',
        )
        (self.repo / 'tests' / 'test_b.py').write_text(
            'import unittest\n'
            'from src.b import beta\n\n\n'
            'class BTests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(beta(), 2)\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'add baseline tests')
        self.identity['head'] = _git(self.repo, 'rev-parse', 'HEAD')

        state_root = self.root / 'state-vr'
        run_dir = self.root / 'run-vr'
        parsed = plan_module.parse_plan(str(self.plan))
        digest = plan_module.plan_digest(parsed)
        _, i_res = run_state_module.run(
            'init',
            {
                'identity': self.identity,
                'step_ids': [1, 2, 3],
                'step_dependencies': {'1': [], '2': [], '3': ['1', '2']},
            },
            str(state_root),
        )
        _, r_res = run_state_module.run(
            'review',
            {
                'identity': self.identity,
                'expected_revision': i_res['revision'],
                'digest': digest,
                'result': 'clean',
            },
            str(state_root),
        )
        _, a_res = run_state_module.run(
            'accept',
            {
                'identity': self.identity,
                'expected_revision': r_res['revision'],
                'digest': digest,
                'criteria': ['A1'],
                'criterion_text': {'A1': 'Alpha and beta return updated values.'},
            },
            str(state_root),
        )
        run_state_module.run(
            'claim',
            {'identity': self.identity, 'expected_revision': a_res['revision']},
            str(state_root),
        )

        env = {'AGENTS_REPO_FACTS_DIR': str(self.root / 'facts-cache')}
        code, next_out, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
                '--max-parallel',
                '2',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (next_out, stderr))

        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_a.py').write_text(
            'import unittest\n'
            'from src.a import alpha\n\n\n'
            'class ATests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(alpha(), 1)\n\n'
            '    def test_decorative(self):\n'
            '        self.assertEqual(1 + 1, 2)\n',
            encoding='utf-8',
        )
        log_path = run_dir / 'vr-check.log'
        log_path.write_text('OK\n', encoding='utf-8')
        a_hashes = {
            'src/a.py': hashlib.sha256(
                (self.repo / 'src' / 'a.py').read_bytes()
            ).hexdigest(),
            'tests/test_a.py': hashlib.sha256(
                (self.repo / 'tests' / 'test_a.py').read_bytes()
            ).hexdigest(),
        }
        handback_a = {
            'handback': 'Step 1 decorative test.',
            'changed_files': ['src/a.py', 'tests/test_a.py'],
            'checks': [
                {
                    'command': 'python3 -m unittest tests.test_a -v',
                    'argv': [sys.executable, '-m', 'unittest', 'tests/test_a.py', '-v'],
                    'cwd': str(self.repo),
                    'exit_status': 0,
                    'log_path': str(log_path),
                    'input_hashes': a_hashes,
                    'kind': 'auto',
                }
            ],
        }

        # --verify-regression blocks decorative tests before recording or ticking [x]
        code, fin_blocked, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '1',
                '--handback',
                json.dumps(handback_a),
                '--verify-regression',
            ],
            env=env,
        )
        self.assertEqual(code, 1, (fin_blocked, stderr))
        err_payload = json.loads(stderr)
        self.assertEqual(err_payload['status'], 'decorative_tests')
        self.assertEqual(err_payload['blocker']['code'], 'decorative_tests')
        self.assertFalse(plan_module.parse_plan(str(self.plan))['steps'][0]['done'])
        _, shown = run_state_module.run(
            'show', {'identity': self.identity}, str(state_root)
        )
        self.assertEqual(shown['steps']['1']['status'], 'running')

        # Default omission preserves prior behavior on the same handback
        code, fin_default, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '1',
                '--handback',
                json.dumps(handback_a),
            ],
            env=env,
        )
        self.assertEqual(code, 0, (fin_default, stderr))
        self.assertTrue(fin_default['ticked'])
        self.assertTrue(plan_module.parse_plan(str(self.plan))['steps'][0]['done'])

        # Real regression fix passes --verify-regression
        (self.repo / 'src' / 'b.py').write_text(
            'def beta():\n    return 20\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_b.py').write_text(
            'import unittest\n'
            'from src.b import beta\n\n\n'
            'class BTests(unittest.TestCase):\n'
            '    def test_updated(self):\n'
            '        self.assertEqual(beta(), 20)\n',
            encoding='utf-8',
        )
        b_hashes = {
            'src/b.py': hashlib.sha256(
                (self.repo / 'src' / 'b.py').read_bytes()
            ).hexdigest(),
            'tests/test_b.py': hashlib.sha256(
                (self.repo / 'tests' / 'test_b.py').read_bytes()
            ).hexdigest(),
        }
        handback_b = {
            'handback': 'Step 2 real regression test.',
            'changed_files': ['src/b.py', 'tests/test_b.py'],
            'checks': [
                {
                    'command': 'python3 -m unittest tests.test_b -v',
                    'argv': [sys.executable, '-m', 'unittest', 'tests/test_b.py', '-v'],
                    'cwd': str(self.repo),
                    'exit_status': 0,
                    'log_path': str(log_path),
                    'input_hashes': b_hashes,
                    'kind': 'auto',
                }
            ],
        }
        code, fin_verified, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '2',
                '--handback',
                json.dumps(handback_b),
                '--verify-regression',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (fin_verified, stderr))
        self.assertEqual(fin_verified['status'], 'recorded')
        self.assertTrue(fin_verified['ticked'])
        self.assertTrue(plan_module.parse_plan(str(self.plan))['steps'][1]['done'])

    def test_streaming_review_argv_isolated_worktree_prevents_mutation_and_reuses_verdicts(
        self,
    ):
        (self.repo / 'src' / 'keep.py').write_text(
            'def keep():\n    return 1\n', encoding='utf-8'
        )
        self.plan.write_text(
            '# Demo Plan\n\n'
            '## Context\n\nDemo repository.\n\n'
            '## Summary\n\n'
            '| File | Change |\n'
            '| --- | --- |\n'
            '| `src/a.py` | step 1 |\n'
            '| `src/keep.py` | step 1 |\n'
            '| `src/b.py` | step 2 |\n\n'
            '## Steps\n\n'
            '1. [ ] Step one\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: a and keep updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/a.py` and `src/keep.py`.\n\n'
            '2. [ ] Step two\n'
            '   - depends on: 1\n'
            '   - acceptance: A1\n'
            '   - done when: b updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/b.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. Works.\n\n'
            '## Verification\n\n'
            '- `python3 -m unittest discover -s tests -v`\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'two-step streaming plan')
        self.identity['head'] = _git(self.repo, 'rev-parse', 'HEAD')
        state_root = self.root / 'state_iso'
        run_dir = self.root / 'run_iso'
        parsed = plan_module.parse_plan(str(self.plan))
        digest = plan_module.plan_digest(parsed)
        _, i_res = run_state_module.run(
            'init',
            {
                'identity': self.identity,
                'step_ids': [1, 2],
                'step_dependencies': {'1': [], '2': ['1']},
            },
            str(state_root),
        )
        _, r_res = run_state_module.run(
            'review',
            {
                'identity': self.identity,
                'expected_revision': i_res['revision'],
                'digest': digest,
                'result': 'clean',
            },
            str(state_root),
        )
        _, a_res = run_state_module.run(
            'accept',
            {
                'identity': self.identity,
                'expected_revision': r_res['revision'],
                'digest': digest,
                'criteria': ['A1'],
                'criterion_text': {'A1': 'Works.'},
            },
            str(state_root),
        )
        run_state_module.run(
            'claim',
            {'identity': self.identity, 'expected_revision': a_res['revision']},
            str(state_root),
        )

        env = {
            'AGENTS_PRIOR_VERDICTS_DIR': str(self.root / 'prior-verdicts'),
            'AGENTS_STYLE_GATE_CACHE_DIR': str(self.root / 'style-gate-cache'),
            'AGENTS_CHECK_CACHE_DIR': str(self.root / 'check-cache'),
        }
        code, next_out, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (next_out, stderr))

        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'keep.py').write_text(
            'def keep():\n    return 10\n', encoding='utf-8'
        )
        a_sha = hashlib.sha256((self.repo / 'src' / 'a.py').read_bytes()).hexdigest()
        log_path = run_dir / 'step1.log'
        log_path.write_text('OK\n', encoding='utf-8')
        code, fin1, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '1',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Step 1 done',
                        'changed_files': ['src/a.py', 'src/keep.py'],
                        'checks': [
                            {
                                'command': 'python3 -m unittest tests.test_ab -v',
                                'argv': [
                                    sys.executable,
                                    '-m',
                                    'unittest',
                                    'tests.test_ab',
                                    '-v',
                                ],
                                'cwd': str(self.repo),
                                'exit_status': 0,
                                'log_path': str(log_path),
                                'input_hashes': {'src/a.py': a_sha},
                                'kind': 'auto',
                            }
                        ],
                    }
                ),
            ],
            env=env,
        )
        self.assertEqual(code, 0, (fin1, stderr))
        stream_argv = fin1['streaming_review_argv']
        self.assertIn('--isolated-worktree', stream_argv)

        merged_env = dict(os.environ, AGENTS_METRICS='off', **env)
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

        # Start step 2 before its worker edits files in the main repo
        code, next2, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (next2, stderr))

        # Concurrent step-2 edits in main repo (including mutating src/a.py)
        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 99\n', encoding='utf-8'
        )
        (self.repo / 'src' / 'b.py').write_text(
            'def beta():\n    return 20\n', encoding='utf-8'
        )

        flow_script = ROOT / 'scripts' / 'flow.py'
        stream_run_dir = run_dir / 'stream-review-step-1'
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

        # Finish step 2 and verify wrap-up reuses unmutated src/keep.py but re-reviews mutated src/a.py
        a_new_sha = hashlib.sha256(
            (self.repo / 'src' / 'a.py').read_bytes()
        ).hexdigest()
        b_sha = hashlib.sha256((self.repo / 'src' / 'b.py').read_bytes()).hexdigest()
        code, fin2, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '2',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Step 2 done',
                        'changed_files': ['src/b.py', 'src/a.py'],
                        'checks': [
                            {
                                'command': 'python3 -m unittest tests.test_ab -v',
                                'argv': [
                                    sys.executable,
                                    '-m',
                                    'unittest',
                                    'tests.test_ab',
                                    '-v',
                                ],
                                'cwd': str(self.repo),
                                'exit_status': 0,
                                'log_path': str(log_path),
                                'input_hashes': {
                                    'src/b.py': b_sha,
                                    'src/a.py': a_new_sha,
                                },
                                'kind': 'auto',
                            }
                        ],
                    }
                ),
            ],
            env=env,
        )
        self.assertEqual(code, 0, (fin2, stderr))
        code, prep_out, stderr = _run_plan_step(
            [
                'wrapup-prep',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
                '--run-start',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (prep_out, stderr))
        self.assertEqual(prep_out['status'], 'started')
        self.assertIn(
            'src/keep.py', prep_out['flow_start']['init']['prior_verified_paths']
        )
        self.assertNotIn(
            'src/a.py', prep_out['flow_start']['init']['prior_verified_paths']
        )

    def test_wrapup_prep_forwards_verify_regression_to_flow_start(self):
        (self.repo / 'src' / '__init__.py').write_text('', encoding='utf-8')
        (self.repo / 'tests' / 'test_ab.py').write_text(
            'import unittest\n'
            'from src.a import alpha\n\n\n'
            'class ABTests(unittest.TestCase):\n'
            '    def test_base(self):\n'
            '        self.assertEqual(alpha(), 1)\n',
            encoding='utf-8',
        )
        self.plan.write_text(
            '# Demo Plan\n\n'
            '## Context\n\nDemo repository.\n\n'
            '## Summary\n\n'
            '| File | Change |\n'
            '| --- | --- |\n'
            '| `src/a.py` | update alpha |\n\n'
            '## Steps\n\n'
            '1. [ ] Update alpha\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: alpha updated\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/a.py` and `tests/test_ab.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. Alpha returns updated value.\n\n'
            '## Verification\n\n'
            '- `python3 -m unittest discover -s tests -v`\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'single step plan')
        self.identity['head'] = _git(self.repo, 'rev-parse', 'HEAD')
        state_root = self.root / 'state-vr-wrap'
        run_dir = self.root / 'run-vr-wrap'
        parsed = plan_module.parse_plan(str(self.plan))
        digest = plan_module.plan_digest(parsed)
        _, i_res = run_state_module.run(
            'init',
            {
                'identity': self.identity,
                'step_ids': [1],
                'step_dependencies': {'1': []},
            },
            str(state_root),
        )
        _, r_res = run_state_module.run(
            'review',
            {
                'identity': self.identity,
                'expected_revision': i_res['revision'],
                'digest': digest,
                'result': 'clean',
            },
            str(state_root),
        )
        _, a_res = run_state_module.run(
            'accept',
            {
                'identity': self.identity,
                'expected_revision': r_res['revision'],
                'digest': digest,
                'criteria': ['A1'],
                'criterion_text': {'A1': 'Alpha returns updated value.'},
            },
            str(state_root),
        )
        run_state_module.run(
            'claim',
            {'identity': self.identity, 'expected_revision': a_res['revision']},
            str(state_root),
        )
        env = {
            'AGENTS_PRIOR_VERDICTS_DIR': str(self.root / 'prior-verdicts'),
            'AGENTS_REPO_FACTS_DIR': str(self.root / 'facts-cache'),
        }
        code, _, stderr = _run_plan_step(
            [
                'next',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
            ],
            env=env,
        )
        self.assertEqual(code, 0, stderr)

        (self.repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 10\n', encoding='utf-8'
        )
        (self.repo / 'tests' / 'test_ab.py').write_text(
            'import unittest\n'
            'from src.a import alpha\n\n\n'
            'class ABTests(unittest.TestCase):\n'
            '    def test_updated(self):\n'
            '        self.assertEqual(alpha(), 10)\n',
            encoding='utf-8',
        )
        log_path = run_dir / 'step1.log'
        log_path.write_text('OK\n', encoding='utf-8')
        hashes = {
            'src/a.py': hashlib.sha256(
                (self.repo / 'src' / 'a.py').read_bytes()
            ).hexdigest(),
            'tests/test_ab.py': hashlib.sha256(
                (self.repo / 'tests' / 'test_ab.py').read_bytes()
            ).hexdigest(),
        }
        code, fin, stderr = _run_plan_step(
            [
                'finish',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--step',
                '1',
                '--handback',
                json.dumps(
                    {
                        'handback': 'Step 1 done.',
                        'changed_files': ['src/a.py', 'tests/test_ab.py'],
                        'checks': [
                            {
                                'command': 'python3 -m unittest tests.test_ab -v',
                                'argv': [
                                    sys.executable,
                                    '-m',
                                    'unittest',
                                    'tests/test_ab.py',
                                    '-v',
                                ],
                                'cwd': str(self.repo),
                                'exit_status': 0,
                                'log_path': str(log_path),
                                'input_hashes': hashes,
                                'kind': 'auto',
                            }
                        ],
                    }
                ),
            ],
            env=env,
        )
        self.assertEqual(code, 0, (fin, stderr))

        code, prep_no_start, stderr = _run_plan_step(
            [
                'wrapup-prep',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
                '--no-commit',
                '--verify-regression',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (prep_no_start, stderr))
        self.assertIn('--verify-regression', prep_no_start['flow_start_argv'])

        code, prep_started, stderr = _run_plan_step(
            [
                'wrapup-prep',
                '--plan',
                str(self.plan),
                '--state-root',
                str(state_root),
                '--run-dir',
                str(run_dir),
                '--harness',
                'claude',
                '--no-commit',
                '--verify-regression',
                '--run-start',
            ],
            env=env,
        )
        self.assertEqual(code, 0, (prep_started, stderr))
        self.assertEqual(prep_started['status'], 'started')
        self.assertEqual(
            prep_started['flow_start']['regression_verification']['status'],
            'verified',
        )


if __name__ == '__main__':
    unittest.main()
