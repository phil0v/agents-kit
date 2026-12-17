import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROLES, copy_package

AGENTS_REL = '.gigacode/agents'
FORMS_REL = 'harnesses/gigacode'
SCRIPT_REL = 'scripts/install-gigacode-agents.py'


class InstallGigacodeAgentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roles = sorted(path.stem for path in ROLES.glob('*.toml'))
        cls.expected_names = {f'code-flow-{role}.md' for role in cls.roles}

    def run_installer(self, script_path, home, *args):
        env = dict(os.environ, HOME=str(home), AGENTS_METRICS='off')
        return subprocess.run(
            [sys.executable, str(script_path), *args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )

    def test_first_install_repeated_install_and_unrelated_entry_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            package = copy_package(directory, 'package with spaces')
            home = Path(directory) / 'isolated home'
            home.mkdir()
            script = package / SCRIPT_REL

            first = self.run_installer(script, home)
            self.assertEqual(first.returncode, 0, first.stderr)

            agents_dir = home / AGENTS_REL
            installed = {entry.name: entry for entry in agents_dir.iterdir()}
            self.assertEqual(set(installed), self.expected_names)
            for role in self.roles:
                name = f'code-flow-{role}.md'
                link = installed[name]
                self.assertTrue(link.is_symlink(), name)
                expected_target = str((package / FORMS_REL / name).resolve())
                self.assertEqual(os.readlink(link), expected_target)

            unrelated = agents_dir / 'custom.md'
            unrelated.write_text('# Unrelated custom agent\n')

            second = self.run_installer(script, home)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(unrelated.read_text(), '# Unrelated custom agent\n')
            for role in self.roles:
                name = f'code-flow-{role}.md'
                self.assertEqual(
                    os.readlink(agents_dir / name),
                    str((package / FORMS_REL / name).resolve()),
                )

    def test_rejects_collisions_without_mutation_or_partial_install(self):
        with tempfile.TemporaryDirectory() as directory:
            package = copy_package(directory, 'package with spaces')
            home = Path(directory) / 'isolated home'
            agents_dir = home / AGENTS_REL
            agents_dir.mkdir(parents=True)
            conflict = agents_dir / 'code-flow-worker.md'
            conflict.write_text('user agent\n')

            result = self.run_installer(package / SCRIPT_REL, home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('code-flow-worker.md', result.stderr)
            self.assertEqual(
                {entry.name for entry in agents_dir.iterdir()},
                {'code-flow-worker.md'},
            )
            self.assertFalse(conflict.is_symlink())
            self.assertEqual(conflict.read_text(), 'user agent\n')

    def test_rejects_non_directory_parents_and_unexpected_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            package = copy_package(directory, 'package with spaces')
            home = Path(directory) / 'isolated home'
            home.mkdir()
            (home / '.gigacode').write_text('keep\n')

            parent_result = self.run_installer(package / SCRIPT_REL, home)
            self.assertNotEqual(parent_result.returncode, 0)
            self.assertIn('destination parent is not a directory', parent_result.stderr)
            self.assertEqual((home / '.gigacode').read_text(), 'keep\n')

        with tempfile.TemporaryDirectory() as directory:
            package = copy_package(directory, 'package with spaces')
            home = Path(directory) / 'isolated home'
            home.mkdir()
            arg_result = self.run_installer(package / SCRIPT_REL, home, '--unknown')
            self.assertNotEqual(arg_result.returncode, 0)
            self.assertFalse((home / '.gigacode').exists())


if __name__ == '__main__':
    unittest.main()
