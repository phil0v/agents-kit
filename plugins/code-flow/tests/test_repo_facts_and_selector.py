import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT

REPO_FACTS_SCRIPT = ROOT / 'scripts' / 'repo-facts.py'
TEST_SELECTOR_SCRIPT = ROOT / 'scripts' / 'test-selector.py'


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _run(script, args, env=None):
    merged = os.environ.copy()
    merged['AGENTS_METRICS'] = 'off'
    if env:
        merged.update(env)
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged,
        timeout=30,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, payload, proc.stderr


class RepoFactsAndSelectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.name', 'Repo Facts Test')
        _git(self.repo, 'config', 'user.email', 'repofacts@example.test')
        (self.repo / 'AGENTS.md').write_text(
            '# Repo\n\n'
            '## Checks\n\n'
            '- .: python3 -m unittest discover -s tests -v\n\n'
            '## Generated paths\n\n'
            '- `dist/*.min.js`\n',
            encoding='utf-8',
        )
        (self.repo / 'Makefile').write_text(
            'links:\n\t@echo links\nsync:\n\t@echo sync\ntest-package:\n\t@echo pkg\n',
            encoding='utf-8',
        )
        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'alpha.py').write_text('x = 1\n', encoding='utf-8')
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests' / 'test_alpha.py').write_text('pass\n', encoding='utf-8')
        (self.repo / 'roles').mkdir()
        (self.repo / 'roles' / 'worker.toml').write_text(
            'name = "worker"\n', encoding='utf-8'
        )
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'init')
        self.cache_env = {'AGENTS_REPO_FACTS_DIR': str(self.root / 'facts-cache')}

    def test_repo_facts_discovers_caches_and_invalidates_on_agents_change(self):
        c1, facts1, e1 = _run(
            REPO_FACTS_SCRIPT, ['--repo', str(self.repo)], env=self.cache_env
        )
        self.assertEqual(c1, 0, (facts1, e1))
        self.assertFalse(facts1['cached'])
        self.assertTrue(facts1['has_make_links'])
        self.assertTrue(facts1['has_make_sync'])
        self.assertEqual(facts1['generated_paths'], ['dist/*.min.js'])
        self.assertEqual(
            facts1['declared_checks'][0]['command'],
            'python3 -m unittest discover -s tests -v',
        )

        c2, facts2, e2 = _run(
            REPO_FACTS_SCRIPT, ['--repo', str(self.repo)], env=self.cache_env
        )
        self.assertEqual(c2, 0, (facts2, e2))
        self.assertTrue(facts2['cached'])

        (self.repo / 'AGENTS.md').write_text('# Repo\n\nUpdated.\n', encoding='utf-8')
        c3, facts3, e3 = _run(
            REPO_FACTS_SCRIPT, ['--repo', str(self.repo)], env=self.cache_env
        )
        self.assertEqual(c3, 0, (facts3, e3))
        self.assertFalse(facts3['cached'])
        self.assertEqual(facts3['declared_checks'], [])

    def test_test_selector_maps_python_docs_and_generator_sources(self):
        c1, sel_py, e1 = _run(
            TEST_SELECTOR_SCRIPT,
            ['--repo', str(self.repo), 'src/alpha.py'],
            env=self.cache_env,
        )
        self.assertEqual(c1, 0, (sel_py, e1))
        self.assertFalse(sel_py['docs_only'])
        self.assertFalse(sel_py['sync_required'])
        self.assertEqual(len(sel_py['checks']), 1)
        self.assertEqual(sel_py['checks'][0][-2:], ['tests/test_alpha.py', '-v'])

        c2, sel_docs, e2 = _run(
            TEST_SELECTOR_SCRIPT,
            ['--repo', str(self.repo), 'AGENTS.md'],
            env=self.cache_env,
        )
        self.assertEqual(c2, 0, (sel_docs, e2))
        self.assertTrue(sel_docs['docs_only'])
        self.assertEqual(sel_docs['checks'], [['make', 'links']])

        c3, sel_sync, e3 = _run(
            TEST_SELECTOR_SCRIPT,
            ['--repo', str(self.repo), 'roles/worker.toml'],
            env=self.cache_env,
        )
        self.assertEqual(c3, 0, (sel_sync, e3))
        self.assertTrue(sel_sync['sync_required'])
        self.assertEqual(sel_sync['sync_argv'], ['make', 'sync'])

    def test_test_selector_root_fallback_or_uncovered_for_paths_without_tests(self):
        (self.repo / 'tools').mkdir()
        (self.repo / 'tools' / 'agents-kit.py').write_text('x = 1\n', encoding='utf-8')
        paths = ['roles/worker.toml', 'tools/agents-kit.py']
        cases = (
            ('without-test-root', '', [], paths),
            (
                'with-test-root',
                'test-root:\n\t@echo root\n',
                [['make', 'test-root']],
                [],
            ),
        )
        for name, extra_target, expected_checks, expected_uncovered in cases:
            with self.subTest(case=name):
                makefile = self.repo / 'Makefile'
                makefile.write_text(
                    'links:\n\t@echo links\nsync:\n\t@echo sync\n' + extra_target,
                    encoding='utf-8',
                )

                code, selection, stderr = _run(
                    TEST_SELECTOR_SCRIPT,
                    ['--repo', str(self.repo), *paths],
                    env=self.cache_env,
                )

                self.assertEqual(code, 0, (selection, stderr))
                self.assertEqual(selection['checks'], expected_checks)
                self.assertEqual(selection['uncovered_paths'], expected_uncovered)


if __name__ == '__main__':
    unittest.main()
