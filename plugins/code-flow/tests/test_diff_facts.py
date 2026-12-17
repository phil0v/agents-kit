import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS_DIR))

from _flow.diff_facts import extract_diff_facts, render_diff_facts_markdown  # noqa: E402
from _flow.prompts import render_dispatch_prompt  # noqa: E402


class DiffFactsTests(unittest.TestCase):
    def _git(self, *args):
        return subprocess.run(
            ['git', '-C', str(self.repo), *args],
            check=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        for git_args in (
            ('init', '-q'),
            ('config', 'user.name', 'Diff Facts Test'),
            ('config', 'user.email', 'diff@example.test'),
        ):
            self._git(*git_args)

    def _commit_file(self, rel_path, content):
        target = self.repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
        self._git('add', rel_path)
        self._git('commit', '-qm', f'add {rel_path}')

    def test_empty_diff_returns_empty_facts_and_markdown(self):
        facts = extract_diff_facts('')
        self.assertEqual(
            facts,
            {
                'removed_symbols': [],
                'changed_definitions': [],
                'residual_references': {},
            },
        )
        self.assertEqual(render_diff_facts_markdown(facts), '')

    def test_extracts_added_removed_moved_and_excludes_vendor_dirs(self):
        diff_text = '\n'.join(
            [
                'diff --git a/src/mod.py b/src/mod.py',
                '--- a/src/mod.py',
                '+++ b/src/mod.py',
                '@@ -1,6 +1,6 @@',
                '-def removed_fn():',
                '-    return 1',
                '-def moved_fn():',
                '-    return 2',
                '+def added_fn():',
                '+    return 3',
                'diff --git a/src/other.py b/src/other.py',
                '--- a/src/other.py',
                '+++ b/src/other.py',
                '@@ -1,2 +1,4 @@',
                '+def moved_fn():',
                '+    return 2',
                'diff --git a/node_modules/pkg/index.js b/node_modules/pkg/index.js',
                '--- a/node_modules/pkg/index.js',
                '+++ b/node_modules/pkg/index.js',
                '@@ -1 +1 @@',
                '-function ignoredRemoved() {}',
                '+function ignoredAdded() {}',
            ]
        )
        facts = extract_diff_facts(diff_text)
        self.assertEqual(
            facts['removed_symbols'],
            [{'symbol': 'removed_fn', 'files': ['src/mod.py']}],
        )
        self.assertEqual(
            facts['changed_definitions'],
            [
                {'symbol': 'added_fn', 'path': 'src/mod.py'},
                {'symbol': 'moved_fn', 'path': 'src/other.py'},
            ],
        )
        self.assertEqual(facts['residual_references'], {})

    def test_finds_residual_git_grep_refs_and_skips_excluded_dirs(self):
        self._commit_file(
            'src/caller.py',
            'from src.mod import legacy_helper\n\nresult = legacy_helper()\n',
        )
        self._commit_file(
            'node_modules/pkg/ref.js',
            'legacy_helper();\n',
        )
        diff_text = '\n'.join(
            [
                'diff --git a/src/mod.py b/src/mod.py',
                '--- a/src/mod.py',
                '+++ b/src/mod.py',
                '@@ -1,2 +0,0 @@',
                '-def legacy_helper():',
                '-    return 42',
            ]
        )
        facts = extract_diff_facts(diff_text, repo_root=self.repo)
        self.assertEqual(
            facts['removed_symbols'],
            [{'symbol': 'legacy_helper', 'files': ['src/mod.py']}],
        )
        refs = facts['residual_references'].get('legacy_helper') or []
        self.assertEqual([r['path'] for r in refs], ['src/caller.py', 'src/caller.py'])
        self.assertEqual([r['line'] for r in refs], ['1', '3'])

        markdown = render_diff_facts_markdown(facts)
        self.assertIn('## Diff facts', markdown)
        self.assertIn('`legacy_helper` (src/mod.py)', markdown)
        self.assertIn('`src/caller.py:1`', markdown)

    def test_render_dispatch_prompt_includes_diff_facts_section(self):
        self._commit_file('src/caller.py', 'val = dead_symbol()\n')
        diff_path = self.root / 'round-1-g1-diff.patch'
        diff_path.write_text(
            '\n'.join(
                [
                    'diff --git a/src/mod.py b/src/mod.py',
                    '--- a/src/mod.py',
                    '+++ b/src/mod.py',
                    '@@ -1,2 +1,2 @@',
                    '-def dead_symbol():',
                    '+def live_symbol():',
                    '     return 1',
                ]
            )
            + '\n',
            encoding='utf-8',
        )
        packet_path = self.root / 'packet.json'
        disp_path = self.root / 'dispositions.json'
        disp_path.write_text(json.dumps({'findings': []}), encoding='utf-8')
        packet = {
            'round': 1,
            'group_id': 'g1',
            'round_kind': 'initial-correctness',
            'mode': 'fast-path',
            'role_profile': {
                'name': 'reviewer',
                'model': 'sonnet',
                'effort': 'high',
                'role_source': {'path': '/tmp/reviewer.toml', 'sha256': 'a' * 64},
            },
            'assigned_paths': ['src/mod.py'],
            'scoped_untracked': [],
            'constraints': [],
            'acceptance': [],
            'dispositions_path': str(disp_path),
            'dispositions_sha256': 'b' * 64,
            'diff_artifact': {
                'path': str(diff_path),
                'sha256': 'c' * 64,
                'lines': 7,
            },
            'include_style_section': False,
        }
        packet_path.write_text(json.dumps(packet), encoding='utf-8')
        prompt = render_dispatch_prompt(
            packet,
            str(packet_path),
            'd' * 64,
            str(self.repo),
            ['python3', 'role-profile.py'],
            str(self.root / 'result.json'),
        )
        self.assertIn('## Diff facts', prompt)
        self.assertIn('`dead_symbol` (src/mod.py)', prompt)
        self.assertIn('`src/caller.py:1`', prompt)
        self.assertIn('`live_symbol` (`src/mod.py`)', prompt)


if __name__ == '__main__':
    unittest.main()
