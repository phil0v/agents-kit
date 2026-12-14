import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _manifest_fixtures import (
    SYNC_MANIFESTS_SCRIPT as SCRIPT,
    copy_manifest_tree,
    snapshot_tree,
)
from _support import REPOSITORY as ROOT


def _run_sync(args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )


class SyncManifestsTests(unittest.TestCase):
    def test_committed_manifests_pass_sync_check(self):
        proc = _run_sync(['--check'])
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_check_detects_drift_and_missing_files_and_sync_restores_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            copy_manifest_tree(fixture)

            clean = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(clean.returncode, 0, clean.stderr)

            root_package = fixture / 'package.json'
            marketplace_file = fixture / '.claude-plugin' / 'marketplace.json'
            root_package.write_text('{}\n', encoding='utf-8')
            marketplace_file.write_text('{}\n', encoding='utf-8')
            codex_manifest = (
                fixture / 'plugins' / 'code-flow' / '.codex-plugin' / 'plugin.json'
            )
            codex_manifest.unlink()
            unlisted_plugin = fixture / 'plugins' / 'code-flow' / 'plugin.json'
            unlisted_plugin.write_text('{}\n', encoding='utf-8')
            before_check = snapshot_tree(fixture)

            drifted = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(drifted.returncode, 1)
            self.assertIn('package.json', drifted.stderr)
            self.assertIn('marketplace.json', drifted.stderr)
            self.assertIn('code-flow/.codex-plugin/plugin.json', drifted.stderr)
            self.assertIn('code-flow/plugin.json', drifted.stderr)
            self.assertEqual(root_package.read_bytes(), b'{}\n')
            self.assertEqual(marketplace_file.read_bytes(), b'{}\n')
            self.assertFalse(codex_manifest.exists())
            self.assertEqual(unlisted_plugin.read_bytes(), b'{}\n')
            self.assertEqual(snapshot_tree(fixture), before_check)

            restored = _run_sync(['--root', str(fixture)])
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertFalse(unlisted_plugin.exists())
            self.assertTrue(codex_manifest.is_file())

            after = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(after.returncode, 0, after.stderr)

    def test_invalid_utf8_generated_file_reports_stale_and_is_regenerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            copy_manifest_tree(fixture)
            target = fixture / 'package.json'
            corrupt = b'\xff\xfe\x00'
            target.write_bytes(corrupt)

            drifted = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(drifted.returncode, 1, drifted.stderr)
            self.assertIn('package.json', drifted.stderr)
            self.assertEqual(target.read_bytes(), corrupt)

            restored = _run_sync(['--root', str(fixture)])
            self.assertEqual(restored.returncode, 0, restored.stderr)
            parsed = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(parsed['name'], '@phil0v/agents-kit')

            clean = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(clean.returncode, 0, clean.stderr)

    def test_sync_renders_target_schemas_and_removes_unlisted_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            (fixture / 'manifest.toml').write_text(
                'name = "@acme/kit"\n'
                'version = "1.2.3"\n'
                'owner = "acme"\n'
                'description = "Root kit"\n'
                'license = "MIT"\n'
                '\n'
                '[marketplace]\n'
                'name = "acme"\n'
                'description = "Acme marketplace"\n'
                'plugins = ["alpha", "beta"]\n'
                '\n'
                '[dependencies]\n'
                'pi-subagents = "^1.0.0"\n'
                '\n'
                '[pi]\n'
                'skills = ["./skills/*"]\n'
                '\n'
                '[pi-subagents]\n'
                'agents = ["./plugins/alpha/agents"]\n',
                encoding='utf-8',
            )
            alpha = fixture / 'plugins' / 'alpha'
            alpha.mkdir(parents=True)
            (alpha / 'manifest.toml').write_text(
                'name = "alpha"\n'
                'version = "1.2.3"\n'
                'description = "Alpha plugin"\n'
                'license = "MIT"\n'
                'targets = ["claude", "codex", "antigravity", "plugin", "pi"]\n'
                '\n'
                '[dependencies]\n'
                'pi-subagents = "^1.0.0"\n'
                '\n'
                '[peer_dependencies]\n'
                'pi-core = "*"\n'
                '\n'
                '[claude]\n'
                'hooks = "./hooks/claude.json"\n'
                '\n'
                '[codex]\n'
                'hooks = "./hooks/codex.json"\n'
                '\n'
                '[antigravity]\n'
                'hooks = "./hooks/antigravity.json"\n'
                '\n'
                '[plugin]\n'
                'skills = "./skills/"\n'
                '\n'
                '[pi]\n'
                'extensions = ["./ext.ts"]\n'
                '\n'
                '[pi-subagents]\n'
                'agents = ["./harnesses/pi"]\n',
                encoding='utf-8',
            )
            beta = fixture / 'plugins' / 'beta'
            beta.mkdir(parents=True)
            (beta / 'manifest.toml').write_text(
                'name = "beta"\n'
                'version = "1.2.3"\n'
                'description = "Beta plugin"\n'
                'license = "MIT"\n'
                'targets = ["plugin"]\n'
                '\n'
                '[dependencies]\n'
                '\n'
                '[peer_dependencies]\n',
                encoding='utf-8',
            )
            unlisted = beta / 'package.json'
            unlisted.write_text('{}\n', encoding='utf-8')

            synced = _run_sync(['--root', str(fixture)])
            self.assertEqual(synced.returncode, 0, synced.stderr)
            self.assertFalse(unlisted.exists())

            root_pkg = json.loads(
                (fixture / 'package.json').read_text(encoding='utf-8')
            )
            self.assertEqual(
                root_pkg,
                {
                    'name': '@acme/kit',
                    'version': '1.2.3',
                    'description': 'Root kit',
                    'license': 'MIT',
                    'dependencies': {'pi-subagents': '^1.0.0'},
                    'pi': {'skills': ['./skills/*']},
                    'pi-subagents': {'agents': ['./plugins/alpha/agents']},
                },
            )

            marketplace = json.loads(
                (fixture / '.claude-plugin' / 'marketplace.json').read_text(
                    encoding='utf-8'
                )
            )
            self.assertEqual(
                marketplace,
                {
                    'name': 'acme',
                    'owner': {'name': 'acme'},
                    'description': 'Acme marketplace',
                    'plugins': [
                        {
                            'name': 'alpha',
                            'source': './plugins/alpha',
                            'description': 'Alpha plugin',
                            'version': '1.2.3',
                            'license': 'MIT',
                        },
                        {
                            'name': 'beta',
                            'source': './plugins/beta',
                            'description': 'Beta plugin',
                            'version': '1.2.3',
                            'license': 'MIT',
                        },
                    ],
                },
            )

            claude = json.loads(
                (alpha / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')
            )
            self.assertEqual(
                claude,
                {
                    'name': 'alpha',
                    'version': '1.2.3',
                    'author': {'name': 'acme'},
                    'description': 'Alpha plugin',
                    'hooks': './hooks/claude.json',
                },
            )

            codex = json.loads(
                (alpha / '.codex-plugin' / 'plugin.json').read_text(encoding='utf-8')
            )
            self.assertEqual(
                codex,
                {
                    'name': 'alpha',
                    'version': '1.2.3',
                    'description': 'Alpha plugin',
                    'hooks': './hooks/codex.json',
                },
            )

            antigravity = json.loads(
                (alpha / '.antigravity-plugin' / 'plugin.json').read_text(
                    encoding='utf-8'
                )
            )
            self.assertEqual(
                antigravity,
                {
                    'name': 'alpha',
                    'version': '1.2.3',
                    'author': {'name': 'acme'},
                    'description': 'Alpha plugin',
                    'hooks': './hooks/antigravity.json',
                },
            )

            plugin_manifest = json.loads(
                (alpha / 'plugin.json').read_text(encoding='utf-8')
            )
            self.assertEqual(
                plugin_manifest,
                {
                    '$schema': 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json',
                    'name': 'alpha',
                    'version': '1.2.3',
                    'description': 'Alpha plugin',
                    'skills': './skills/',
                },
            )

            pi_pkg = json.loads((alpha / 'package.json').read_text(encoding='utf-8'))
            self.assertEqual(
                pi_pkg,
                {
                    'name': '@acme/alpha',
                    'version': '1.2.3',
                    'description': 'Alpha plugin',
                    'dependencies': {'pi-subagents': '^1.0.0'},
                    'peerDependencies': {'pi-core': '*'},
                    'pi': {'extensions': ['./ext.ts']},
                    'pi-subagents': {'agents': ['./harnesses/pi']},
                },
            )

            clean = _run_sync(['--check', '--root', str(fixture)])
            self.assertEqual(clean.returncode, 0, clean.stderr)

    def test_table_form_owner_propagates_to_marketplace_and_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            (fixture / 'manifest.toml').write_text(
                'name = "@acme/kit"\n'
                'version = "1.0.0"\n'
                'description = "Root kit"\n'
                'license = "MIT"\n'
                '\n'
                '[owner]\n'
                'name = "acme"\n'
                'email = "ops@acme.test"\n'
                '\n'
                '[marketplace]\n'
                'name = "acme"\n'
                'description = "Acme marketplace"\n'
                'plugins = ["alpha"]\n',
                encoding='utf-8',
            )
            alpha = fixture / 'plugins' / 'alpha'
            alpha.mkdir(parents=True)
            (alpha / 'manifest.toml').write_text(
                'name = "alpha"\n'
                'version = "1.0.0"\n'
                'description = "Alpha plugin"\n'
                'license = "MIT"\n'
                'targets = ["claude", "antigravity", "pi"]\n',
                encoding='utf-8',
            )

            synced = _run_sync(['--root', str(fixture)])
            self.assertEqual(synced.returncode, 0, synced.stderr)

            expected_owner = {'name': 'acme', 'email': 'ops@acme.test'}
            marketplace = json.loads(
                (fixture / '.claude-plugin' / 'marketplace.json').read_text(
                    encoding='utf-8'
                )
            )
            claude = json.loads(
                (alpha / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')
            )
            antigravity = json.loads(
                (alpha / '.antigravity-plugin' / 'plugin.json').read_text(
                    encoding='utf-8'
                )
            )
            pi_pkg = json.loads((alpha / 'package.json').read_text(encoding='utf-8'))
            self.assertEqual(marketplace['owner'], expected_owner)
            self.assertEqual(claude['author'], expected_owner)
            self.assertEqual(antigravity['author'], expected_owner)
            self.assertEqual(pi_pkg['name'], '@acme/alpha')

    def test_missing_or_invalid_manifest_fails_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            missing = _run_sync(['--root', str(fixture)])
            self.assertEqual(missing.returncode, 2)
            self.assertIn('missing manifest', missing.stderr)

            copy_manifest_tree(fixture)
            sentinel = fixture / 'package.json'
            sentinel.write_text('{"keep": true}\n', encoding='utf-8')
            root_manifest = fixture / 'manifest.toml'
            usage_manifest = fixture / 'plugins' / 'usage-metrics' / 'manifest.toml'

            cases = [
                (
                    'invalid_toml',
                    fixture / 'plugins' / 'code-flow' / 'manifest.toml',
                    'name = [broken\n',
                    'invalid TOML',
                ),
                (
                    'unknown_target',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["unknown"]\n',
                    'unsupported targets',
                ),
                (
                    'duplicate_targets',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin", "plugin"]\n',
                    'targets must not repeat',
                ),
                (
                    'name_mismatch',
                    usage_manifest,
                    'name = "other"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\n',
                    'does not match directory',
                ),
                (
                    'missing_package_required_field',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\ntargets = ["plugin"]\n',
                    'license must be a non-empty string',
                ),
                (
                    'canonical_key_override_version',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["claude"]\n\n[claude]\nversion = "9.9.9"\n',
                    f'{usage_manifest}: [claude] must not override canonical keys: version',
                ),
                (
                    'canonical_key_override_schema',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\n\n[plugin]\n"$schema" = "https://example.test/schema.json"\n',
                    f'{usage_manifest}: [plugin] must not override canonical keys: $schema',
                ),
                (
                    'unlisted_non_empty_target_table',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\n\n[codex]\nhooks = "./hooks/codex.json"\n',
                    f'{usage_manifest}: [codex] table is not listed in targets',
                ),
                (
                    'unlisted_non_empty_pi_dependencies',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\n\n[dependencies]\npi-subagents = "^1.0.0"\n',
                    f'{usage_manifest}: [dependencies] table requires "pi" in targets',
                ),
                (
                    'unknown_package_top_level_key',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\n\n[peerDependencies]\npi-core = "*"\n',
                    f'{usage_manifest}: unknown keys: peerDependencies',
                ),
                (
                    'unknown_root_top_level_key',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\nextra = "unexpected"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\n',
                    'manifest.toml: unknown keys: extra',
                ),
                (
                    'unknown_marketplace_key',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\nextra = "unexpected"\n',
                    'manifest.toml [marketplace]: unknown keys: extra',
                ),
                (
                    'unknown_marketplace_plugin',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["missing-plugin"]\n',
                    'unknown plugin',
                ),
                (
                    'duplicate_marketplace_plugin',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow", "code-flow"]\n',
                    'plugins must not repeat',
                ),
                (
                    'missing_marketplace_table',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n',
                    'missing [marketplace] table',
                ),
                (
                    'marketplace_non_table',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\nmarketplace = "acme"\n',
                    'marketplace must be a table',
                ),
                (
                    'optional_dict_non_table',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin"]\ndependencies = "pi-subagents"\n',
                    'dependencies must be a table',
                ),
                (
                    'targets_non_list',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = "plugin"\n',
                    'targets must be a list of non-empty strings',
                ),
                (
                    'targets_empty_list',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = []\n',
                    'targets must not be empty',
                ),
                (
                    'targets_blank_item',
                    usage_manifest,
                    'name = "usage-metrics"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\ntargets = ["plugin", "   "]\n',
                    'targets must be a list of non-empty strings',
                ),
                (
                    'marketplace_plugins_empty_list',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = []\n',
                    'plugins must not be empty',
                ),
                (
                    'marketplace_plugins_blank_item',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow", ""]\n',
                    'plugins must be a list of non-empty strings',
                ),
                (
                    'invalid_owner',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = ""\ndescription = "d"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\n',
                    'owner must be a non-empty string or table with name',
                ),
                (
                    'owner_table_missing_name',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\n\n[owner]\nemail = "ops@acme.test"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\n',
                    'owner must be a non-empty string or table with name',
                ),
                (
                    'owner_table_blank_name',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\ndescription = "d"\nlicense = "MIT"\n\n[owner]\nname = "   "\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\n',
                    'owner must be a non-empty string or table with name',
                ),
                (
                    'missing_root_required_field',
                    root_manifest,
                    'name = "@acme/kit"\nversion = "0.1.2"\nowner = "acme"\nlicense = "MIT"\n\n[marketplace]\nname = "acme"\ndescription = "d"\nplugins = ["code-flow"]\n',
                    'description must be a non-empty string',
                ),
            ]
            for label, target_file, content, expected_err in cases:
                with self.subTest(case=label):
                    original = target_file.read_text(encoding='utf-8')
                    target_file.write_text(content, encoding='utf-8')
                    before = snapshot_tree(fixture)
                    try:
                        proc = _run_sync(['--root', str(fixture)])
                        self.assertEqual(proc.returncode, 2, proc.stderr)
                        self.assertTrue(proc.stderr.strip())
                        self.assertIn(expected_err, proc.stderr)
                        self.assertEqual(snapshot_tree(fixture), before)
                    finally:
                        target_file.write_text(original, encoding='utf-8')

            agy_manifest = fixture / 'plugins' / 'agy-agents' / 'manifest.toml'
            original_agy = agy_manifest.read_text(encoding='utf-8')
            agy_manifest.unlink()
            before_missing_pkg = snapshot_tree(fixture)
            try:
                proc = _run_sync(['--root', str(fixture)])
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn('missing manifest', proc.stderr)
                self.assertIn('agy-agents/manifest.toml', proc.stderr)
                self.assertEqual(snapshot_tree(fixture), before_missing_pkg)
            finally:
                agy_manifest.write_text(original_agy, encoding='utf-8')

            plugins_dir = fixture / 'plugins'
            backup_plugins = fixture / 'plugins.bak'
            for label, create_empty, expected_err in (
                ('missing_plugins_dir', False, 'missing plugins directory'),
                ('empty_plugins_dir', True, 'no package manifests found'),
            ):
                with self.subTest(case=label):
                    shutil.move(plugins_dir, backup_plugins)
                    if create_empty:
                        plugins_dir.mkdir()
                    try:
                        proc = _run_sync(['--root', str(fixture)])
                        self.assertEqual(proc.returncode, 2, proc.stderr)
                        self.assertTrue(proc.stderr.strip())
                        self.assertIn(expected_err, proc.stderr)
                        self.assertEqual(
                            sentinel.read_text(encoding='utf-8'), '{"keep": true}\n'
                        )
                    finally:
                        if plugins_dir.exists():
                            shutil.rmtree(plugins_dir)
                        shutil.move(backup_plugins, plugins_dir)


if __name__ == '__main__':
    unittest.main()
