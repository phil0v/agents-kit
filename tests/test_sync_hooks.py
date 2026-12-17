import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from _support import load_script_module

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


class RenderStatusMessageTests(unittest.TestCase):
    SPEC = {
        'plugin': 'sample',
        'groups': [
            {
                'event': 'PreToolUse',
                'matchers': {
                    'claude': 'Bash',
                    'codex': 'Bash',
                    'antigravity': 'run_command',
                },
                'hooks': [
                    {
                        'interpreter': 'python3',
                        'script': 'scripts/guard.py',
                        'timeout': 30,
                    },
                ],
            },
        ],
    }

    def render(self, hook):
        sync_hooks = load_script_module(SCRIPT, 'tests_sync_hooks_module')
        spec = json.loads(json.dumps(self.SPEC))
        spec['groups'][0]['hooks'][0].update(hook)
        return sync_hooks.render_plugin_hooks(spec)

    def test_status_message_reaches_claude_and_codex_but_not_antigravity(self):
        rendered = self.render({'statusMessage': 'sample: shell policy'})
        for name in ('hooks/claude.json', 'hooks/codex.json'):
            manifest = json.loads(rendered[name])
            entry = manifest['hooks']['PreToolUse'][0]['hooks'][0]
            self.assertEqual(entry['statusMessage'], 'sample: shell policy')
        antigravity = json.loads(rendered['hooks.json'])
        entry = antigravity['sample']['PreToolUse'][0]['hooks'][0]
        self.assertNotIn('statusMessage', entry)

    def test_status_message_stays_absent_when_unspecified(self):
        rendered = self.render({})
        for name in rendered:
            manifest = json.loads(rendered[name])
            groups = next(iter(manifest.values()))['PreToolUse']
            for group in groups:
                for entry in group['hooks']:
                    self.assertNotIn('statusMessage', entry)


if __name__ == '__main__':
    unittest.main()
