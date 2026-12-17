import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _manifest_fixtures import (
    SYNC_MANIFESTS_SCRIPT,
    collect_json_versions,
    copy_manifest_tree,
    snapshot_tree,
)
from _support import REPOSITORY as ROOT

SCRIPT = ROOT / 'tools' / 'agents-kit.py'


def _run_text(args, script=SCRIPT, env=None):
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_cli(args, env=None):
    code, out, err = _run_text(args, env=env)
    payload = json.loads(out) if out.strip() else None
    return code, payload, err


class AgentsKitCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'agents-home'
        self.home.mkdir()
        self.skills_dir = self.root / 'skills-dir'

    def test_doctor_passes_cleanly_and_flags_broken_symlink_or_bad_guards_toml(self):
        code, data, err = run_cli(
            [
                'doctor',
                '--home',
                str(self.home),
                '--skills-dir',
                str(self.skills_dir),
                '--json',
            ]
        )
        self.assertEqual(code, 0, (data, err))
        self.assertTrue(data['ok'])
        self.assertTrue(all(v['ok'] for v in data['sync'].values()))

        self.skills_dir.mkdir(parents=True)
        os.symlink('/nonexistent/target', self.skills_dir / 'broken-skill')
        (self.home / 'guards.toml').write_text('bad = [toml', encoding='utf-8')

        code, bad_data, _ = run_cli(
            [
                'doctor',
                '--home',
                str(self.home),
                '--skills-dir',
                str(self.skills_dir),
                '--json',
            ]
        )
        self.assertEqual(code, 1)
        self.assertFalse(bad_data['ok'])
        self.assertEqual(len(bad_data['skills']['broken']), 1)
        self.assertFalse(bad_data['guards_toml']['ok'])

    def test_install_skills_idempotently_and_claude_dry_run(self):
        for _ in range(2):
            code, data, err = run_cli(
                [
                    'install',
                    '--client',
                    'skills',
                    '--skills-dir',
                    str(self.skills_dir),
                    '--json',
                ]
            )
            self.assertEqual(code, 0, (data, err))
            self.assertTrue(data['ok'])

        expected_skills = {p.parent.name for p in (ROOT / 'skills').glob('*/SKILL.md')}
        linked = {p.name for p in self.skills_dir.iterdir() if p.is_symlink()}
        self.assertEqual(linked, expected_skills)
        for name in expected_skills:
            self.assertEqual(
                (self.skills_dir / name).resolve(), (ROOT / 'skills' / name).resolve()
            )

        code, dry_data, err = run_cli(
            ['install', '--client', 'claude', '--dry-run', '--json']
        )
        self.assertEqual(code, 0, (dry_data, err))
        self.assertTrue(dry_data['dry_run'])
        commands = [step['argv'] for step in dry_data['steps']]
        self.assertEqual(
            commands[0],
            ['claude', 'plugin', 'marketplace', 'add', 'phil0v/agents-kit'],
        )
        self.assertEqual(len(commands), 5)

    def test_install_skills_refuses_to_overwrite_non_symlink(self):
        skill_name = sorted(
            p.parent.name for p in (ROOT / 'skills').glob('*/SKILL.md')
        )[0]
        for kind in ('dir', 'file'):
            with self.subTest(kind=kind):
                skills_dir = self.root / f'skills-{kind}'
                target = skills_dir / skill_name
                if kind == 'dir':
                    target.mkdir(parents=True)
                    (target / 'keep.txt').write_text('keep me', encoding='utf-8')
                else:
                    skills_dir.mkdir(parents=True)
                    target.write_text('keep file', encoding='utf-8')

                code, data, err = run_cli(
                    [
                        'install',
                        '--client',
                        'skills',
                        '--skills-dir',
                        str(skills_dir),
                        '--json',
                    ]
                )
                self.assertEqual(code, 1, (data, err))
                self.assertIsNotNone(data)
                self.assertFalse(data['ok'])
                self.assertTrue(
                    any('non-symlink' in msg for msg in data['errors']), data
                )
                self.assertFalse(target.is_symlink())
                if kind == 'dir':
                    self.assertTrue(target.is_dir())
                    self.assertEqual(
                        (target / 'keep.txt').read_text(encoding='utf-8'), 'keep me'
                    )
                else:
                    self.assertTrue(target.is_file())
                    self.assertEqual(target.read_text(encoding='utf-8'), 'keep file')

    def _path_env(self, *stub_clis):
        bin_dir = Path(tempfile.mkdtemp(dir=self.root, prefix='bin-'))
        for name in stub_clis:
            exe = bin_dir / name
            exe.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
            exe.chmod(0o755)
        return {**os.environ, 'PATH': str(bin_dir)}

    def test_install_reports_missing_cli_binary_as_clean_json_error(self):
        code, data, err = run_cli(
            ['install', '--client', 'claude', '--json'], env=self._path_env()
        )
        self.assertEqual(code, 1, (data, err))
        self.assertIsNotNone(data, err)
        self.assertFalse(data['ok'])
        self.assertTrue(data['errors'])
        self.assertEqual(data['steps'][-1]['status'], 'fail')

    def test_install_gigacode_plans_agent_installer_and_skill_symlinks(self):
        code, data, err = run_cli(
            [
                'install',
                '--client',
                'gigacode',
                '--dry-run',
                '--json',
                '--skills-dir',
                str(self.skills_dir),
            ],
            env=self._path_env(),
        )
        self.assertEqual(code, 0, (data, err))
        self.assertTrue(data['ok'])
        self.assertEqual(data['clients'], ['gigacode'])
        steps = data['steps']
        self.assertTrue(steps)
        self.assertEqual(steps[0]['client'], 'gigacode')
        self.assertEqual(steps[0]['type'], 'command')
        self.assertTrue(
            steps[0]['argv'][-1].endswith(
                'plugins/code-flow/scripts/install-gigacode-agents.py'
            ),
            steps[0],
        )
        symlink_targets = {}
        for step in steps[1:]:
            self.assertEqual(step['client'], 'gigacode')
            self.assertEqual(step['type'], 'symlink')
            self.assertEqual(Path(step['target']).parent, self.skills_dir)
            symlink_targets[Path(step['target']).name] = Path(step['source'])
        for expected in (
            'code-reviewer',
            'plan-do',
            'wrap-up',
            'research',
            'diagnose-bug',
        ):
            self.assertIn(expected, symlink_targets)
            self.assertTrue((symlink_targets[expected] / 'SKILL.md').is_file())

    def test_install_gigacode_skips_skill_links_that_pi_would_load_twice(self):
        env = {**self._path_env('pi'), 'HOME': str(self.root)}
        pi_skills = self.root / '.agents' / 'skills'
        cases = {pi_skills: False, self.skills_dir: True}
        for skills_dir, expect_links in cases.items():
            with self.subTest(skills_dir=skills_dir.name):
                code, data, err = run_cli(
                    [
                        'install',
                        '--client',
                        'gigacode',
                        '--dry-run',
                        '--json',
                        '--skills-dir',
                        str(skills_dir),
                    ],
                    env=env,
                )
                self.assertEqual(code, 0, (data, err))
                self.assertTrue(data['ok'])
                kinds = [step['type'] for step in data['steps']]
                self.assertEqual(kinds[0], 'command')
                self.assertEqual('symlink' in kinds, expect_links, data)
                if expect_links:
                    self.assertEqual(data['warnings'], [])
                else:
                    self.assertEqual(kinds, ['command'])
                    self.assertTrue(
                        any('--skills-dir' in w for w in data['warnings']), data
                    )

    def _new_fixture(self):
        fixture = self.root / 'repo'
        fixture.mkdir()
        copy_manifest_tree(fixture)
        return fixture

    def test_bump_dry_run_reports_planned_version_and_files_without_mutating(self):
        fixture = self._new_fixture()
        before = snapshot_tree(fixture)

        base_version = json.loads(
            (fixture / 'package.json').read_text(encoding='utf-8')
        )['version']
        major, minor, patch = (int(part) for part in base_version.split('.'))

        cases = (
            ([], 'patch', f'{major}.{minor}.{patch + 1}'),
            (['minor'], 'minor', f'{major}.{minor + 1}.0'),
            (['major'], 'major', f'{major + 1}.0.0'),
            (['--version', '9.8.7'], 'explicit', '9.8.7'),
        )
        for extra_args, expected_kind, expected_new in cases:
            with self.subTest(args=extra_args):
                code, data, err = run_cli(
                    ['bump', *extra_args, '--dry-run', '--json', '--root', str(fixture)]
                )
                self.assertEqual(code, 0, (data, err))
                self.assertTrue(data['ok'])
                self.assertTrue(data['dry_run'])
                self.assertEqual(data['kind'], expected_kind)
                self.assertEqual(data['old_version'], base_version)
                self.assertEqual(data['new_version'], expected_new)
                self.assertIn('manifest.toml', data['toml_files'])
                for pkg in (
                    'agy-agents',
                    'code-flow',
                    'code-quality',
                    'local-guards',
                    'usage-metrics',
                ):
                    self.assertIn(f'plugins/{pkg}/manifest.toml', data['toml_files'])
                self.assertIn('package.json', data['json_files'])
                self.assertIn('.claude-plugin/marketplace.json', data['json_files'])
                self.assertEqual(
                    data['files'], sorted(data['toml_files'] + data['json_files'])
                )
                self.assertEqual(snapshot_tree(fixture), before)

    def test_bump_updates_all_toml_and_regenerates_json_manifests(self):
        fixture = self._new_fixture()

        root_toml = fixture / 'manifest.toml'
        root_toml.write_text(
            '# root header comment\n' + root_toml.read_text(encoding='utf-8'),
            encoding='utf-8',
        )

        code, data, err = run_cli(
            ['bump', '--version', '1.9.9', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 0, (data, err))
        self.assertTrue(data['ok'])
        self.assertFalse(data['dry_run'])
        self.assertEqual(data['new_version'], '1.9.9')
        self.assertIn('# root header comment', root_toml.read_text(encoding='utf-8'))

        code, _, sync_err = _run_text(
            ['--check', '--root', str(fixture)], script=SYNC_MANIFESTS_SCRIPT
        )
        self.assertEqual(code, 0, sync_err)
        self.assertEqual(set(collect_json_versions(fixture).values()), {'1.9.9'})

        for args, expected in (
            (['minor'], '1.10.0'),
            (['major'], '2.0.0'),
        ):
            with self.subTest(args=args):
                code, step_data, err = run_cli(
                    ['bump', *args, '--json', '--root', str(fixture)]
                )
                self.assertEqual(code, 0, (step_data, err))
                self.assertEqual(step_data['new_version'], expected)
                self.assertEqual(
                    set(collect_json_versions(fixture).values()), {expected}
                )

    def test_bump_text_output_reports_the_version_transition(self):
        fixture = self._new_fixture()
        code, data, err = run_cli(
            ['bump', '--version', '1.9.9', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 0, (data, err))

        code, out, err = _run_text(['bump', 'patch', '--root', str(fixture)])

        self.assertEqual(code, 0, err)
        self.assertIn('1.9.9 -> 1.9.10', out)
        self.assertEqual(set(collect_json_versions(fixture).values()), {'1.9.10'})

    def test_bump_rejects_bump_from_non_core_semver_without_mutating(self):
        fixture = self._new_fixture()
        code, data, err = run_cli(
            ['bump', '--version', '2.1.0-rc.1', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 0, (data, err))
        prerelease_snapshot = snapshot_tree(fixture)

        code, fail_data, err = run_cli(
            ['bump', 'patch', '--json', '--root', str(fixture)]
        )

        self.assertEqual(code, 1, (fail_data, err))
        self.assertFalse(fail_data['ok'])
        self.assertTrue(
            any('non-core semver' in msg for msg in fail_data['errors']), fail_data
        )
        self.assertEqual(snapshot_tree(fixture), prerelease_snapshot)

    def test_bump_rejects_invalid_explicit_versions_without_mutating(self):
        fixture = self._new_fixture()
        clean_snapshot = snapshot_tree(fixture)

        for bad_version in (
            'v1.2.3',
            '1.2',
            '01.2.3',
            '1.2.3.4',
            '1\u0662.0.0',
            '1.2.3-1\u0662',
            'bad',
            '',
            '1.2.3\n',
        ):
            with self.subTest(bad_version=bad_version):
                code, data, err = run_cli(
                    [
                        'bump',
                        '--version',
                        bad_version,
                        '--json',
                        '--root',
                        str(fixture),
                    ]
                )
                self.assertEqual(code, 1, (data, err))
                self.assertFalse(data['ok'])
                self.assertTrue(
                    any('invalid semver version' in msg for msg in data['errors']), data
                )
                self.assertEqual(snapshot_tree(fixture), clean_snapshot)

    def test_bump_rejects_kind_and_version_together_without_mutating(self):
        fixture = self._new_fixture()
        clean_snapshot = snapshot_tree(fixture)

        code, conflict_data, err = run_cli(
            ['bump', 'minor', '--version', '2.0.0', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 1, (conflict_data, err))
        self.assertFalse(conflict_data['ok'])
        self.assertTrue(
            any('cannot specify both' in msg for msg in conflict_data['errors']),
            conflict_data,
        )
        self.assertEqual(snapshot_tree(fixture), clean_snapshot)

    def test_bump_reports_missing_root(self):
        missing_root = self.root / 'missing-repo'
        code, missing_data, err = run_cli(
            ['bump', '--json', '--root', str(missing_root)]
        )
        self.assertEqual(code, 1, (missing_data, err))
        self.assertFalse(missing_data['ok'])
        self.assertTrue(
            any(
                'root directory not found' in msg and str(missing_root) in msg
                for msg in missing_data['errors']
            ),
            missing_data,
        )

    def test_bump_rejects_lockstep_mismatch_without_mutating(self):
        fixture = self._new_fixture()
        base_version = json.loads(
            (fixture / 'package.json').read_text(encoding='utf-8')
        )['version']
        code_flow_toml = fixture / 'plugins' / 'code-flow' / 'manifest.toml'
        original_cf = code_flow_toml.read_text(encoding='utf-8')
        code_flow_toml.write_text(
            original_cf.replace(f'version = "{base_version}"', 'version = "99.9.9"', 1),
            encoding='utf-8',
        )
        mismatched_snapshot = snapshot_tree(fixture)
        code, mismatch_data, err = run_cli(
            ['bump', 'patch', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 1, (mismatch_data, err))
        self.assertFalse(mismatch_data['ok'])
        self.assertTrue(
            any('lockstep' in msg for msg in mismatch_data['errors']), mismatch_data
        )
        self.assertEqual(snapshot_tree(fixture), mismatched_snapshot)

    def test_bump_rejects_unknown_and_duplicate_targets_without_mutating(self):
        fixture = self._new_fixture()
        usage_toml = fixture / 'plugins' / 'usage-metrics' / 'manifest.toml'
        original_usage = usage_toml.read_text(encoding='utf-8')
        cases = (
            ('unknown_target', '["unknown"]', 'unknown target'),
            ('duplicate_target', '["plugin", "plugin"]', 'targets must not repeat'),
        )
        for label, targets, message in cases:
            with self.subTest(case=label):
                usage_toml.write_text(
                    original_usage.replace(
                        'targets = ["claude", "plugin", "pi"]',
                        f'targets = {targets}',
                        1,
                    ),
                    encoding='utf-8',
                )
                snapshot = snapshot_tree(fixture)
                code, data, err = run_cli(
                    ['bump', 'patch', '--dry-run', '--json', '--root', str(fixture)]
                )
                self.assertEqual(code, 1, (data, err))
                self.assertFalse(data['ok'])
                self.assertTrue(any(message in msg for msg in data['errors']), data)
                self.assertEqual(snapshot_tree(fixture), snapshot)

    def test_bump_rolls_back_toml_when_manifest_sync_fails(self):
        fixture = self._new_fixture()
        usage_toml = fixture / 'plugins' / 'usage-metrics' / 'manifest.toml'
        original_usage = usage_toml.read_text(encoding='utf-8')
        usage_toml.write_text(
            original_usage.replace('name = "usage-metrics"', 'name = "wrong-name"', 1),
            encoding='utf-8',
        )
        broken_snapshot = snapshot_tree(fixture)
        code, rollback_data, err = run_cli(
            ['bump', 'patch', '--json', '--root', str(fixture)]
        )
        self.assertEqual(code, 1, (rollback_data, err))
        self.assertFalse(rollback_data['ok'])
        self.assertTrue(
            any('manifest sync failed' in msg for msg in rollback_data['errors']),
            rollback_data,
        )
        self.assertEqual(snapshot_tree(fixture), broken_snapshot)

    def test_bump_rolls_back_partly_written_json_when_manifest_sync_fails(self):
        fixture = self._new_fixture()
        blocked_target = fixture / 'plugins' / 'usage-metrics' / 'plugin.json'
        blocked_target.unlink()
        blocked_target.mkdir()
        blocked_snapshot = snapshot_tree(fixture)

        code, rollback_data, err = run_cli(
            ['bump', 'patch', '--json', '--root', str(fixture)]
        )

        self.assertEqual(code, 1, (rollback_data, err))
        self.assertIsNotNone(rollback_data, err)
        self.assertFalse(rollback_data['ok'])
        self.assertTrue(
            any('manifest sync failed' in msg for msg in rollback_data['errors']),
            rollback_data,
        )
        self.assertTrue(
            any(
                'failed to restore' in msg and str(blocked_target) in msg
                for msg in rollback_data['errors']
            ),
            rollback_data,
        )
        self.assertTrue(blocked_target.is_dir())
        self.assertEqual(snapshot_tree(fixture), blocked_snapshot)

    @unittest.skipIf(os.geteuid() == 0, 'chmod 0o444 cannot block writes as root')
    def test_bump_rolls_back_toml_when_a_manifest_cannot_be_written(self):
        fixture = self._new_fixture()
        locked_toml = fixture / 'plugins' / 'usage-metrics' / 'manifest.toml'
        locked_toml.chmod(0o444)
        self.addCleanup(locked_toml.chmod, 0o644)
        locked_snapshot = snapshot_tree(fixture)

        code, rollback_data, err = run_cli(
            ['bump', 'patch', '--json', '--root', str(fixture)]
        )

        self.assertEqual(code, 1, (rollback_data, err))
        self.assertIsNotNone(rollback_data, err)
        self.assertFalse(rollback_data['ok'])
        self.assertTrue(
            any(
                f'failed to write {locked_toml}' in msg
                for msg in rollback_data['errors']
            ),
            rollback_data,
        )
        self.assertTrue(
            any(
                'failed to restore' in msg and str(locked_toml) in msg
                for msg in rollback_data['errors']
            ),
            rollback_data,
        )
        self.assertEqual(snapshot_tree(fixture), locked_snapshot)


if __name__ == '__main__':
    unittest.main()
