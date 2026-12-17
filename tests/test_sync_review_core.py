import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import REPOSITORY, load_script_module

SCRIPT = REPOSITORY / 'tools' / 'sync-review-core.py'
CANON = REPOSITORY / 'standards' / 'scope-defaults.json'
FLOW_TARGET = Path('plugins/code-flow/scripts/_flow/scope-defaults.json')
QUALITY_TARGET = Path(
    'plugins/code-quality/skills/code-reviewer/scripts/review-scope-defaults.json'
)


class SyncReviewCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sync_mod = load_script_module(SCRIPT, 'sync_review_core_script')

    def _stage_repo(self, directory):
        repo = Path(directory) / 'repo'
        (repo / 'tools').mkdir(parents=True)
        (repo / 'standards').mkdir(parents=True)
        shutil.copy2(SCRIPT, repo / 'tools' / 'sync-review-core.py')
        shutil.copy2(CANON, repo / 'standards' / 'scope-defaults.json')
        for rel in (FLOW_TARGET, QUALITY_TARGET):
            dest = repo / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPOSITORY / rel, dest)
        return repo

    def test_committed_targets_match_canonical_scope_defaults(self):
        canon = json.loads(CANON.read_text(encoding='utf-8'))
        for rel in (FLOW_TARGET, QUALITY_TARGET):
            with self.subTest(target=str(rel)):
                actual = json.loads((REPOSITORY / rel).read_text(encoding='utf-8'))
                self.assertEqual(actual, canon)
                self.assertEqual(
                    set(actual['grouping']),
                    {
                        'max_group_files',
                        'small_diff_max_group_files',
                        'small_diff_line_threshold',
                        'max_group_lines',
                    },
                )

    def test_check_exits_0_when_clean(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--check'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')
        self.assertEqual(proc.stderr, '')

    def test_check_detects_drifted_and_missing_targets_and_sync_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._stage_repo(tmp)
            script_copy = repo / 'tools' / 'sync-review-core.py'
            flow_copy = repo / FLOW_TARGET
            quality_copy = repo / QUALITY_TARGET

            flow_copy.write_text('{}\n', encoding='utf-8')
            quality_copy.unlink()

            drifted = subprocess.run(
                [sys.executable, str(script_copy), '--check'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
            self.assertEqual(drifted.returncode, 1)
            self.assertEqual(drifted.stdout, '')
            self.assertIn(f'stale review-core file: {FLOW_TARGET}', drifted.stderr)
            self.assertIn(f'stale review-core file: {QUALITY_TARGET}', drifted.stderr)
            self.assertFalse(quality_copy.exists())

            restored = subprocess.run(
                [sys.executable, str(script_copy)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertIn('review-core: synced 2 files', restored.stdout)

            clean = subprocess.run(
                [sys.executable, str(script_copy), '--check'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
            self.assertEqual(clean.returncode, 0, clean.stderr)


if __name__ == '__main__':
    unittest.main()
