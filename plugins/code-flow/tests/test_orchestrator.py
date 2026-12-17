import ast
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, RUN_STATE_SCRIPT, load_plan_module, load_script_module

SCRIPTS_DIR = ROOT / 'scripts'
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _flow import orchestrator as orchestrator_mod  # noqa: E402
from _flow.orchestrator import (  # noqa: E402
    AgentRequest,
    run_plan_do_loop,
    run_wrapup_loop,
)

plan_module = load_plan_module()
run_state_module = load_script_module(RUN_STATE_SCRIPT, 'orch_test_run_state')
WRAPUP_WORKFLOW_PATH = ROOT / 'workflows' / 'wrapup_workflow.py'
PLAN_DO_WORKFLOW_PATH = ROOT / 'workflows' / 'plan_do_workflow.py'


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _create_base_repo(root: Path, with_plan: bool = False) -> dict:
    repo = root / 'repo'
    repo.mkdir(parents=True)
    _git(repo, 'init', '-q')
    _git(repo, 'config', 'user.name', 'Orchestrator Test')
    _git(repo, 'config', 'user.email', 'orch@example.test')

    (repo / 'src').mkdir()
    (repo / 'src' / 'a.py').write_text('def alpha():\n    return 1\n', encoding='utf-8')
    (repo / 'src' / 'b.py').write_text('def beta():\n    return 2\n', encoding='utf-8')
    (repo / 'tests').mkdir()
    (repo / 'tests' / 'test_ab.py').write_text(
        'import unittest\n\n\n'
        'class SampleTests(unittest.TestCase):\n'
        '    def test_ok(self):\n'
        '        self.assertTrue(True)\n',
        encoding='utf-8',
    )

    plan_path = repo / 'plans' / 'demo.md'
    if with_plan:
        plan_path.parent.mkdir(parents=True)
        plan_path.write_text(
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
            '   - done when: alpha returns 10\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/a.py`.\n\n'
            '2. [ ] Update beta\n'
            '   - depends on: none\n'
            '   - acceptance: A1\n'
            '   - done when: beta returns 20\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Edit `src/b.py`.\n\n'
            '3. [ ] Finalize alpha\n'
            '   - depends on: 1, 2\n'
            '   - acceptance: A1\n'
            '   - done when: alpha returns 11\n'
            '   - test: `python3 -m unittest tests.test_ab -v`\n'
            '   - Update `src/a.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. Alpha and beta return updated values.\n\n'
            '## Verification\n\n'
            '- `python3 -m unittest discover -s tests -v`\n',
            encoding='utf-8',
        )

    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'init')

    info = {'repo': repo, 'plan': plan_path}
    if with_plan:
        state_root = root / 'state'
        info['state_root'] = state_root
        info['revision'] = _init_plan_state(
            repo,
            plan_path,
            state_root,
            {'1': [], '2': [], '3': ['1', '2']},
            'Alpha and beta return updated values.',
        )
    return info


def _init_plan_state(
    repo: Path,
    plan_path: Path,
    state_root: Path,
    step_dependencies: dict,
    criterion_text: str,
) -> int:
    head = _git(repo, 'rev-parse', 'HEAD')
    branch = _git(repo, 'symbolic-ref', '--short', '-q', 'HEAD')
    identity = {
        'worktree_root': str(repo),
        'git_dir': str((repo / '.git').resolve()),
        'branch': branch,
        'head': head,
        'plan_realpath': str(plan_path.resolve()),
    }
    digest = plan_module.plan_digest(plan_module.parse_plan(str(plan_path)))
    _, init_res = run_state_module.run(
        'init',
        {
            'identity': identity,
            'step_ids': [int(step_id) for step_id in step_dependencies],
            'step_dependencies': step_dependencies,
        },
        str(state_root),
    )
    _, rev_res = run_state_module.run(
        'review',
        {
            'identity': identity,
            'expected_revision': init_res['revision'],
            'digest': digest,
            'result': 'clean',
        },
        str(state_root),
    )
    _, acc_res = run_state_module.run(
        'accept',
        {
            'identity': identity,
            'expected_revision': rev_res['revision'],
            'digest': digest,
            'criteria': ['A1'],
            'criterion_text': {'A1': criterion_text},
        },
        str(state_root),
    )
    _, claim_res = run_state_module.run(
        'claim',
        {
            'identity': identity,
            'expected_revision': acc_res['revision'],
            'owner': 'orch-test-owner',
        },
        str(state_root),
    )
    return claim_res['revision']


def _read_group_paths_from_prompt(request: AgentRequest) -> list:
    if request.metadata.get('review_worktree'):
        wt = Path(request.metadata['review_worktree'])
        if not wt.exists():
            raise AssertionError(f'expected isolated review worktree at {wt}')
    if request.prompt_path and Path(request.prompt_path).is_file():
        packet_line = [
            line
            for line in Path(request.prompt_path)
            .read_text(encoding='utf-8')
            .splitlines()
            if line.startswith('- Packet: `')
        ]
        if packet_line:
            pkt_path = packet_line[0].split('`')[1]
            pkt = json.loads(Path(pkt_path).read_text(encoding='utf-8'))
            return list(pkt.get('assigned_paths') or [])
    return []


class OrchestratorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self._old_metrics = os.environ.get('AGENTS_METRICS')
        os.environ['AGENTS_METRICS'] = 'off'

    def tearDown(self) -> None:
        if self._old_metrics is None:
            os.environ.pop('AGENTS_METRICS', None)
        else:
            os.environ['AGENTS_METRICS'] = self._old_metrics

    async def test_plan_do_multi_wave_warm_resume_streaming_overlap_and_wrapup(
        self,
    ) -> None:
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']
        run_dir = self.root / 'plan-run'
        dispatches = []
        wave2_started = asyncio.Event()
        streaming_saw_overlap = False

        async def run_agent(request: AgentRequest) -> dict:
            nonlocal streaming_saw_overlap
            dispatches.append(request)

            if request.role == 'worker' and 'step_id' in request.metadata:
                step_id = request.metadata['step_id']
                if step_id == 1:
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 10\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'updated alpha to 10',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                        'agent_id': 'worker-a',
                    }
                if step_id == 2:
                    (repo / 'src' / 'b.py').write_text(
                        'def beta():\n    return 20\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'updated beta to 20',
                        'changed_files': ['src/b.py'],
                        'checks': [],
                        'agent_id': 'worker-b',
                    }
                if step_id == 3:
                    wave2_started.set()
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 11\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'updated alpha to 11',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                        'agent_id': request.resume_agent_id or 'worker-a',
                    }

            if request.metadata.get('review_worktree'):
                await wave2_started.wait()
                streaming_saw_overlap = True

            paths = _read_group_paths_from_prompt(request)
            acceptance = []
            if request.prompt_path and Path(request.prompt_path).is_file():
                text = Path(request.prompt_path).read_text(encoding='utf-8')
                if '`A1`' in text:
                    acceptance.append(
                        {
                            'id': 'A1',
                            'status': 'proven by test',
                            'method': 'test-inspection',
                            'source': 'tests/test_ab.py:5',
                        }
                    )
            return {
                'group': request.metadata['group'],
                'read': paths,
                'findings': [],
                'acceptance': acceptance,
                'dispatch_seconds': 0.1,
                'tool_calls': 3,
                'agent_id': f'rev-{request.metadata["group"]}',
            }

        phases = []
        logs = []
        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(run_dir),
            repo=str(repo),
            no_commit=True,
            streaming_review=True,
            phase=phases.append,
            log=logs.append,
        )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertTrue(streaming_saw_overlap)
        step3_req = next(r for r in dispatches if r.metadata.get('step_id') == 3)
        self.assertEqual(step3_req.dispatch_mode, 'resume')
        self.assertEqual(step3_req.resume_agent_id, 'worker-a')
        self.assertEqual(len(outcome['streaming_reviews']), 1)
        self.assertEqual(outcome['streaming_reviews'][0]['status'], 'ready')
        self.assertEqual(
            (repo / 'src' / 'a.py').read_text(encoding='utf-8'),
            'def alpha():\n    return 11\n',
        )
        plan_text = env['plan'].read_text(encoding='utf-8')
        self.assertIn('1. [x] Update alpha', plan_text)
        self.assertIn('2. [x] Update beta', plan_text)
        self.assertIn('3. [x] Finalize alpha', plan_text)
        self.assertIn('Plan wave 1', phases)
        self.assertIn('Plan wave 2', phases)
        self.assertIn('Streaming review drain', phases)

    async def test_wrapup_fix_and_verify_round_transitions(self) -> None:
        env = _create_base_repo(self.root, with_plan=False)
        repo: Path = env['repo']
        (repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 0\n', encoding='utf-8'
        )
        (repo / 'tests' / 'test_ab.py').write_text(
            'import unittest\n\nfrom src.a import alpha\n\n\n'
            'class SampleTests(unittest.TestCase):\n'
            '    def test_alpha(self):\n'
            '        self.assertEqual(alpha(), 1)\n',
            encoding='utf-8',
        )

        run_dir = self.root / 'wrapup-run'
        calls = []

        async def run_agent(request: AgentRequest) -> dict:
            calls.append(request)
            if request.role in ('reviewer', 'style-reviewer'):
                round_num = request.metadata['round']
                paths = _read_group_paths_from_prompt(request)
                if round_num == 1:
                    return {
                        'group': request.metadata['group'],
                        'read': paths,
                        'findings': [
                            {
                                'id': 'F1',
                                'severity': 'Major',
                                'file': 'src/a.py',
                                'line': 2,
                                'summary': 'alpha returns 0 instead of 1',
                                'root_cause': 'wrong constant',
                                'standard': 'code-design.md Architecture',
                            }
                        ],
                        'acceptance': [],
                        'dispatch_seconds': 0.2,
                        'tool_calls': 4,
                        'agent_id': 'rev-r1',
                    }
                return {
                    'group': request.metadata['group'],
                    'read': paths,
                    'findings': [],
                    'acceptance': [],
                    'dispatch_seconds': 0.1,
                    'tool_calls': 2,
                    'agent_id': 'rev-r2',
                }

            self.assertEqual(request.role, 'worker')
            (repo / 'src' / 'a.py').write_text(
                'def alpha():\n    return 1\n', encoding='utf-8'
            )
            return {
                'status': 'done',
                'changed_files': ['src/a.py'],
                'dispositions': [
                    {
                        'id': 'F1',
                        'root_cause': 'wrong constant',
                        'classification': 'semantic',
                        'disposition': 'fixed',
                    }
                ],
                'tool_calls': 3,
                'dispatch_seconds': 0.15,
                'agent_id': 'worker-fix-1',
            }

        outcome = await run_wrapup_loop(
            str(repo),
            run_agent,
            run_dir=str(run_dir),
            no_commit=True,
            auto_checks=True,
            async_checks=True,
        )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(
            [(r['round'], r['round_kind'], r['action']) for r in outcome['rounds']],
            [
                (1, 'initial-correctness', 'fix'),
                (2, 'post-exit-correctness', 'checks_and_ready'),
            ],
        )
        dispositions = json.loads(
            (run_dir / 'dispositions.json').read_text(encoding='utf-8')
        )
        self.assertEqual(dispositions['findings'][0]['disposition'], 'fixed')
        self.assertTrue(Path(outcome['verified_verdicts_path']).is_file())

    async def test_wrapup_warm_reviewer_resume_and_coverage_retry(self) -> None:
        env = _create_base_repo(self.root, with_plan=False)
        repo: Path = env['repo']
        (repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 99\n', encoding='utf-8'
        )

        run_dir = self.root / 'warm-run'
        reviewer_calls = []

        async def run_agent(request: AgentRequest) -> dict:
            if request.role in ('reviewer', 'style-reviewer'):
                reviewer_calls.append(request)
                idx = len(reviewer_calls)
                if idx == 1:
                    return {
                        'group': request.metadata['group'],
                        'read': [],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 0.1,
                        'agent_id': 'rev-warm-1',
                    }
                if idx == 2:
                    self.assertEqual(request.dispatch_mode, 'resume')
                    self.assertEqual(request.resume_agent_id, 'rev-warm-1')
                    return {
                        'group': request.metadata['group'],
                        'read': ['src/a.py'],
                        'findings': [
                            {
                                'id': 'F1',
                                'severity': 'Major',
                                'file': 'src/a.py',
                                'line': 1,
                                'summary': 'missing annotation',
                                'root_cause': 'untyped function',
                                'standard': 'python.md Language & Types',
                            }
                        ],
                        'acceptance': [],
                        'dispatch_seconds': 0.1,
                        'agent_id': 'rev-warm-1',
                    }
                self.assertEqual(request.dispatch_mode, 'resume')
                self.assertEqual(request.resume_agent_id, 'rev-warm-1')
                return {
                    'group': request.metadata['group'],
                    'read': ['src/a.py'],
                    'findings': [],
                    'acceptance': [],
                    'dispatch_seconds': 0.1,
                    'agent_id': 'rev-warm-1',
                }

            (repo / 'src' / 'a.py').write_text(
                'def alpha() -> int:\n    return 99\n', encoding='utf-8'
            )
            return {
                'status': 'done',
                'changed_files': ['src/a.py'],
                'dispositions': [
                    {
                        'id': 'F1',
                        'root_cause': 'untyped function',
                        'classification': 'semantic',
                        'disposition': 'fixed',
                    }
                ],
                'dispatch_seconds': 0.1,
                'tool_calls': 2,
            }

        outcome = await run_wrapup_loop(
            str(repo),
            run_agent,
            run_dir=str(run_dir),
            scope=['src/a.py'],
            no_commit=True,
            auto_checks=False,
            async_checks=False,
        )
        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(len(reviewer_calls), 3)
        self.assertEqual(reviewer_calls[0].dispatch_mode, 'fresh')
        self.assertEqual(reviewer_calls[1].dispatch_mode, 'resume')
        self.assertEqual(reviewer_calls[2].dispatch_mode, 'resume')

    async def test_wrapup_blocker_escalation_cases(self) -> None:
        cases = (
            ('stop_budget_exhausted', 'budget'),
            ('worker_blocked', 'worker_block'),
            ('worker_blocked', 'unparseable_worker'),
            ('stop_user_decision', 'user_decision'),
        )
        for expected_reason, mode_kind in cases:
            with self.subTest(expected_reason=expected_reason):
                case_root = self.root / mode_kind
                case_root.mkdir()
                env = _create_base_repo(case_root, with_plan=False)
                repo: Path = env['repo']
                (repo / 'src' / 'a.py').write_text(
                    'def alpha():\n    return 99\n', encoding='utf-8'
                )
                counter = {'n': 0}

                async def run_agent(request: AgentRequest) -> dict:
                    if request.role in ('reviewer', 'style-reviewer'):
                        counter['n'] += 1
                        if mode_kind == 'user_decision':
                            return {
                                'group': request.metadata['group'],
                                'read': ['src/a.py'],
                                'findings': [],
                                'acceptance': [
                                    {
                                        'id': 'A1',
                                        'status': 'blocked',
                                        'method': 'unavailable',
                                        'source': 'user_decision required',
                                        'user_decision': True,
                                    }
                                ],
                                'dispatch_seconds': 0.1,
                            }
                        return {
                            'group': request.metadata['group'],
                            'read': ['src/a.py'],
                            'findings': [
                                {
                                    'id': f'F{counter["n"]}',
                                    'severity': 'Major',
                                    'file': 'src/a.py',
                                    'line': 1,
                                    'summary': f'persistent defect {counter["n"]}',
                                    'root_cause': 'unresolved',
                                    'standard': 'code-design.md Architecture',
                                }
                            ],
                            'acceptance': [],
                            'dispatch_seconds': 0.1,
                        }

                    if mode_kind == 'unparseable_worker':
                        return 'fixed everything, trust me'
                    if mode_kind == 'worker_block':
                        return {
                            'status': 'blocked',
                            'changed_files': [],
                            'dispositions': [],
                            'blocker': 'missing API contract decision',
                        }
                    return {
                        'status': 'done',
                        'changed_files': ['src/a.py'],
                        'dispositions': [
                            {
                                'id': f'F{counter["n"]}',
                                'root_cause': 'unresolved',
                                'classification': 'semantic',
                                'disposition': 'fixed',
                            }
                        ],
                        'dispatch_seconds': 0.1,
                    }

                acceptance = (
                    [{'id': 'A1', 'text': 'Decision needed', 'source': 'req'}]
                    if mode_kind == 'user_decision'
                    else None
                )
                outcome = await run_wrapup_loop(
                    str(repo),
                    run_agent,
                    run_dir=str(case_root / 'run'),
                    scope=['src/a.py'],
                    acceptance=acceptance,
                    no_commit=True,
                    auto_checks=False,
                    async_checks=False,
                )
                self.assertEqual(outcome['status'], 'blocked', outcome)
                self.assertEqual(outcome['reason'], expected_reason)
                if mode_kind == 'unparseable_worker':
                    self.assertIn('unparseable worker result', outcome['blocker'])

    async def test_plan_do_recovers_from_style_gate_failure_and_surfaces_worker_block(
        self,
    ) -> None:
        if shutil.which('ruff') is None:
            self.skipTest('ruff is required to trigger the style gate')
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']
        fix_attempts = {'step1': 0}
        requests = []

        async def run_agent(request: AgentRequest) -> dict:
            requests.append(request)
            if request.role == 'worker' and 'step_id' in request.metadata:
                step_id = request.metadata['step_id']
                if step_id == 1 and fix_attempts['step1'] == 0:
                    fix_attempts['step1'] += 1
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return undefined_alpha_value\n',
                        encoding='utf-8',
                    )
                    return {
                        'status': 'done',
                        'handback': 'wrote src/a.py',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                        'agent_id': 'w1',
                    }
                if step_id == 1:
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 10\n',
                        encoding='utf-8',
                    )
                    return {'status': 'done', 'changed_files': ['src/a.py']}
                if step_id == 2:
                    return {
                        'status': 'blocked',
                        'handback': 'cannot update beta',
                        'changed_files': [],
                        'blocker': 'conflicting requirement on beta',
                    }
            return {
                'group': request.metadata['group'],
                'read': _read_group_paths_from_prompt(request),
                'findings': [],
                'acceptance': [],
                'dispatch_seconds': 0.1,
            }

        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(self.root / 'plan-block-run'),
            repo=str(repo),
            no_commit=True,
            streaming_review=False,
        )

        self.assertEqual(outcome['status'], 'blocked', outcome)
        self.assertEqual(outcome['reason'], 'worker_blocked')
        self.assertEqual(outcome['step_id'], 2)
        self.assertIn('1. [x] Update alpha', env['plan'].read_text(encoding='utf-8'))
        style_fixes = [r for r in requests if r.title == 'step 1 style-gate fix 1']
        self.assertEqual(len(style_fixes), 1)
        self.assertEqual(style_fixes[0].dispatch_mode, 'resume')
        self.assertEqual(style_fixes[0].resume_agent_id, 'w1')

    async def test_plan_do_blocks_on_unparseable_step_worker_result(self) -> None:
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']

        async def run_agent(request: AgentRequest) -> str:
            (repo / 'src' / 'a.py').write_text(
                'def alpha():\n    return 10\n', encoding='utf-8'
            )
            return 'I think I finished the step.'

        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(self.root / 'plan-unparseable-run'),
            repo=str(repo),
            no_commit=True,
            streaming_review=False,
        )

        self.assertEqual(outcome['status'], 'blocked', outcome)
        self.assertEqual(outcome['reason'], 'worker_blocked')
        self.assertIn('unparseable worker result', outcome['blocker'])
        self.assertIn('1. [ ] Update alpha', env['plan'].read_text(encoding='utf-8'))

    async def test_plan_do_accepts_handback_file_status_with_prose_result(
        self,
    ) -> None:
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']

        async def run_agent(request: AgentRequest) -> object:
            step_id = request.metadata['step_id']
            if step_id == 2:
                return {'status': 'blocked', 'blocker': 'stop after step 1'}
            (repo / 'src' / 'a.py').write_text(
                'def alpha():\n    return 10\n', encoding='utf-8'
            )
            handback_path = re.search(
                r'`([^`]*step-1-handback\.json)`', request.prompt
            ).group(1)
            Path(handback_path).write_text(
                json.dumps(
                    {
                        'status': 'done',
                        'handback': 'updated alpha to 10',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                    }
                ),
                encoding='utf-8',
            )
            return 'Step 1 is done; see the handback file.'

        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(self.root / 'plan-handback-file-run'),
            repo=str(repo),
            no_commit=True,
            streaming_review=False,
        )

        self.assertEqual(outcome['status'], 'blocked', outcome)
        self.assertEqual(outcome['step_id'], 2)
        self.assertIn('1. [x] Update alpha', env['plan'].read_text(encoding='utf-8'))

    async def test_workflow_entrypoints_execute_with_antigravity_globals(self) -> None:
        env_wrap = _create_base_repo(self.root / 'wf_wrap', with_plan=False)
        wrap_repo: Path = env_wrap['repo']
        (wrap_repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 7\n', encoding='utf-8'
        )

        recorded_agent_calls = []
        recorded_phases = []
        recorded_logs = []

        class FakeAgentSession:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.conversation_id = None
                self.turns = 0

            async def __call__(self, prompt: str, schema: dict) -> dict:
                self.turns += 1
                self.conversation_id = f'conv-{len(recorded_agent_calls) + 1}'
                recorded_agent_calls.append(
                    {'kwargs': self.kwargs, 'turns': self.turns, 'schema': schema}
                )
                return {
                    'group': 'g1',
                    'read': ['src/a.py'],
                    'findings': [],
                    'acceptance': [],
                    'dispatch_seconds': 0.1,
                }

        def fake_agent(**kwargs):
            return FakeAgentSession(**kwargs)

        async def fake_parallel(items, fn):
            return list(await asyncio.gather(*(fn(item) for item in items)))

        wrap_ns = {
            '__name__': '__main__',
            '__file__': str(WRAPUP_WORKFLOW_PATH),
            'agent': fake_agent,
            'parallel': fake_parallel,
            'phase': recorded_phases.append,
            'log': recorded_logs.append,
            'WORKSPACES': (str(wrap_repo),),
            'args': {
                'repo': str(wrap_repo),
                'run_dir': str(self.root / 'wf_wrap_run'),
                'scope': ['src/a.py'],
                'no_commit': True,
                'auto_checks': False,
                'async_checks': False,
            },
        }
        wrap_code = compile(
            WRAPUP_WORKFLOW_PATH.read_text(encoding='utf-8'),
            str(WRAPUP_WORKFLOW_PATH),
            'exec',
            flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
        coro = eval(wrap_code, wrap_ns)
        await coro
        wrap_out = wrap_ns['result']
        self.assertEqual(wrap_out['status'], 'ready', wrap_out)
        self.assertIsNone(recorded_agent_calls[0]['kwargs']['model'])
        self.assertTrue(recorded_phases)
        self.assertTrue(recorded_logs)

        env_plan = _create_base_repo(self.root / 'wf_plan', with_plan=True)
        plan_repo: Path = env_plan['repo']
        plan_sessions = {}

        class FakePlanAgent:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.conversation_id = None

            async def __call__(self, prompt: str, schema: dict) -> dict:
                if self.conversation_id is None:
                    self.conversation_id = f'plan-conv-{len(plan_sessions) + 1}'
                    plan_sessions[self.conversation_id] = self
                if 'step 1' in (self.kwargs.get('role') or ''):
                    (plan_repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 10\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'step 1 done',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                    }
                if 'step 2' in (self.kwargs.get('role') or ''):
                    (plan_repo / 'src' / 'b.py').write_text(
                        'def beta():\n    return 20\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'step 2 done',
                        'changed_files': ['src/b.py'],
                        'checks': [],
                    }
                if 'step 3' in (self.kwargs.get('role') or ''):
                    (plan_repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 11\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'step 3 done',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                    }
                paths = []
                for line in prompt.splitlines():
                    if line.startswith('- Packet: `'):
                        pkt = json.loads(
                            Path(line.split('`')[1]).read_text(encoding='utf-8')
                        )
                        paths = list(pkt.get('assigned_paths') or [])
                        break
                group_id = 'g1'
                for line in prompt.splitlines():
                    if line.startswith('# Close-out inspection dispatch:'):
                        for part in line.split(','):
                            if 'group ' in part:
                                group_id = part.strip().split()[1]
                return {
                    'group': group_id,
                    'read': paths,
                    'findings': [],
                    'acceptance': [
                        {
                            'id': 'A1',
                            'status': 'proven by test',
                            'method': 'test-inspection',
                            'source': 'tests/test_ab.py:5',
                        }
                    ]
                    if '`A1`' in prompt
                    else [],
                    'dispatch_seconds': 0.1,
                }

        plan_ns = {
            '__name__': '__main__',
            '__file__': str(PLAN_DO_WORKFLOW_PATH),
            'agent': lambda **kwargs: FakePlanAgent(**kwargs),
            'parallel': fake_parallel,
            'phase': lambda _name: None,
            'log': lambda _msg: None,
            'WORKSPACES': (str(plan_repo),),
            'args': {
                'plan': str(env_plan['plan']),
                'state_root': str(env_plan['state_root']),
                'repo': str(plan_repo),
                'run_dir': str(self.root / 'wf_plan_run'),
                'no_commit': True,
                'streaming_review': False,
            },
        }
        plan_code = compile(
            PLAN_DO_WORKFLOW_PATH.read_text(encoding='utf-8'),
            str(PLAN_DO_WORKFLOW_PATH),
            'exec',
            flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
        await eval(plan_code, plan_ns)
        plan_out = plan_ns['result']
        self.assertEqual(plan_out['status'], 'ready', plan_out)

    async def test_wrapup_verification_retry_dispatches_unverified_findings(
        self,
    ) -> None:
        cases = (
            ('verified_and_fixed', 'ready', 'fixed'),
            ('still_unverified_blocked', 'blocked', None),
            ('withdrawn_declined', 'ready', 'declined'),
        )
        for mode_kind, expected_status, expected_disp in cases:
            with self.subTest(mode_kind=mode_kind):
                case_root = self.root / f'verify_{mode_kind}'
                case_root.mkdir()
                env = _create_base_repo(case_root, with_plan=False)
                repo: Path = env['repo']
                (repo / 'src' / 'a.py').write_text(
                    'def alpha():\n    return 0\n', encoding='utf-8'
                )
                run_dir = case_root / 'run'
                reviewer_calls = []
                worker_calls = []

                async def run_agent(request: AgentRequest) -> dict:
                    if request.role in ('reviewer', 'style-reviewer'):
                        reviewer_calls.append(request)
                        paths = _read_group_paths_from_prompt(request)
                        if len(reviewer_calls) == 1:
                            return {
                                'group': request.metadata['group'],
                                'read': paths,
                                'findings': [
                                    {
                                        'id': 'F1',
                                        'severity': 'Minor',
                                        'file': 'src/a.py',
                                        'line': 99,
                                        'summary': 'out of bounds line finding',
                                        'root_cause': 'wrong constant',
                                        'standard': 'code-style.md Naming',
                                    }
                                ],
                                'acceptance': [],
                                'dispatch_seconds': 0.1,
                                'agent_id': 'rev-unverified-1',
                            }
                        self.assertEqual(request.dispatch_mode, 'resume')
                        self.assertEqual(request.resume_agent_id, 'rev-unverified-1')
                        if mode_kind == 'verified_and_fixed':
                            retry_findings = [
                                {
                                    'id': 'F1',
                                    'severity': 'Minor',
                                    'file': 'src/a.py',
                                    'line': 2,
                                    'summary': 'alpha returns 0',
                                    'root_cause': 'wrong constant',
                                    'standard': 'code-style.md Naming',
                                }
                            ]
                        elif mode_kind == 'still_unverified_blocked':
                            retry_findings = [
                                {
                                    'id': 'F1',
                                    'severity': 'Minor',
                                    'file': 'src/a.py',
                                    'line': 99,
                                    'summary': 'still out of bounds',
                                    'root_cause': 'wrong constant',
                                }
                            ]
                        else:
                            retry_findings = []
                        return {
                            'group': request.metadata['group'],
                            'read': paths,
                            'findings': retry_findings,
                            'acceptance': [],
                            'dispatch_seconds': 0.1,
                            'agent_id': 'rev-unverified-1',
                        }

                    worker_calls.append(request)
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 1\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'changed_files': ['src/a.py'],
                        'dispositions': [
                            {
                                'id': 'F1',
                                'root_cause': 'wrong constant',
                                'classification': 'semantic',
                                'disposition': 'fixed',
                            }
                        ],
                        'dispatch_seconds': 0.1,
                        'tool_calls': 2,
                    }

                outcome = await run_wrapup_loop(
                    str(repo),
                    run_agent,
                    run_dir=str(run_dir),
                    scope=['src/a.py'],
                    no_commit=True,
                    auto_checks=False,
                    async_checks=False,
                )

                self.assertEqual(outcome['status'], expected_status, outcome)
                self.assertEqual(len(reviewer_calls), 2)
                if mode_kind == 'still_unverified_blocked':
                    self.assertEqual(outcome['reason'], 'unverified_findings')
                    self.assertEqual(len(worker_calls), 0)
                else:
                    dispositions = json.loads(
                        (run_dir / 'dispositions.json').read_text(encoding='utf-8')
                    )
                    self.assertEqual(
                        dispositions['findings'][0]['disposition'], expected_disp
                    )
                    if mode_kind == 'verified_and_fixed':
                        self.assertEqual(len(worker_calls), 1)
                        self.assertIn(
                            'return 1',
                            (repo / 'src' / 'a.py').read_text(encoding='utf-8'),
                        )
                    else:
                        self.assertEqual(len(worker_calls), 0)

    async def test_plan_do_streaming_review_respects_concurrency_bound(self) -> None:
        repo = self.root / 'stream_cap_repo'
        repo.mkdir()
        _git(repo, 'init', '-q')
        _git(repo, 'config', 'user.name', 'Orchestrator Test')
        _git(repo, 'config', 'user.email', 'orch@example.test')
        (repo / 'src').mkdir()
        for idx in range(1, 7):
            (repo / 'src' / f'm{idx}.py').write_text(
                f'def fn{idx}():\n    return {idx}\n', encoding='utf-8'
            )
        plan_path = repo / 'plans' / 'stream_cap.md'
        plan_path.parent.mkdir(parents=True)
        plan_path.write_text(
            '# Cap Plan\n\n'
            '## Context\n\nCap test.\n\n'
            '## Summary\n\n'
            '| File | Change |\n'
            '| --- | --- |\n'
            + ''.join(f'| `src/m{idx}.py` | update m{idx} |\n' for idx in range(1, 7))
            + '\n## Steps\n\n'
            + ''.join(
                f'{idx}. [ ] Update m{idx}\n'
                f'   - depends on: none\n'
                f'   - acceptance: A1\n'
                f'   - done when: m{idx} updated\n'
                f'   - test: `true`\n'
                f'   - Edit `src/m{idx}.py`.\n\n'
                for idx in range(1, 6)
            )
            + '6. [ ] Finalize m6\n'
            '   - depends on: 1, 2, 3, 4, 5\n'
            '   - acceptance: A1\n'
            '   - done when: m6 updated\n'
            '   - test: `true`\n'
            '   - Edit `src/m6.py`.\n\n'
            '## Acceptance\n\n'
            '- A1. All modules updated.\n\n'
            '## Verification\n\n'
            '- `true`\n',
            encoding='utf-8',
        )
        _git(repo, 'add', '.')
        _git(repo, 'commit', '-qm', 'init')

        state_root = self.root / 'stream_cap_state'
        _init_plan_state(
            repo,
            plan_path,
            state_root,
            {
                '1': [],
                '2': [],
                '3': [],
                '4': [],
                '5': [],
                '6': ['1', '2', '3', '4', '5'],
            },
            'All modules updated.',
        )

        active_streaming = 0
        max_active_streaming = 0
        observed_before_release = 0
        cap_reached = asyncio.Event()
        release_streaming = asyncio.Event()
        orig_wrapup = orchestrator_mod.run_wrapup_loop

        async def wrapped_wrapup(*args, **kwargs):
            nonlocal active_streaming, max_active_streaming
            if not kwargs.get('stop_before_fixes'):
                return await orig_wrapup(*args, **kwargs)
            active_streaming += 1
            if active_streaming > max_active_streaming:
                max_active_streaming = active_streaming
            if active_streaming >= 4:
                cap_reached.set()
            try:
                await release_streaming.wait()
                return await orig_wrapup(*args, **kwargs)
            finally:
                active_streaming -= 1

        async def run_agent(request: AgentRequest) -> dict:
            nonlocal observed_before_release
            if request.role == 'worker' and 'step_id' in request.metadata:
                sid = request.metadata['step_id']
                if sid == 6:
                    await cap_reached.wait()
                    observed_before_release = max_active_streaming
                    release_streaming.set()
                rel = f'src/m{sid}.py'
                (repo / rel).write_text(
                    f'def fn{sid}():\n    return {sid + 10}\n', encoding='utf-8'
                )
                return {
                    'status': 'done',
                    'handback': f'updated m{sid}',
                    'changed_files': [rel],
                    'checks': [],
                }
            paths = _read_group_paths_from_prompt(request)
            acceptance = []
            if request.prompt_path and Path(request.prompt_path).is_file():
                if '`A1`' in Path(request.prompt_path).read_text(encoding='utf-8'):
                    acceptance.append(
                        {
                            'id': 'A1',
                            'status': 'met, untested',
                            'method': 'manual',
                            'source': 'src/m6.py:1',
                        }
                    )
            return {
                'group': request.metadata['group'],
                'read': paths,
                'findings': [],
                'acceptance': acceptance,
                'dispatch_seconds': 0.1,
            }

        with mock.patch.object(
            orchestrator_mod, 'run_wrapup_loop', side_effect=wrapped_wrapup
        ):
            outcome = await run_plan_do_loop(
                str(plan_path),
                str(state_root),
                run_agent,
                run_dir=str(self.root / 'stream_cap_run'),
                repo=str(repo),
                max_parallel=5,
                no_commit=True,
                streaming_review=True,
            )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(len(outcome['streaming_reviews']), 5)
        self.assertEqual(observed_before_release, 4)
        self.assertLessEqual(max_active_streaming, 4)

    async def test_plan_do_fixes_streaming_review_findings(self) -> None:
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']
        fix_dispatches = []

        async def run_agent(request: AgentRequest) -> dict:
            if request.role == 'worker' and 'step_id' in request.metadata:
                step_id = request.metadata['step_id']
                if step_id == 1:
                    (repo / 'src' / 'a.py').write_text(
                        'def alpha():\n    return 10\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'updated alpha to 10',
                        'changed_files': ['src/a.py'],
                        'checks': [],
                    }
                if step_id == 2:
                    (repo / 'src' / 'b.py').write_text(
                        'def beta():\n    return 20\n', encoding='utf-8'
                    )
                    return {
                        'status': 'done',
                        'handback': 'updated beta to 20',
                        'changed_files': ['src/b.py'],
                        'checks': [],
                    }
                (repo / 'src' / 'a.py').write_text(
                    'def alpha():\n    return 11\n', encoding='utf-8'
                )
                return {
                    'status': 'done',
                    'handback': 'updated alpha to 11',
                    'changed_files': ['src/a.py'],
                    'checks': [],
                }

            if request.role == 'worker' and 'batch_id' in request.metadata:
                fix_dispatches.append(request)
                (repo / 'src' / 'b.py').write_text(
                    'def beta():\n    return 21\n', encoding='utf-8'
                )
                return {
                    'status': 'done',
                    'changed_files': ['src/b.py'],
                    'dispositions': [
                        {
                            'id': 'F1',
                            'root_cause': 'wrong beta constant',
                            'classification': 'semantic',
                            'disposition': 'fixed',
                        }
                    ],
                    'dispatch_seconds': 0.1,
                    'tool_calls': 2,
                }

            paths = _read_group_paths_from_prompt(request)
            findings = []
            if request.metadata.get('review_worktree'):
                findings.append(
                    {
                        'id': 'F1',
                        'severity': 'Major',
                        'file': 'src/b.py',
                        'line': 2,
                        'summary': 'beta returns 20 instead of 21',
                        'root_cause': 'wrong beta constant',
                        'standard': 'code-design.md Architecture',
                    }
                )
            acceptance = []
            if request.prompt_path and Path(request.prompt_path).is_file():
                if '`A1`' in Path(request.prompt_path).read_text(encoding='utf-8'):
                    acceptance.append(
                        {
                            'id': 'A1',
                            'status': 'proven by test',
                            'method': 'test-inspection',
                            'source': 'tests/test_ab.py:5',
                        }
                    )
            return {
                'group': request.metadata['group'],
                'read': paths,
                'findings': findings,
                'acceptance': acceptance,
                'dispatch_seconds': 0.1,
            }

        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(self.root / 'stream-fix-run'),
            repo=str(repo),
            no_commit=True,
            streaming_review=True,
            fix_streaming_findings=True,
        )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(len(outcome['streaming_reviews']), 1)
        sr = outcome['streaming_reviews'][0]
        self.assertEqual(sr['status'], 'findings_found')
        self.assertFalse(sr['fix_summary']['blocked'])
        self.assertEqual(sr['fix_summary']['changed_files'], ['src/b.py'])
        self.assertEqual(len(fix_dispatches), 1)
        stream_dispositions = json.loads(
            (Path(sr['run_dir']) / 'dispositions.json').read_text(encoding='utf-8')
        )
        self.assertEqual(stream_dispositions['findings'][0]['disposition'], 'fixed')
        self.assertEqual(
            (repo / 'src' / 'b.py').read_text(encoding='utf-8'),
            'def beta():\n    return 21\n',
        )

    async def test_reviewer_file_fallback_reads_only_fresh_engine_result_path(
        self,
    ) -> None:
        cases = (
            ('stale_engine_file', False),
            ('fresh_engine_file', True),
        )
        for name, agent_writes in cases:
            with self.subTest(name=name):
                run_dir = self.root / name
                run_dir.mkdir()
                engine_path = run_dir / 'round-1-g1-retry-2-result.json'
                engine_path.write_text(
                    json.dumps({'group': 'g1', 'read': [], 'findings': ['stale']}),
                    encoding='utf-8',
                )
                fresh = {'group': 'g1', 'read': ['src/a.py'], 'findings': []}
                requests = []

                async def run_agent(request: AgentRequest) -> str:
                    requests.append(request)
                    if agent_writes:
                        Path(request.metadata['result_path']).write_text(
                            json.dumps(fresh), encoding='utf-8'
                        )
                    return 'result written to the result path'

                dispatch = orchestrator_mod._dispatch_reviewer_wave(
                    str(run_dir),
                    1,
                    [{'group': 'g1', 'result_path': str(engine_path)}],
                    1,
                    run_agent,
                    None,
                    'self',
                    merge=True,
                    submit_result=False,
                )
                if not agent_writes:
                    with self.assertRaises(orchestrator_mod.OrchestratorError):
                        await dispatch
                    continue
                results = await dispatch
                self.assertEqual(requests[0].metadata['result_path'], str(engine_path))
                self.assertEqual(results[0]['read'], ['src/a.py'])

    async def test_plan_do_surfaces_streaming_review_errors(self) -> None:
        env = _create_base_repo(self.root, with_plan=True)
        repo: Path = env['repo']
        step_values = {
            1: ('a', 'alpha', 10),
            2: ('b', 'beta', 20),
            3: ('a', 'alpha', 11),
        }
        logs = []

        async def run_agent(request: AgentRequest):
            if 'step_id' in request.metadata:
                module, fn, value = step_values[request.metadata['step_id']]
                (repo / 'src' / f'{module}.py').write_text(
                    f'def {fn}():\n    return {value}\n', encoding='utf-8'
                )
                return {
                    'status': 'done',
                    'handback': f'updated {fn}',
                    'changed_files': [f'src/{module}.py'],
                    'checks': [],
                }
            if request.metadata.get('review_worktree'):
                return 'streaming reviewer crashed'
            acceptance = []
            if request.prompt_path and '`A1`' in Path(request.prompt_path).read_text(
                encoding='utf-8'
            ):
                acceptance.append(
                    {
                        'id': 'A1',
                        'status': 'proven by test',
                        'method': 'test-inspection',
                        'source': 'tests/test_ab.py:5',
                    }
                )
            return {
                'group': request.metadata['group'],
                'read': _read_group_paths_from_prompt(request),
                'findings': [],
                'acceptance': acceptance,
                'dispatch_seconds': 0.1,
            }

        outcome = await run_plan_do_loop(
            str(env['plan']),
            str(env['state_root']),
            run_agent,
            run_dir=str(self.root / 'stream-error-run'),
            repo=str(repo),
            no_commit=True,
            streaming_review=True,
            log=logs.append,
        )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(len(outcome['streaming_errors']), 1)
        self.assertEqual(outcome['streaming_errors'][0]['status'], 'error')
        self.assertTrue(
            any(entry.startswith('Streaming review step-') for entry in logs), logs
        )

    async def test_wrapup_gate_approval_callbacks(self) -> None:
        for approved in (False, True):
            with self.subTest(approved=approved):
                case_root = self.root / f'gate_{approved}'
                case_root.mkdir()
                env = _create_base_repo(case_root, with_plan=False)
                repo: Path = env['repo']
                (repo / 'src' / 'a.py').write_text(
                    'def alpha():\n    return 0\n', encoding='utf-8'
                )
                gate_payloads = []
                reviewer_rounds = []
                worker_calls = []

                async def on_gate(ingest_out: dict) -> bool:
                    gate_payloads.append(ingest_out)
                    return approved

                async def run_agent(request: AgentRequest) -> dict:
                    if request.role == 'worker':
                        worker_calls.append(request)
                        (repo / 'src' / 'a.py').write_text(
                            'def alpha():\n    return 1\n', encoding='utf-8'
                        )
                        return {
                            'status': 'done',
                            'changed_files': ['src/a.py'],
                            'dispositions': [
                                {
                                    'id': 'F1',
                                    'root_cause': 'wrong constant',
                                    'classification': 'semantic',
                                    'disposition': 'fixed',
                                }
                            ],
                            'dispatch_seconds': 0.1,
                        }
                    paths = _read_group_paths_from_prompt(request)
                    round_num = request.metadata['round']
                    reviewer_rounds.append(round_num)
                    findings = []
                    if round_num == 1 and request.metadata['group'].endswith('core'):
                        findings.append(
                            {
                                'id': 'F1',
                                'severity': 'Major',
                                'file': 'src/a.py',
                                'line': 2,
                                'summary': 'alpha returns 0',
                                'root_cause': 'wrong constant',
                                'standard': 'code-design.md Architecture',
                            }
                        )
                    return {
                        'group': request.metadata['group'],
                        'read': paths,
                        'findings': findings,
                        'acceptance': [],
                        'dispatch_seconds': 0.1,
                    }

                outcome = await run_wrapup_loop(
                    str(repo),
                    run_agent,
                    run_dir=str(case_root / 'run'),
                    scope=['src/a.py'],
                    gate=True,
                    lenses=True,
                    no_commit=True,
                    auto_checks=False,
                    async_checks=False,
                    on_gate_approval=on_gate,
                )

                self.assertEqual(len(gate_payloads), 1)
                self.assertEqual(gate_payloads[0]['findings'][0]['id'], 'F1')
                if not approved:
                    self.assertEqual(outcome['status'], 'blocked')
                    self.assertEqual(outcome['reason'], 'ask_gate_approval')
                    self.assertEqual(reviewer_rounds, [1, 1])
                    self.assertEqual(worker_calls, [])
                    self.assertIn('return 0', (repo / 'src' / 'a.py').read_text())
                else:
                    self.assertEqual(outcome['status'], 'ready', outcome)
                    self.assertEqual(
                        [(r['round'], r['action']) for r in outcome['rounds']],
                        [(1, 'ask_gate_approval'), (2, 'checks_and_ready')],
                    )
                    self.assertIn(2, reviewer_rounds)
                    self.assertEqual(len(worker_calls), 1)
                    self.assertIn('`F1`', worker_calls[0].prompt)
                    self.assertIn('return 1', (repo / 'src' / 'a.py').read_text())
                    dispositions = json.loads(
                        (case_root / 'run' / 'dispositions.json').read_text()
                    )
                    self.assertEqual(
                        dispositions['findings'][0]['disposition'], 'fixed'
                    )

    def _write_active_worktree_state(self) -> Path:
        run_dir = self.root / 'run'
        run_dir.mkdir()
        (run_dir / 'flow-state.json').write_text(
            json.dumps({'review_worktree': {'active': True}}), encoding='utf-8'
        )
        return run_dir

    async def test_wrapup_original_error_survives_failed_worktree_cleanup(
        self,
    ) -> None:
        run_dir = self._write_active_worktree_state()
        script_calls = []
        logs = []

        async def fake_run_cli(argv, cwd=None, env_overrides=None):
            return 0, {'run_dir': str(run_dir), 'action': 'bogus'}, '', ''

        async def fake_run_script(script, args, **kwargs):
            script_calls.append(list(args))
            raise orchestrator_mod.OrchestratorError('cleanup failed')

        with (
            mock.patch.object(orchestrator_mod, '_run_cli', fake_run_cli),
            mock.patch.object(orchestrator_mod, '_run_script', fake_run_script),
        ):
            with self.assertRaisesRegex(
                orchestrator_mod.OrchestratorError, "unexpected flow.py action: 'bogus'"
            ):
                await run_wrapup_loop(
                    str(self.root),
                    lambda request: {},
                    run_dir=str(run_dir),
                    log=logs.append,
                )

        self.assertEqual(script_calls, [['cleanup', '--run-dir', str(run_dir)]])
        self.assertEqual(len(logs), 1)
        self.assertIn('Review worktree cleanup failed', logs[0])

    async def test_wrapup_gate_approval_retries_unverified_finding(self) -> None:
        env = _create_base_repo(self.root, with_plan=False)
        repo: Path = env['repo']
        (repo / 'src' / 'a.py').write_text(
            'def alpha():\n    return 0\n', encoding='utf-8'
        )
        run_dir = self.root / 'run'
        reviewer_calls = []
        worker_calls = []

        async def run_agent(request: AgentRequest) -> dict:
            if request.role == 'worker':
                worker_calls.append(request)
                (repo / 'src' / 'a.py').write_text(
                    'def alpha():\n    return 1\n', encoding='utf-8'
                )
                return {
                    'status': 'done',
                    'changed_files': ['src/a.py'],
                    'dispositions': [
                        {
                            'id': 'F1',
                            'root_cause': 'wrong constant',
                            'classification': 'semantic',
                            'disposition': 'fixed',
                        }
                    ],
                    'dispatch_seconds': 0.1,
                }
            reviewer_calls.append(request)
            line = 99 if len(reviewer_calls) == 1 else 2
            return {
                'group': request.metadata['group'],
                'read': _read_group_paths_from_prompt(request),
                'findings': [
                    {
                        'id': 'F1',
                        'severity': 'Minor',
                        'file': 'src/a.py',
                        'line': line,
                        'summary': 'alpha returns 0',
                        'root_cause': 'wrong constant',
                        'standard': 'code-style.md Naming',
                    }
                ],
                'acceptance': [],
                'dispatch_seconds': 0.1,
                'agent_id': 'rev-gate-1',
            }

        outcome = await run_wrapup_loop(
            str(repo),
            run_agent,
            run_dir=str(run_dir),
            scope=['src/a.py'],
            gate=True,
            no_commit=True,
            auto_checks=False,
            async_checks=False,
            on_gate_approval=lambda _: True,
        )

        self.assertEqual(outcome['status'], 'ready', outcome)
        self.assertEqual(len(reviewer_calls), 2)
        self.assertEqual(reviewer_calls[1].dispatch_mode, 'resume')
        self.assertEqual(reviewer_calls[1].resume_agent_id, 'rev-gate-1')
        self.assertEqual(len(worker_calls), 1)
        self.assertIn('return 1', (repo / 'src' / 'a.py').read_text())


if __name__ == '__main__':
    unittest.main()
