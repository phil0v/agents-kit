import json
import unittest
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parents[1]
PLUGINS = REPOSITORY / 'plugins'
ALL_PLUGINS = sorted(path for path in PLUGINS.iterdir() if path.is_dir())
MARKETPLACE_PACKAGES = sorted(
    path for path in ALL_PLUGINS if (path / '.claude-plugin/plugin.json').exists()
)


class PackageManifestsTest(unittest.TestCase):
    def package_manifests(self, package):
        manifests = {}
        for relative in (
            'plugin.json',
            '.claude-plugin/plugin.json',
            'package.json',
            '.codex-plugin/plugin.json',
            '.antigravity-plugin/plugin.json',
        ):
            path = package / relative
            if path.exists():
                manifests[relative] = json.loads(path.read_text(encoding='utf-8'))
        return manifests

    def marketplace_entries(self):
        return {
            entry['name']: entry
            for entry in json.loads(
                (REPOSITORY / '.claude-plugin/marketplace.json').read_text(
                    encoding='utf-8'
                )
            )['plugins']
        }

    def test_every_package_declares_one_identity_across_manifests(self):
        self.assertEqual(
            {path.name for path in ALL_PLUGINS},
            {
                'agy-agents',
                'code-quality',
                'code-flow',
                'local-guards',
                'usage-metrics',
            },
        )
        self.assertEqual(
            {path.name for path in MARKETPLACE_PACKAGES},
            {'code-quality', 'code-flow', 'local-guards', 'usage-metrics'},
        )
        for antigravity_plugin in ('code-flow', 'local-guards'):
            self.assertIn(
                '.antigravity-plugin/plugin.json',
                self.package_manifests(PLUGINS / antigravity_plugin),
            )
        self.assertIn('plugin.json', self.package_manifests(PLUGINS / 'agy-agents'))

        marketplace = self.marketplace_entries()
        for package in ALL_PLUGINS:
            manifests = self.package_manifests(package)
            if package.name in marketplace:
                manifests['marketplace.json'] = marketplace[package.name]
            with self.subTest(package=package.name):
                self.assertTrue(manifests)
                names = {
                    manifest['name'].removeprefix('@phil0v/')
                    for manifest in manifests.values()
                }
                self.assertEqual(names, {package.name})
                descriptions = {
                    manifest.get('description') for manifest in manifests.values()
                }
                self.assertEqual(len(descriptions), 1, descriptions)
                self.assertTrue(all(descriptions))

    def test_every_manifest_carries_one_lockstep_version(self):
        versions = {
            'package.json': json.loads(
                (REPOSITORY / 'package.json').read_text(encoding='utf-8')
            )['version'],
        }
        for name, entry in self.marketplace_entries().items():
            versions[f'.claude-plugin/marketplace.json#{name}'] = entry['version']
        for package in ALL_PLUGINS:
            for relative, manifest in self.package_manifests(package).items():
                versions[f'plugins/{package.name}/{relative}'] = manifest['version']
        self.assertEqual(len(set(versions.values())), 1, versions)

    def test_manifest_component_paths_exist(self):
        for package in ALL_PLUGINS:
            for relative, manifest in self.package_manifests(package).items():
                with self.subTest(package=package.name, manifest=relative):
                    for key in ('agents', 'skills', 'hooks'):
                        value = manifest.get(key)
                        if isinstance(value, str):
                            value = [value]
                        elif not isinstance(value, list):
                            continue
                        for entry in value:
                            self.assertTrue(str(entry).startswith('./'), entry)
                            self.assertTrue((package / entry).exists(), entry)
                    pi = manifest.get('pi', {})
                    for key in ('skills', 'extensions', 'prompts', 'themes'):
                        for entry in pi.get(key) or []:
                            self.assertTrue((package / entry).exists(), entry)
                    for entry in manifest.get('pi-subagents', {}).get('agents', []):
                        self.assertTrue((package / entry).is_dir(), entry)

    def test_pi_runtime_dependencies_are_declared(self):
        code_flow = json.loads(
            (PLUGINS / 'code-flow' / 'package.json').read_text(encoding='utf-8')
        )
        self.assertIn('pi-subagents', code_flow['dependencies'])
        local_guards = json.loads(
            (PLUGINS / 'local-guards' / 'package.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            local_guards['peerDependencies'], {'@earendil-works/pi-coding-agent': '*'}
        )

    def test_claude_marketplace_lists_every_package(self):
        marketplace = json.loads(
            (REPOSITORY / '.claude-plugin/marketplace.json').read_text(encoding='utf-8')
        )
        self.assertEqual(marketplace['name'], 'phil0v')
        entries = marketplace['plugins']
        self.assertEqual(
            {entry['name'] for entry in entries},
            {path.name for path in MARKETPLACE_PACKAGES},
        )
        self.assertNotIn('agy-agents', {entry['name'] for entry in entries})
        for entry in entries:
            with self.subTest(plugin=entry['name']):
                source = entry['source']
                self.assertTrue(source.startswith('./plugins/'), source)
                self.assertTrue((REPOSITORY / source).is_dir(), source)

    def test_pi_root_package_covers_every_skill_directory(self):
        manifest = json.loads((REPOSITORY / 'package.json').read_text(encoding='utf-8'))
        listed = {
            path.relative_to(REPOSITORY).as_posix()
            for pattern in manifest['pi']['skills']
            for path in REPOSITORY.glob(pattern.removeprefix('./'))
        }
        skills = {
            path.parent.relative_to(REPOSITORY).as_posix()
            for base in (REPOSITORY / 'skills', PLUGINS)
            for path in base.rglob('SKILL.md')
        }
        self.assertEqual(listed, skills)
        for entry in manifest['pi']['extensions']:
            self.assertTrue((REPOSITORY / entry).is_file(), entry)
        for entry in manifest['pi-subagents']['agents']:
            self.assertTrue((REPOSITORY / entry).is_dir(), entry)
        self.assertIn('pi-subagents', manifest['dependencies'])


if __name__ == '__main__':
    unittest.main()
