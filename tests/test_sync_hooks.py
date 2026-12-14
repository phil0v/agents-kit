import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools' / 'sync-hooks.py'


class SyncHooksTests(unittest.TestCase):
    def test_committed_hook_manifests_pass_sync_check(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--check'],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_sync_check_detects_drifted_manifest_and_sync_restores_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugins_copy = Path(tmp) / 'plugins'
            plugins_copy.mkdir()
            for name in ('local-guards', 'code-flow'):
                src = ROOT / 'plugins' / name
                dst = plugins_copy / name
                dst.mkdir()
                shutil.copy2(src / 'hooks.toml', dst / 'hooks.toml')
                shutil.copy2(src / 'hooks.json', dst / 'hooks.json')
                shutil.copytree(src / 'hooks', dst / 'hooks')

            target = plugins_copy / 'local-guards' / 'hooks' / 'claude.json'
            target.write_text('{}\n', encoding='utf-8')

            check_drifted = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    '--check',
                    '--plugins-dir',
                    str(plugins_copy),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(check_drifted.returncode, 1)
            self.assertIn('claude.json', check_drifted.stderr)

            restore = subprocess.run(
                [sys.executable, str(SCRIPT), '--plugins-dir', str(plugins_copy)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(restore.returncode, 0, restore.stderr)

            check_clean = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    '--check',
                    '--plugins-dir',
                    str(plugins_copy),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(check_clean.returncode, 0, check_clean.stderr)


if __name__ == '__main__':
    unittest.main()
