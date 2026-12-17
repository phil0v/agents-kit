import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/review-manifest.py'


def lines(count):
    return ''.join(f'line {number}\n' for number in range(count))


class ReviewManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.seed = Path(temporary.name) / 'seed'
        (cls.seed / 'src').mkdir(parents=True)
        (cls.seed / 'constraints').mkdir()
        (cls.seed / 'src/alpha.py').write_text('base\n')
        (cls.seed / 'src/beta.py').write_text('base\n')
        (cls.seed / 'constraints/limits.md').write_text('constraint\n')
        for arguments in (
            ('init', '-q'),
            ('config', 'user.name', 'Manifest Test'),
            ('config', 'user.email', 'manifest@example.test'),
            ('add', '.'),
            ('commit', '-qm', 'Initial fixture'),
        ):
            subprocess.run(
                ['git', '-C', str(cls.seed), *arguments],
                check=True,
                capture_output=True,
            )

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.repo = self.directory / 'repository with spaces'
        shutil.copytree(self.seed, self.repo)
        self.write('src/alpha.py', lines(3))
        self.write('src/beta.py', lines(4))
        self.manifest_path = self.directory / 'round manifest.json'

    def git(self, *arguments):
        return subprocess.run(
            ['git', '-C', str(self.repo), *arguments],
            check=True,
            capture_output=True,
        ).stdout

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def empty_tree(self):
        return (
            subprocess.run(
                [
                    'git',
                    '-C',
                    str(self.repo),
                    'hash-object',
                    '-w',
                    '-t',
                    'tree',
                    '--stdin',
                ],
                input=b'',
                capture_output=True,
                check=True,
            )
            .stdout.decode()
            .strip()
        )

    def make_unborn_repo(self, name='unborn'):
        repo = self.directory / name
        repo.mkdir()
        subprocess.run(['git', '-C', str(repo), 'init', '-q'], check=True)
        self.repo = repo

    def cli(self, *arguments):
        environment = dict(
            os.environ,
            AGENTS_HOME=str(self.directory / 'metrics home'),
            AGENTS_METRICS_DIR=str(self.directory / 'metrics'),
        )
        environment.pop('AGENTS_RUN_ID', None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            capture_output=True,
            text=True,
            timeout=20,
            env=environment,
        )

    def group(self, identifier, paths, pack=None):
        entry = {
            'id': identifier,
            'paths': list(paths),
            'original_diff': ['git', 'diff', 'HEAD~1', 'HEAD', '--', *paths],
            'current_diff': ['git', 'diff', 'HEAD', '--', *paths],
        }
        if pack is not None:
            entry['context_pack'] = pack
        return entry

    def criterion(self, identifier, group='g1', evidence=()):
        return {
            'id': identifier,
            'text': f'criterion {identifier} text',
            'source': 'plan: acceptance',
            'group': group,
            'evidence': list(evidence),
        }

    def manifest(self, **overrides):
        identity = {
            'root': str(self.repo.resolve()),
            'git_dir': str((self.repo / '.git').resolve()),
        }
        manifest = {
            'version': 1,
            'repository': identity,
            'round_kind': 'initial-correctness',
            'original_scope': ['src/alpha.py', 'src/beta.py'],
            'round_scope': ['src/alpha.py', 'src/beta.py'],
            'added_paths': [],
            'excluded': [],
            'scoped_untracked': [],
            'constraints': ['constraints/limits.md'],
            'groups': [self.group('g1', ['src/alpha.py', 'src/beta.py'])],
            'acceptance': [self.criterion('A1'), self.criterion('A2')],
        }
        manifest.update(overrides)
        return manifest

    def validate(self, manifest, expected=0, repo=None):
        self.manifest_path.write_text(json.dumps(manifest))
        result = self.cli(
            'validate', '--repo', repo or self.repo, '--manifest', self.manifest_path
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def init(self, *arguments, expected=0):
        result = self.cli('init', '--repo', self.repo, *arguments)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def criterion_input(self, identifier, **binding):
        entry = {
            'id': identifier,
            'text': f'criterion {identifier} text',
            'source': 'plan: acceptance',
        }
        entry.update(binding)
        return entry

    def test_valid_manifest_with_spaces_passes(self):
        self.write('docs/new file.md', lines(5))
        manifest = self.manifest(
            original_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            round_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            scoped_untracked=['docs/new file.md'],
            groups=[
                self.group('g1', ['src/alpha.py', 'src/beta.py']),
                self.group('g2', ['docs/new file.md']),
            ],
            acceptance=[self.criterion('A1'), self.criterion('A2', group='g2')],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_identity_mismatch_is_rejected(self):
        other = self.directory / 'other repo'
        other.mkdir()
        subprocess.run(['git', '-C', str(other), 'init', '-q'], check=True)
        result = self.validate(self.manifest(), expected=2, repo=other)
        self.assertIn('identity', result['error'])

    def test_identity_with_extra_head_field_is_rejected(self):
        manifest = self.manifest()
        manifest['repository']['head'] = 'abc'
        result = self.validate(manifest, expected=2)
        self.assertIn('identity', result['error'])

    def test_absolute_path_is_rejected(self):
        result = self.validate(
            self.manifest(round_scope=['src/alpha.py', 'src/beta.py', '/etc/passwd']),
            expected=2,
        )
        self.assertIn('round_scope', result['error'])

    def test_escaping_path_is_rejected(self):
        result = self.validate(
            self.manifest(round_scope=['src/alpha.py', 'src/beta.py', '../outside.py']),
            expected=2,
        )
        self.assertIn('round_scope', result['error'])

    def test_unassigned_scope_path_is_rejected(self):
        manifest = self.manifest(groups=[self.group('g1', ['src/alpha.py'])])
        result = self.validate(manifest, expected=2)
        self.assertIn('src/beta.py', result['error'])

    def test_unexpected_assigned_path_is_rejected(self):
        manifest = self.manifest(
            groups=[self.group('g1', ['src/alpha.py', 'src/beta.py', 'src/gamma.py'])]
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('src/gamma.py', result['error'])

    def test_duplicate_assignment_is_rejected(self):
        manifest = self.manifest(
            groups=[
                self.group('g1', ['src/alpha.py', 'src/beta.py']),
                self.group('g2', ['src/alpha.py']),
            ]
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('more than one group', result['error'])

    def test_unrelated_untracked_file_is_permitted(self):
        self.write('scratch notes.txt', 'unrelated\n')
        self.assertEqual(self.validate(self.manifest())['valid'], True)

    def test_scoped_untracked_requires_assignment(self):
        self.write('docs/new file.md', lines(5))
        manifest = self.manifest(
            original_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            round_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            scoped_untracked=['docs/new file.md'],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('docs/new file.md', result['error'])

    def test_scoped_untracked_outside_round_scope_is_rejected(self):
        self.write('docs/new file.md', lines(5))
        manifest = self.manifest(scoped_untracked=['docs/new file.md'])
        result = self.validate(manifest, expected=2)
        self.assertIn('untracked', result['error'])

    def test_initial_round_rejects_carried_only_criterion(self):
        manifest = self.manifest(
            acceptance=[
                self.criterion('A1'),
                self.criterion('A2', group=None, evidence=['round 1: met']),
            ]
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('A2', result['error'])

    def test_targeted_round_allows_assigned_and_carried_criteria(self):
        manifest = self.manifest(
            round_kind='targeted-correctness',
            acceptance=[
                self.criterion('A1'),
                self.criterion(
                    'A2',
                    group=None,
                    evidence=['round 1 reviewer g1: met by test-inspection'],
                ),
            ],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_final_style_round_carries_forward_full_evidence(self):
        manifest = self.manifest(
            round_kind='final-style',
            acceptance=[
                self.criterion('A1', group=None, evidence=['round 1 reviewer g1: met']),
                self.criterion('A2', group=None, evidence=['round 2 reviewer g2: met']),
            ],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_final_style_round_rejects_assigned_criterion(self):
        manifest = self.manifest(round_kind='final-style')
        result = self.validate(manifest, expected=2)
        self.assertIn('final style', result['error'])

    def test_contradictory_evidence_is_rejected(self):
        manifest = self.manifest(
            round_kind='targeted-correctness',
            acceptance=[self.criterion('A1', evidence=['round 1: met'])],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('contradictory', result['error'])

    def test_unowned_criterion_is_rejected(self):
        manifest = self.manifest(
            round_kind='targeted-correctness',
            acceptance=[self.criterion('A1', group=None)],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('unowned', result['error'])

    def test_repeated_owning_group_is_rejected(self):
        manifest = self.manifest(acceptance=[self.criterion('A1', group=['g1', 'g1'])])
        result = self.validate(manifest, expected=2)
        self.assertIn('repeated owning group', result['error'])

    def test_unknown_round_kind_is_rejected(self):
        result = self.validate(self.manifest(round_kind='post-exit'), expected=2)
        self.assertIn('round_kind', result['error'])

    def test_group_file_limit(self):
        paths = [f'src/file {number}.py' for number in range(25)]
        for path in paths:
            self.write(path, 'base\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Add files')
        for path in paths:
            self.write(path, lines(25))
        manifest = self.manifest(
            original_scope=paths,
            round_scope=paths,
            groups=[self.group('g1', paths)],
            acceptance=[self.criterion('A1')],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('more than 24 files', result['error'])

    def test_small_diff_group_file_limit_boundaries(self):
        cases = (
            ('sixty', 60, 2, None),
            ('sixty_one', 61, 2, 'more than 60 files'),
            ('at_line_threshold', 25, 19, None),
        )
        for name, count, changed_lines, error in cases:
            with self.subTest(name):
                paths = [f'src/{name}_{number:02d}.py' for number in range(count)]
                for path in paths:
                    self.write(path, 'base\n')
                self.git('add', '.')
                self.git('commit', '-qm', f'Add {name} files')
                for path in paths:
                    self.write(path, lines(changed_lines))
                manifest = self.manifest(
                    original_scope=paths,
                    round_scope=paths,
                    groups=[self.group('g1', paths)],
                    acceptance=[self.criterion('A1')],
                )
                if error is None:
                    self.assertEqual(self.validate(manifest)['valid'], True)
                else:
                    result = self.validate(manifest, expected=2)
                    self.assertIn(error, result['error'])

    def test_group_line_limit(self):
        self.write('src/alpha.py', lines(2400))
        self.write('src/beta.py', lines(700))
        result = self.validate(self.manifest(), expected=2)
        self.assertIn('3000', result['error'])

    def test_single_oversized_file_gets_its_own_group(self):
        self.write('src/alpha.py', lines(3500))
        manifest = self.manifest(
            groups=[
                self.group('g1', ['src/alpha.py']),
                self.group('g2', ['src/beta.py']),
            ]
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_unsafe_or_wrong_scope_diff_commands_are_rejected_without_writes(self):
        sentinel = self.repo / 'sentinel.txt'
        sentinel.write_text('preserve me\n')
        paths = ['src/alpha.py', 'src/beta.py']
        commands = [
            ['git', 'diff', f'--output={sentinel}', 'HEAD', '--', *paths],
            ['git', 'diff', '--output', str(sentinel), 'HEAD', '--', *paths],
            *[
                ['git', 'diff', option, 'HEAD', '--', *paths]
                for option in (
                    '--quiet',
                    '--stat',
                    '--numstat',
                    '--name-only',
                    '--raw',
                    '--no-patch',
                    '--ext-diff',
                    '--textconv',
                    '--no-index',
                    '--relative=src',
                    '--color=always',
                    '--ignore-all-space',
                    '--diff-filter=A',
                    '--exit-code',
                    '--word-diff',
                )
            ],
            ['git', 'diff', 'HEAD', '--', 'constraints/limits.md'],
            ['git', 'diff', 'HEAD', '--', 'src'],
            ['git', 'diff', 'HEAD', '--', 'src/*'],
            ['git', 'diff', 'HEAD', '--', ':(glob)src/*'],
            ['git', 'diff', 'HEAD', '--', paths[0]],
            ['git', 'diff', 'HEAD', '--', *paths, paths[0]],
            ['git', 'diff', 'HEAD:src/alpha.py', '--', *paths],
            ['git', 'diff', 'HEAD', 'HEAD', 'HEAD', '--', *paths],
            ['git', 'diff', 'HEAD', *paths],
        ]
        for key in ('original_diff', 'current_diff'):
            for command in commands:
                with self.subTest(key=key, command=command):
                    manifest = self.manifest()
                    manifest['groups'][0][key] = command
                    result = self.validate(manifest, expected=2)
                    self.assertIn(key, result['error'])
                    self.assertEqual(sentinel.read_text(), 'preserve me\n')

    def test_supported_diff_comparisons_enforce_line_limits(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Small baseline')
        self.git('branch', 'comparison')
        self.write('src/alpha.py', lines(3100))
        self.git('add', '.')
        self.git('commit', '-qm', 'Large comparison')
        paths = ['src/alpha.py', 'src/beta.py']
        for comparison in (
            ['HEAD~1', 'HEAD'],
            ['HEAD~1..HEAD'],
            ['comparison...HEAD'],
            ['--find-renames', 'comparison..HEAD'],
        ):
            with self.subTest(comparison=comparison):
                manifest = self.manifest()
                manifest['groups'][0]['current_diff'] = [
                    'git',
                    'diff',
                    *comparison,
                    '--',
                    *paths,
                ]
                self.assertIn('3000', self.validate(manifest, expected=2)['error'])
        self.write('src/alpha.py', lines(6200))
        manifest = self.manifest()
        manifest['groups'][0]['current_diff'] = ['git', 'diff', '--', *paths]
        self.assertIn('3000', self.validate(manifest, expected=2)['error'])
        for comparison, expected in (
            ([], 0),
            (['HEAD'], 2),
            (['--cached'], 2),
            (['--staged', 'HEAD'], 2),
        ):
            with self.subTest(comparison=comparison):
                self.git('add', '.')
                manifest = self.manifest()
                manifest['groups'][0]['current_diff'] = [
                    'git',
                    'diff',
                    *comparison,
                    '--',
                    *paths,
                ]
                self.validate(manifest, expected=expected)

    def test_current_revision_cannot_fall_back_to_a_worktree_path(self):
        manifest = self.manifest()
        manifest['groups'][0]['current_diff'] = [
            'git',
            'diff',
            'src/alpha.py',
            '--',
            *manifest['round_scope'],
        ]
        self.assertIn('rev-parse', self.validate(manifest, expected=2)['error'])

    def test_large_deletion_counts_and_single_file_exception(self):
        for path in ('src/alpha.py', 'src/deleted \t"é.txt'):
            with self.subTest(path=path):
                self.write(path, lines(3101))
                self.git('add', '.')
                self.git('commit', '-qm', 'Large deletion baseline')
                (self.repo / path).unlink()
                paths = [path, 'src/beta.py']
                manifest = self.manifest(
                    original_scope=paths,
                    round_scope=paths,
                    groups=[self.group('g1', paths)],
                )
                self.assertIn('3101', self.validate(manifest, expected=2)['error'])
                manifest['groups'] = [
                    self.group('g1', [path]),
                    self.group('g2', ['src/beta.py']),
                ]
                self.assertTrue(self.validate(manifest)['valid'])

    def test_staged_additions_on_an_unborn_branch(self):
        self.make_unborn_repo()
        self.write('src/alpha.py', lines(3101))
        self.write('src/beta.py', 'base\n')
        self.git('add', '.')
        manifest = self.manifest()
        for key in ('original_diff', 'current_diff'):
            manifest['groups'][0][key] = [
                'git',
                'diff',
                '--cached',
                '--',
                *manifest['round_scope'],
            ]
        self.assertIn('3000', self.validate(manifest, expected=2)['error'])

    def test_root_commit_comparison_accepts_the_empty_tree_endpoint(self):
        root_repo = self.directory / 'root-commit'
        root_repo.mkdir()
        subprocess.run(['git', '-C', str(root_repo), 'init', '-q'], check=True)
        self.repo = root_repo
        self.git('config', 'user.name', 'Manifest Test')
        self.git('config', 'user.email', 'manifest@example.test')
        self.write('src/alpha.py', lines(3101))
        self.write('src/beta.py', 'base\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Root commit')
        empty_tree = self.empty_tree()
        manifest = self.manifest()
        for key in ('original_diff', 'current_diff'):
            manifest['groups'][0][key] = [
                'git',
                'diff',
                empty_tree,
                'HEAD',
                '--',
                *manifest['round_scope'],
            ]
        self.assertIn('3102', self.validate(manifest, expected=2)['error'])
        manifest['groups'][0]['current_diff'] = [
            'git',
            'diff',
            f'{empty_tree}..HEAD',
            '--',
            *manifest['round_scope'],
        ]
        self.assertIn('3102', self.validate(manifest, expected=2)['error'])
        manifest['groups'] = [
            self.group('g1', ['src/alpha.py']),
            self.group('g2', ['src/beta.py']),
        ]
        for group in manifest['groups']:
            for key in ('original_diff', 'current_diff'):
                group[key] = ['git', 'diff', empty_tree, 'HEAD', '--', *group['paths']]
        self.assertTrue(self.validate(manifest)['valid'])
        packet = json.loads(
            self.cli(
                'render',
                '--manifest',
                self.manifest_path,
                '--group',
                'g1',
            ).stdout
        )
        for key in ('original_diff', 'current_diff'):
            result = subprocess.run(
                packet[key],
                cwd=self.repo,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('+line 3100', result.stdout)

    def test_literal_group_path_cannot_expand_to_a_directory(self):
        manifest = self.manifest(
            original_scope=['src'],
            round_scope=['src'],
            groups=[self.group('g1', ['src'])],
        )
        self.assertIn('outside the group', self.validate(manifest, expected=2)['error'])

    def test_git_quoted_paths_count_at_the_exact_limit(self):
        for name in ('space name', 'tab\tname', 'quote"name', 'unicode-é', 'glob[1]'):
            with self.subTest(name=name):
                path = f'src/{name}.txt'
                self.write(path, 'base\n')
                self.git('add', '.')
                self.git('commit', '-qm', 'Add unusual filename')
                manifest = self.manifest(
                    original_scope=[path, 'src/beta.py'],
                    round_scope=[path, 'src/beta.py'],
                    groups=[self.group('g1', [path, 'src/beta.py'])],
                )
                self.write(path, lines(2999))
                self.assertTrue(self.validate(manifest)['valid'])
                self.write(path, lines(3000))
                self.assertIn('3001', self.validate(manifest, expected=2)['error'])
                (self.repo / path).unlink()
                self.assertTrue(self.validate(manifest)['valid'])

    def test_rename_counts_edits_once_under_the_new_path(self):
        old, new = 'src/old name.txt', 'src/new\t"name.txt'
        self.write(old, lines(4000))
        self.git('add', '.')
        self.git('commit', '-qm', 'Rename baseline')
        self.git('mv', old, new)
        self.write(new, lines(4000) + lines(3001))
        sole_unit = self.manifest(
            original_scope=[old, new],
            round_scope=[old, new],
            groups=[self.group('g1', [old, new])],
        )
        self.assertTrue(self.validate(sole_unit)['valid'])
        auto = self.init(
            '--scope-from',
            json.dumps([old, new, 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
        )
        owners = {
            path: group['id'] for group in auto['groups'] for path in group['paths']
        }
        self.assertEqual(owners[old], owners[new])
        combined = self.manifest(
            original_scope=[old, new, 'src/beta.py'],
            round_scope=[old, new, 'src/beta.py'],
            groups=[self.group('g1', [old, new, 'src/beta.py'])],
        )
        self.assertIn(
            '3001 changed lines exceed 3000',
            self.validate(combined, expected=2)['error'],
        )
        self.write(new, lines(4000) + lines(2997))
        self.assertTrue(self.validate(combined)['valid'])

    def test_diff_configuration_cannot_hide_changes_or_execute_helpers(self):
        helper = self.directory / 'helper.py'
        marker = self.directory / 'helper-ran'
        helper.write_text(f'import pathlib\npathlib.Path({str(marker)!r}).touch()\n')
        command = f'"{sys.executable}" "{helper}"'
        self.git('config', 'diff.external', command)
        self.git('config', 'diff.hostile.textconv', command)
        self.git('config', 'diff.relative', 'true')
        self.git('config', 'color.ui', 'always')
        self.git('config', 'core.pager', command)
        self.git('config', 'diff.algorithm', 'histogram')
        self.write('.gitattributes', '*.py diff=hostile\n')
        self.write('src/alpha.py', lines(3100))
        self.assertIn('3000', self.validate(self.manifest(), expected=2)['error'])
        self.assertFalse(marker.exists())

    def test_shorthand_and_unicode_revision_comparisons(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Comparison baseline')
        self.git('branch', 'référence')
        self.git('checkout', '-qb', 'working')
        self.git('checkout', '-q', 'référence')
        self.write('src/alpha.py', lines(3101))
        self.git('add', '.')
        self.git('commit', '-qm', 'Large comparison')
        for comparison in (
            ['@~1', '@'],
            ['@{-1}', '@'],
            ['working..référence'],
            ['working...référence'],
            ['référence~1', 'référence'],
        ):
            with self.subTest(comparison=comparison):
                manifest = self.manifest()
                for key in ('original_diff', 'current_diff'):
                    manifest['groups'][0][key] = [
                        'git',
                        'diff',
                        *comparison,
                        '--',
                        *manifest['round_scope'],
                    ]
                self.assertIn('3000', self.validate(manifest, expected=2)['error'])

    def test_separator_filename_is_a_literal_assigned_path(self):
        self.write('--', 'baseline\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Separator filename baseline')
        self.write('--', lines(3101))
        manifest = self.manifest(
            original_scope=['--', 'src/beta.py'],
            round_scope=['--', 'src/beta.py'],
            groups=[self.group('g1', ['--', 'src/beta.py'])],
        )
        self.assertIn('3000', self.validate(manifest, expected=2)['error'])
        manifest['groups'] = [
            self.group('g1', ['--']),
            self.group('g2', ['src/beta.py']),
        ]
        self.assertTrue(self.validate(manifest)['valid'])
        packet = json.loads(
            self.cli(
                'render',
                '--manifest',
                self.manifest_path,
                '--group',
                'g1',
            ).stdout
        )
        result = subprocess.run(
            packet['current_diff'],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('+line 1600', result.stdout)

    def test_rendered_comparisons_are_safe_literal_patch_commands(self):
        path = 'src/glob[1].txt'
        sibling = 'src/glob1.txt'
        self.write(path, 'baseline literal\n')
        self.write(sibling, 'baseline sibling\n')
        self.write('.gitattributes', '*.txt diff=hostile\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Literal paths baseline')
        self.write(path, 'historical literal\n')
        self.write(sibling, 'historical sibling\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Historical comparison')
        self.write(path, 'current literal\n')
        self.write(sibling, 'current sibling\n')
        helper = self.directory / 'render-helper.py'
        marker = self.directory / 'render-helper-ran'
        helper.write_text(f'import pathlib\npathlib.Path({str(marker)!r}).touch()\n')
        command = f'"{sys.executable}" "{helper}"'
        self.git('config', 'diff.external', command)
        self.git('config', 'diff.hostile.textconv', command)
        self.git('config', 'core.pager', command)
        self.git('config', 'color.ui', 'always')
        self.git('config', 'diff.relative', 'true')
        manifest = self.manifest(
            original_scope=[path],
            round_scope=[path],
            groups=[self.group('g1', [path])],
        )
        self.validate(manifest)
        packet = json.loads(
            self.cli(
                'render',
                '--manifest',
                self.manifest_path,
                '--group',
                'g1',
            ).stdout
        )
        for key, expected, absent in (
            ('original_diff', '+historical literal', '+current literal'),
            ('current_diff', '+current literal', '+historical literal'),
        ):
            with self.subTest(key=key):
                result = subprocess.run(
                    packet[key],
                    cwd=self.repo,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertNotIn(absent, result.stdout)
                self.assertNotIn('sibling', result.stdout)
                self.assertNotIn('\x1b[', result.stdout)
                self.assertFalse(marker.exists())

    def test_scoped_untracked_counts_full_lines(self):
        self.write('docs/big.md', lines(3100))
        manifest = self.manifest(
            original_scope=['src/alpha.py', 'src/beta.py', 'docs/big.md'],
            round_scope=['src/alpha.py', 'src/beta.py', 'docs/big.md'],
            scoped_untracked=['docs/big.md'],
            groups=[self.group('g1', ['src/alpha.py', 'src/beta.py', 'docs/big.md'])],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('3000', result['error'])
        manifest['groups'] = [
            self.group('g1', ['src/alpha.py', 'src/beta.py']),
            self.group('g2', ['docs/big.md']),
        ]
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_added_path_with_reason(self):
        self.write('src/gamma.py', lines(2))
        manifest = self.manifest(
            round_scope=['src/alpha.py', 'src/beta.py', 'src/gamma.py'],
            added_paths=[
                {'path': 'src/gamma.py', 'reason': 'fix required another path'}
            ],
            groups=[self.group('g1', ['src/alpha.py', 'src/beta.py', 'src/gamma.py'])],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)
        manifest['added_paths'] = [{'path': 'src/gamma.py', 'reason': ''}]
        result = self.validate(manifest, expected=2)
        self.assertIn('reason', result['error'])

    def test_every_hunk_counts_toward_the_line_limit(self):
        self.write('src/alpha.py', lines(3200))
        self.git('add', '.')
        self.git('commit', '-qm', 'large fixture')
        path = self.repo / 'src/alpha.py'
        modified = [f'line {number}' for number in range(3200)]
        for number in range(100, 900):
            modified[number] = f'changed {number}'
        for number in range(1800, 2600):
            modified[number] = f'changed {number}'
        path.write_text('\n'.join(modified) + '\n')
        result = self.validate(self.manifest(), expected=2)
        self.assertIn('3000', result['error'])

    def test_render_is_deterministic_and_complete(self):
        self.write('docs/new file.md', lines(5))
        manifest = self.manifest(
            round_kind='targeted-correctness',
            original_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            round_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            scoped_untracked=['docs/new file.md'],
            groups=[
                self.group('g1', ['src/alpha.py', 'src/beta.py']),
                self.group('g2', ['docs/new file.md']),
            ],
            acceptance=[
                self.criterion('A1'),
                self.criterion('A2', group=None, evidence=['round 1 reviewer g1: met']),
            ],
        )
        self.validate(manifest)
        first = self.cli('render', '--manifest', self.manifest_path, '--group', 'g1')
        second = self.cli('render', '--manifest', self.manifest_path, '--group', 'g1')
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        packet = json.loads(first.stdout)
        self.assertEqual(
            set(packet),
            {
                'group_id',
                'manifest_path',
                'round_kind',
                'assigned_paths',
                'original_diff',
                'current_diff',
                'scoped_untracked',
                'constraints',
                'criteria',
                'carried_evidence',
            },
        )
        self.assertEqual(packet['group_id'], 'g1')
        self.assertEqual(packet['manifest_path'], str(self.manifest_path))
        self.assertEqual(packet['assigned_paths'], ['src/alpha.py', 'src/beta.py'])
        self.assertEqual(
            packet['current_diff'],
            [
                'git',
                '--no-pager',
                '--literal-pathspecs',
                'diff',
                '--no-ext-diff',
                '--no-textconv',
                '--no-color',
                '--no-relative',
                '--find-renames=50%',
                '--diff-algorithm=myers',
                '--indent-heuristic',
                '--ignore-submodules=none',
                '-l0',
                'HEAD',
                '--',
                'src/alpha.py',
                'src/beta.py',
            ],
        )
        self.assertEqual(packet['scoped_untracked'], [])
        self.assertEqual(packet['constraints'], ['constraints/limits.md'])
        self.assertEqual([criterion['id'] for criterion in packet['criteria']], ['A1'])
        self.assertEqual(
            [criterion['id'] for criterion in packet['carried_evidence']], ['A2']
        )
        untracked = self.cli(
            'render', '--manifest', self.manifest_path, '--group', 'g2'
        )
        self.assertEqual(
            json.loads(untracked.stdout)['scoped_untracked'], ['docs/new file.md']
        )

    def test_context_pack_validates_and_renders(self):
        pack = str((self.directory / 'g1 pack.txt').resolve())
        manifest = self.manifest(
            groups=[self.group('g1', ['src/alpha.py', 'src/beta.py'], pack=pack)]
        )
        self.assertEqual(self.validate(manifest)['valid'], True)
        result = self.cli('render', '--manifest', self.manifest_path, '--group', 'g1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['context_pack'], pack)

    def test_relative_context_pack_is_rejected(self):
        manifest = self.manifest(
            groups=[
                self.group('g1', ['src/alpha.py', 'src/beta.py'], pack='packs/g1.txt')
            ]
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('context_pack', result['error'])

    def test_render_without_context_pack_omits_the_field(self):
        self.validate(self.manifest())
        result = self.cli('render', '--manifest', self.manifest_path, '--group', 'g1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('context_pack', json.loads(result.stdout))

    def test_render_unknown_group_is_rejected(self):
        self.validate(self.manifest())
        result = self.cli('render', '--manifest', self.manifest_path, '--group', 'nope')
        self.assertEqual(result.returncode, 2)
        self.assertIn('unknown group', json.loads(result.stdout)['error'])

    def test_init_output_validates_for_every_round_kind(self):
        for kind, criterion in (
            ('initial-correctness', self.criterion_input('A1', group='g1')),
            (
                'targeted-correctness',
                self.criterion_input('A1', paths=['src/alpha.py']),
            ),
            (
                'post-exit-correctness',
                self.criterion_input('A1', paths=['src/beta.py']),
            ),
            (
                'final-style',
                self.criterion_input('A1', evidence=['round 1 reviewer g1: met']),
            ),
        ):
            with self.subTest(kind=kind):
                manifest = self.init(
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    kind,
                    '--group',
                    'g1=src/alpha.py,src/beta.py',
                    '--constraints',
                    json.dumps(['constraints/limits.md']),
                    '--acceptance',
                    json.dumps([criterion]),
                )
                self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_synthesizes_baseline_diffs_per_group(self):
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/beta.py',
        )
        self.assertEqual(
            {group['id']: group['paths'] for group in manifest['groups']},
            {'g1': ['src/alpha.py'], 'g2': ['src/beta.py']},
        )
        for group in manifest['groups']:
            for key in ('original_diff', 'current_diff'):
                self.assertEqual(
                    group[key], ['git', 'diff', 'HEAD', '--', *group['paths']]
                )
        self.assertEqual(self.validate(manifest)['valid'], True)
        self.git('add', '.')
        self.git('commit', '-qm', 'Baseline point')
        self.write('src/alpha.py', lines(6))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--baseline',
            'HEAD~1',
        )
        for group in manifest['groups']:
            for key in ('original_diff', 'current_diff'):
                self.assertEqual(
                    group[key], ['git', 'diff', 'HEAD~1', '--', *group['paths']]
                )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_carries_added_paths_into_the_round_scope(self):
        self.write('src/gamma.py', lines(2))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--added',
            json.dumps({'src/gamma.py': 'fix required another path'}),
            '--group',
            'g1=src/alpha.py,src/beta.py,src/gamma.py',
        )
        self.assertEqual(
            manifest['added_paths'],
            [{'path': 'src/gamma.py', 'reason': 'fix required another path'}],
        )
        self.assertEqual(
            manifest['round_scope'], ['src/alpha.py', 'src/beta.py', 'src/gamma.py']
        )
        self.assertIn('src/gamma.py', manifest['scoped_untracked'])
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_refuses_an_added_path_already_in_scope(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--added',
            json.dumps({'src/alpha.py': 'fix required another path'}),
            expected=2,
        )
        self.assertIn('already in original scope', result['error'])

    def test_init_derives_scoped_untracked_from_git(self):
        self.write('.gitignore', 'ignored/\n')
        self.write('ignored/note.md', lines(10))
        self.write('docs/new file.md', lines(5))
        manifest = self.init(
            '--scope-from',
            json.dumps(
                ['src/alpha.py', 'src/beta.py', 'docs/new file.md', 'ignored/note.md']
            ),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
        )
        self.assertEqual(manifest['scoped_untracked'], ['docs/new file.md'])
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_accepts_an_untracked_directory_symlink_as_a_zero_line_scope_path(
        self,
    ):
        os.symlink('src', self.repo / 'skills-link')
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'skills-link']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py,skills-link',
        )
        self.assertEqual(manifest['scoped_untracked'], ['skills-link'])
        self.assertEqual(
            manifest['round_scope'], ['skills-link', 'src/alpha.py', 'src/beta.py']
        )
        self.assertEqual(
            manifest['groups'][0]['paths'],
            ['src/alpha.py', 'src/beta.py', 'skills-link'],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_refuses_a_scope_path_present_nowhere_in_the_repository(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/typo.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/typo.py',
            expected=2,
        )
        self.assertIn('does not exist', result['error'])
        self.assertIn('src/typo.py', result['error'])

    def test_init_allows_a_scope_path_tracked_at_head_but_deleted_in_the_worktree(self):
        self.git('rm', '-qf', 'src/beta.py')
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/beta.py',
        )
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [['src/alpha.py'], ['src/beta.py']],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_allows_a_scope_path_deleted_after_the_review_baseline(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Review baseline')
        baseline = self.git('rev-parse', 'HEAD').decode().strip()
        self.git('rm', '-qf', 'src/beta.py')
        self.git('commit', '-qm', 'Remove beta')
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/beta.py',
            '--baseline',
            baseline,
        )
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [['src/alpha.py'], ['src/beta.py']],
        )
        self.assertEqual(
            manifest['groups'][1]['original_diff'],
            ['git', 'diff', baseline, '--', 'src/beta.py'],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_on_an_unborn_branch_resolves_scope_paths_from_the_index(self):
        self.make_unborn_repo()
        self.write('src/alpha.py', lines(3))
        self.write('src/beta.py', lines(4))
        self.git('add', '.')
        empty_tree = self.empty_tree()
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/beta.py',
            '--baseline',
            empty_tree,
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_pair_tests_and_pack_across_directories(self):
        self.write('src/parser.py', lines(30))
        self.write('src/service.py', lines(40))
        self.write('src/service_test.py', lines(12))
        self.write('tests/test_parser.py', lines(10))
        self.write('docs/guide.md', lines(5))
        scope = [
            'docs/guide.md',
            'src/alpha.py',
            'src/beta.py',
            'src/parser.py',
            'src/service.py',
            'src/service_test.py',
            'tests/test_parser.py',
        ]
        manifest = self.init(
            '--scope-from',
            json.dumps(scope),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps(
                [
                    self.criterion_input('A1', paths=['src/alpha.py', 'src/beta.py']),
                    self.criterion_input('A2', paths=['tests/test_parser.py']),
                ]
            ),
        )
        assigned = [path for group in manifest['groups'] for path in group['paths']]
        self.assertEqual(sorted(assigned), sorted(scope))
        self.assertEqual(len(assigned), len(set(assigned)))
        owners = {
            path: group['id'] for group in manifest['groups'] for path in group['paths']
        }
        self.assertEqual(owners['src/parser.py'], owners['tests/test_parser.py'])
        self.assertEqual(owners['src/service.py'], owners['src/service_test.py'])
        self.assertEqual(owners['src/alpha.py'], owners['src/beta.py'])
        self.assertEqual(owners['src/alpha.py'], owners['docs/guide.md'])
        self.assertTrue(all(len(group['paths']) <= 24 for group in manifest['groups']))
        self.assertEqual(
            manifest['scoped_untracked'],
            sorted(
                path for path in scope if path not in ('src/alpha.py', 'src/beta.py')
            ),
        )
        self.assertEqual(
            [criterion['group'] for criterion in manifest['acceptance']],
            [owners['src/alpha.py'], owners['tests/test_parser.py']],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_pack_25_directories_into_two_groups(self):
        paths = [f'dir_{number:02d}/file.py' for number in range(25)]
        for path in paths:
            self.write(path, lines(25))
        manifest = self.init(
            '--scope-from',
            json.dumps(paths),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
        )
        self.assertEqual([len(group['paths']) for group in manifest['groups']], [24, 1])
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [paths[:24], paths[24:]],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_pack_7_directories_of_1000_lines_into_three_groups(self):
        paths = [f'dir_{number:02d}/file.py' for number in range(7)]
        for path in paths:
            self.write(path, lines(1000))
        manifest = self.init(
            '--scope-from',
            json.dumps(paths),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
        )
        self.assertEqual(
            [len(group['paths']) for group in manifest['groups']], [3, 3, 1]
        )
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [paths[:3], paths[3:6], paths[6:]],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_respect_line_limits(self):
        self.write('src/big.py', lines(2000))
        self.write('src/huge.py', lines(3500))
        self.write('src/mid.py', lines(800))
        self.write('src/small.py', lines(400))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/big.py', 'src/huge.py', 'src/mid.py', 'src/small.py']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps([self.criterion_input('A1', paths=['src/small.py'])]),
        )
        self.assertEqual(
            sorted(sorted(group['paths']) for group in manifest['groups']),
            [['src/big.py'], ['src/huge.py'], ['src/mid.py', 'src/small.py']],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_respect_the_file_limit(self):
        paths = [f'src/module {number}.py' for number in range(25)]
        for path in paths:
            self.write(path, lines(25))
        manifest = self.init(
            '--scope-from',
            json.dumps(paths),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps([self.criterion_input('A1', paths=['src/module 0.py'])]),
        )
        self.assertEqual(
            sorted(len(group['paths']) for group in manifest['groups']), [1, 24]
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_refuses_a_path_assigned_to_two_groups(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/alpha.py,src/beta.py',
            expected=2,
        )
        self.assertIn('more than one group', result['error'])

    def test_init_accepts_spaces_around_group_path_parts(self):
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py, src/beta.py',
        )
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [['src/alpha.py', 'src/beta.py']],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_refuses_an_empty_group_path_part(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,',
            expected=2,
        )
        self.assertIn('--group', result['error'])
        self.assertIn('g1=src/alpha.py,', result['error'])

    def test_init_refuses_explicit_groups_over_the_line_limit(self):
        self.write('src/alpha.py', lines(2400))
        self.write('src/beta.py', lines(700))
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            expected=2,
        )
        self.assertIn('3000', result['error'])

    def test_init_refuses_acceptance_round_kind_mismatches(self):
        carried = self.criterion_input('A1', evidence=['round 1 reviewer g1: met'])
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--acceptance',
            json.dumps([carried]),
            expected=2,
        )
        self.assertIn('initial correctness', result['error'])
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'final-style',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--acceptance',
            json.dumps([self.criterion_input('A1', group='g1')]),
            expected=2,
        )
        self.assertIn('final style', result['error'])

    def test_init_refuses_a_criterion_naming_an_unknown_group(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--acceptance',
            json.dumps([self.criterion_input('A1', group='g2')]),
            expected=2,
        )
        self.assertIn('unknown owning group', result['error'])

    def test_init_accepts_criterion_paths_spanning_groups(self):
        self.write('docs/new file.md', lines(2000))
        self.write('src/alpha.py', lines(2000))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'docs/new file.md']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps(
                [self.criterion_input('A1', paths=['src/alpha.py', 'docs/new file.md'])]
            ),
        )
        self.assertEqual(manifest['acceptance'][0]['group'], ['g1', 'g2'])
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_exclude_keeps_the_lockfile_in_original_scope_only(self):
        self.write('composer.lock', lines(2))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'composer.lock']),
            '--round-kind',
            'initial-correctness',
            '--exclude',
            json.dumps(['composer.lock']),
            '--group',
            'g1=src/alpha.py,src/beta.py',
        )
        self.assertEqual(
            manifest['original_scope'], ['composer.lock', 'src/alpha.py', 'src/beta.py']
        )
        self.assertEqual(manifest['excluded'], ['composer.lock'])
        self.assertEqual(manifest['round_scope'], ['src/alpha.py', 'src/beta.py'])
        self.assertEqual(
            [group['paths'] for group in manifest['groups']],
            [['src/alpha.py', 'src/beta.py']],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_validate_rejects_an_excluded_path_in_the_round_scope(self):
        result = self.validate(self.manifest(excluded=['src/alpha.py']), expected=2)
        self.assertIn('round scope', result['error'])

    def test_validate_rejects_an_excluded_scoped_untracked_path(self):
        self.write('docs/new file.md', lines(5))
        manifest = self.manifest(
            original_scope=['src/alpha.py', 'src/beta.py', 'docs/new file.md'],
            excluded=['docs/new file.md'],
            scoped_untracked=['docs/new file.md'],
        )
        result = self.validate(manifest, expected=2)
        self.assertIn('scoped untracked', result['error'])

    def test_validate_rejects_an_excluded_path_outside_the_original_scope(self):
        result = self.validate(self.manifest(excluded=['src/typo.py']), expected=2)
        self.assertIn('original scope', result['error'])

    def test_init_exclude_drops_an_untracked_generated_path(self):
        self.write('pnpm-lock.yaml', lines(2))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'pnpm-lock.yaml']),
            '--round-kind',
            'initial-correctness',
            '--exclude',
            json.dumps(['pnpm-lock.yaml']),
            '--auto-groups',
        )
        self.assertEqual(manifest['excluded'], ['pnpm-lock.yaml'])
        self.assertEqual(manifest['scoped_untracked'], [])
        self.assertEqual(manifest['round_scope'], ['src/alpha.py', 'src/beta.py'])
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_refuses_an_excluded_path_outside_the_scope(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--exclude',
            json.dumps(['composer.lock']),
            '--group',
            'g1=src/alpha.py,src/beta.py',
            expected=2,
        )
        self.assertIn('--scope-from', result['error'])

    def test_init_refuses_an_excluded_added_path(self):
        self.write('src/gamma.py', lines(2))
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--added',
            json.dumps({'src/gamma.py': 'fix required another path'}),
            '--exclude',
            json.dumps(['src/gamma.py']),
            '--group',
            'g1=src/alpha.py,src/beta.py',
            expected=2,
        )
        self.assertIn('added', result['error'])

    def test_init_refuses_exclusions_that_empty_the_scope(self):
        self.write('composer.lock', lines(2))
        result = self.init(
            '--scope-from',
            json.dumps(['composer.lock']),
            '--round-kind',
            'initial-correctness',
            '--exclude',
            json.dumps(['composer.lock']),
            '--auto-groups',
            expected=2,
        )
        self.assertIn('empty the scope', result['error'])

    def test_init_distinguishes_an_empty_scope_from_exclusions_emptying_it(self):
        result = self.init(
            '--scope-from',
            json.dumps([]),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            expected=2,
        )
        self.assertIn('empty scope', result['error'])
        self.assertNotIn('exclusions', result['error'])
        self.write('composer.lock', lines(2))
        result = self.init(
            '--scope-from',
            json.dumps(['composer.lock']),
            '--round-kind',
            'initial-correctness',
            '--exclude',
            json.dumps(['composer.lock']),
            '--auto-groups',
            expected=2,
        )
        self.assertIn('exclusions empty the scope', result['error'])

    def test_init_json_flags_accept_file_inputs(self):
        self.write('src/gamma.py', lines(2))
        scope = self.directory / 'scope input.json'
        added = self.directory / 'added input.json'
        constraints = self.directory / 'constraints input.json'
        acceptance = self.directory / 'acceptance input.json'
        scope_json = json.dumps(['src/alpha.py', 'src/beta.py'])
        added_json = json.dumps({'src/gamma.py': 'fix required another path'})
        constraints_json = json.dumps(['constraints/limits.md'])
        acceptance_json = json.dumps([self.criterion_input('A1', group='g1')])
        scope.write_text(scope_json + '\n')
        added.write_text(added_json + '\n')
        constraints.write_text(constraints_json + '\n')
        acceptance.write_text(acceptance_json + '\n')
        inline = self.init(
            '--scope-from',
            scope_json,
            '--added',
            added_json,
            '--constraints',
            constraints_json,
            '--acceptance',
            acceptance_json,
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py,src/gamma.py',
        )
        from_files = self.init(
            '--scope-from',
            f'@{scope}',
            '--added',
            f'@{added}',
            '--constraints',
            f'@{constraints}',
            '--acceptance',
            f'@{acceptance}',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py,src/gamma.py',
        )
        self.assertEqual(
            {key: value for key, value in from_files.items() if key != 'run'},
            {key: value for key, value in inline.items() if key != 'run'},
        )

    def test_init_file_inputs_share_the_inline_validation(self):
        scope = self.directory / 'scope input.json'
        scope.write_text(json.dumps(['src/../alpha.py']))
        from_file = self.init(
            '--scope-from',
            f'@{scope}',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        inline = self.init(
            '--scope-from',
            json.dumps(['src/../alpha.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        self.assertEqual(from_file['error'], inline['error'])

    def test_init_rejects_an_unreadable_file_input(self):
        missing = self.directory / 'missing input.json'
        result = self.init(
            '--scope-from',
            f'@{missing}',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        self.assertIn('--scope-from', result['error'])
        self.assertIn(str(missing), result['error'])

    def test_init_rejects_a_non_utf8_file_input(self):
        binary = self.directory / 'added binary.json'
        binary.write_bytes(b'\xff\xfe[')
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--added',
            f'@{binary}',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        self.assertIn('--added', result['error'])
        self.assertIn(str(binary), result['error'])

    def test_init_rejects_invalid_json_in_a_file_input(self):
        broken = self.directory / 'broken input.json'
        broken.write_text('not json')
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--added',
            f'@{broken}',
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        self.assertIn('--added', result['error'])
        self.assertIn(str(broken), result['error'])

    def test_init_help_documents_the_acceptance_contract(self):
        result = self.cli('init', '--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('id, text, source, group, evidence', result.stdout)
        self.assertIn('an owning group or carries evidence', result.stdout)
        self.assertIn('assigns every criterion', result.stdout)
        self.assertIn('assigns none', result.stdout)

    def test_init_followup_narrows_round_scope_from_group_union(self):
        self.write('docs/extra.md', lines(3))
        self.write('src/gamma.py', lines(2))
        for kind in ('targeted-correctness', 'post-exit-correctness', 'final-style'):
            with self.subTest(kind=kind):
                manifest = self.init(
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py', 'docs/extra.md']),
                    '--added',
                    json.dumps({'src/gamma.py': 'fix required another path'}),
                    '--round-kind',
                    kind,
                    '--group',
                    'g1=src/alpha.py,src/gamma.py',
                )
                self.assertEqual(
                    manifest['original_scope'],
                    ['docs/extra.md', 'src/alpha.py', 'src/beta.py'],
                )
                self.assertEqual(
                    manifest['round_scope'], ['src/alpha.py', 'src/gamma.py']
                )
                self.assertEqual(manifest['scoped_untracked'], ['src/gamma.py'])
                self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_initial_round_refuses_implicit_group_narrowing(self):
        result = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            expected=2,
        )
        self.assertIn('src/beta.py', result['error'])

    def test_init_followup_preserves_group_validation_errors(self):
        self.write('composer.lock', lines(2))
        out_of_scope = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py,src/typo.py',
            expected=2,
        )
        self.assertIn('assigned paths outside the round scope', out_of_scope['error'])
        self.assertIn('src/typo.py', out_of_scope['error'])
        excluded_group = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'composer.lock']),
            '--exclude',
            json.dumps(['composer.lock']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py,composer.lock',
            expected=2,
        )
        self.assertIn('assigned paths outside the round scope', excluded_group['error'])
        self.assertIn('composer.lock', excluded_group['error'])
        duplicate = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py',
            '--group',
            'g2=src/alpha.py',
            expected=2,
        )
        self.assertIn('more than one group', duplicate['error'])

    def test_init_round_scope_narrows_auto_groups_and_supports_file_input(self):
        self.write('docs/extra.md', lines(3))
        round_scope_file = self.directory / 'round scope.json'
        round_scope_json = json.dumps(['src/alpha.py'])
        round_scope_file.write_text(round_scope_json + '\n')
        inline = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'docs/extra.md']),
            '--round-kind',
            'targeted-correctness',
            '--round-scope',
            round_scope_json,
            '--auto-groups',
        )
        from_file = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'docs/extra.md']),
            '--round-kind',
            'targeted-correctness',
            '--round-scope',
            f'@{round_scope_file}',
            '--auto-groups',
        )
        self.assertEqual(
            {key: value for key, value in from_file.items() if key != 'run'},
            {key: value for key, value in inline.items() if key != 'run'},
        )
        self.assertEqual(
            inline['original_scope'],
            ['docs/extra.md', 'src/alpha.py', 'src/beta.py'],
        )
        self.assertEqual(inline['round_scope'], ['src/alpha.py'])
        self.assertEqual(inline['scoped_untracked'], [])
        self.assertEqual(
            [group['paths'] for group in inline['groups']], [['src/alpha.py']]
        )
        self.assertEqual(self.validate(inline)['valid'], True)

    def test_init_round_scope_validation_errors(self):
        self.write('composer.lock', lines(2))
        cases = (
            (
                'initial round rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'initial-correctness',
                    '--round-scope',
                    json.dumps(['src/alpha.py']),
                    '--auto-groups',
                ],
                'initial correctness round cannot narrow --round-scope',
            ),
            (
                'empty round scope rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'targeted-correctness',
                    '--round-scope',
                    json.dumps([]),
                    '--auto-groups',
                ],
                'empty round scope',
            ),
            (
                'excluded path in round scope rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py', 'composer.lock']),
                    '--exclude',
                    json.dumps(['composer.lock']),
                    '--round-kind',
                    'targeted-correctness',
                    '--round-scope',
                    json.dumps(['src/alpha.py', 'composer.lock']),
                    '--auto-groups',
                ],
                'excluded path inside --round-scope',
            ),
            (
                'out of scope path rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'targeted-correctness',
                    '--round-scope',
                    json.dumps(['src/alpha.py', 'src/typo.py']),
                    '--auto-groups',
                ],
                'outside eligible scope',
            ),
            (
                'invalid path rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'targeted-correctness',
                    '--round-scope',
                    json.dumps(['../outside.py']),
                    '--auto-groups',
                ],
                'invalid --round-scope',
            ),
            (
                'explicit group missing round-scope path rejected',
                [
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'targeted-correctness',
                    '--round-scope',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--group',
                    'g1=src/alpha.py',
                ],
                'scoped paths without a group assignment',
            ),
        )
        for name, arguments, expected_error in cases:
            with self.subTest(name=name):
                result = self.init(*arguments, expected=2)
                self.assertIn(expected_error, result['error'])

    def test_init_accepts_stored_manifest_criterion_objects(self):
        stored = [
            self.criterion('A1', group='g1', evidence=[]),
            self.criterion('A2', group=None, evidence=['round 1 reviewer g1: met']),
            {
                'id': 'A3',
                'text': 'criterion A3 text',
                'source': 'plan: acceptance',
                'group': None,
                'paths': ['src/alpha.py'],
                'evidence': [],
            },
        ]
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--group',
            'g1=src/alpha.py',
            '--acceptance',
            json.dumps(stored),
        )
        self.assertEqual(
            [
                (entry['id'], entry['group'], entry['evidence'])
                for entry in manifest['acceptance']
            ],
            [
                ('A1', 'g1', []),
                ('A2', None, ['round 1 reviewer g1: met']),
                ('A3', 'g1', []),
            ],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_init_rejects_criteria_with_zero_or_multiple_active_bindings(self):
        cases = (
            ('no binding', self.criterion_input('A1')),
            (
                'group and evidence',
                self.criterion('A1', group='g1', evidence=['round 1: met']),
            ),
            (
                'group and paths',
                self.criterion_input('A1', group='g1', paths=['src/alpha.py']),
            ),
            (
                'paths and evidence',
                self.criterion_input(
                    'A1', paths=['src/alpha.py'], evidence=['round 1: met']
                ),
            ),
        )
        for name, entry in cases:
            with self.subTest(name=name):
                result = self.init(
                    '--scope-from',
                    json.dumps(['src/alpha.py', 'src/beta.py']),
                    '--round-kind',
                    'targeted-correctness',
                    '--group',
                    'g1=src/alpha.py',
                    '--acceptance',
                    json.dumps([entry]),
                    expected=2,
                )
                self.assertIn(
                    'expected one of group, paths, or evidence', result['error']
                )

    def test_auto_groups_pair_pure_rename_across_directories_with_small_edit(self):
        old, new = 'src/renamed_from.py', 'moved/renamed_to.py'
        self.write(old, lines(1400))
        self.git('add', '.')
        self.git('commit', '-qm', 'Pure rename baseline')
        (self.repo / 'moved').mkdir()
        self.git('mv', old, new)
        self.write('src/alpha.py', lines(200))
        self.write('src/beta.py', lines(2900))
        manifest = self.init(
            '--scope-from',
            json.dumps([old, new, 'src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
        )
        owners = {
            path: group['id'] for group in manifest['groups'] for path in group['paths']
        }
        self.assertEqual(owners[old], owners[new])
        self.assertEqual(owners[old], owners['src/alpha.py'])
        self.assertNotEqual(owners[old], owners['src/beta.py'])
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_current_baseline_and_cached_set_distinct_original_and_current_diffs(self):
        self.git('add', 'src/alpha.py', 'src/beta.py')
        self.git('commit', '-qm', 'Second baseline')
        self.write('src/alpha.py', lines(8))
        self.git('add', 'src/alpha.py')
        self.write('src/alpha.py', lines(12))

        by_head = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--baseline',
            'HEAD~1',
            '--current-baseline',
            'HEAD',
            '--group',
            'g1=src/alpha.py,src/beta.py',
        )
        self.assertEqual(
            by_head['groups'][0]['original_diff'],
            ['git', 'diff', 'HEAD~1', '--', 'src/alpha.py', 'src/beta.py'],
        )
        self.assertEqual(
            by_head['groups'][0]['current_diff'],
            ['git', 'diff', 'HEAD', '--', 'src/alpha.py', 'src/beta.py'],
        )
        self.assertTrue(self.validate(by_head)['valid'])

        cached = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'targeted-correctness',
            '--baseline',
            'HEAD~1',
            '--current-baseline=--cached',
            '--group',
            'g1=src/alpha.py,src/beta.py',
        )
        self.assertEqual(
            cached['groups'][0]['current_diff'],
            ['git', 'diff', '--cached', '--', 'src/alpha.py', 'src/beta.py'],
        )
        self.assertTrue(self.validate(cached)['valid'])

    def test_init_context_pack_attaches_and_validates(self):
        pack = str((self.directory / 'pack.txt').resolve())
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--context-pack',
            f'g1={pack}',
        )
        self.assertEqual(manifest['groups'][0]['context_pack'], pack)
        self.assertTrue(self.validate(manifest)['valid'])
        packet = json.loads(
            self.cli('render', '--manifest', self.manifest_path, '--group', 'g1').stdout
        )
        self.assertEqual(packet['context_pack'], pack)

        for spec, fragment in (
            ('g1', 'invalid --context-pack'),
            ('g2=/abs/pack.txt', 'unknown group'),
            ('g1=relative.txt', 'context_pack'),
        ):
            with self.subTest(spec=spec):
                result = self.init(
                    '--scope-from',
                    json.dumps(['src/alpha.py']),
                    '--round-kind',
                    'initial-correctness',
                    '--group',
                    'g1=src/alpha.py',
                    '--context-pack',
                    spec,
                    expected=2,
                )
                self.assertIn(fragment, result['error'])

        dup = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py',
            '--context-pack',
            f'g1={pack}',
            '--context-pack',
            f'g1={pack}',
            expected=2,
        )
        self.assertIn('duplicate --context-pack', dup['error'])

    def test_auto_groups_pair_tests_with_the_same_package_implementation(self):
        self.write('pkg_a/scripts/metrics.py', lines(1600))
        self.write('pkg_b/scripts/_policy/metrics.py', lines(1600))
        self.write('pkg_a/tests/test_metrics.py', lines(10))
        scope = [
            'pkg_a/scripts/metrics.py',
            'pkg_a/tests/test_metrics.py',
            'pkg_b/scripts/_policy/metrics.py',
        ]
        manifest = self.init(
            '--scope-from',
            json.dumps(scope),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps(
                [self.criterion_input('A1', paths=['pkg_a/tests/test_metrics.py'])]
            ),
        )
        owners = {
            path: group['id'] for group in manifest['groups'] for path in group['paths']
        }
        self.assertEqual(
            owners['pkg_a/tests/test_metrics.py'],
            owners['pkg_a/scripts/metrics.py'],
        )
        self.assertNotEqual(
            owners['pkg_a/tests/test_metrics.py'],
            owners['pkg_b/scripts/_policy/metrics.py'],
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_auto_groups_rejects_ambiguous_test_pairing(self):
        self.write('pkg_a/foo.py', 'a = 1\n')
        self.write('pkg_b/foo.py', 'b = 2\n')
        self.write('tests/test_foo.py', 'assert True\n')
        result = self.init(
            '--scope-from',
            json.dumps(['pkg_a/foo.py', 'pkg_b/foo.py', 'tests/test_foo.py']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            expected=2,
        )
        self.assertIn('multiple implementation files', result['error'])

    def test_group_and_auto_groups_are_mutually_exclusive(self):
        both = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--auto-groups',
            expected=2,
        )
        self.assertIn('not both', both['error'])
        neither = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py']),
            '--round-kind',
            'initial-correctness',
            expected=2,
        )
        self.assertIn(
            'expected --group specifications or --auto-groups', neither['error']
        )

    def test_duplicate_entries_and_invalid_run_ids_are_rejected(self):
        for field, value, fragment in (
            (
                'original_scope',
                ['src/alpha.py', 'src/alpha.py', 'src/beta.py'],
                'duplicate paths',
            ),
            (
                'round_scope',
                ['src/alpha.py', 'src/alpha.py', 'src/beta.py'],
                'duplicate paths',
            ),
            (
                'constraints',
                ['constraints/limits.md', 'constraints/limits.md'],
                'duplicate paths',
            ),
            (
                'added_paths',
                [
                    {'path': 'src/gamma.py', 'reason': 'r1'},
                    {'path': 'src/gamma.py', 'reason': 'r2'},
                ],
                'duplicate added path',
            ),
            (
                'groups',
                [self.group('g1', ['src/alpha.py']), self.group('g1', ['src/beta.py'])],
                'duplicate group id',
            ),
            (
                'acceptance',
                [self.criterion('A1'), self.criterion('A1')],
                'duplicate criterion id',
            ),
        ):
            with self.subTest(field=field):
                if field == 'added_paths':
                    self.write('src/gamma.py', 'x = 1\n')
                manifest = self.manifest(**{field: value})
                self.assertIn(fragment, self.validate(manifest, expected=2)['error'])

        for bad_run in ('', 123, 'bad\x00run', None):
            with self.subTest(run=bad_run):
                manifest = self.manifest(run=bad_run)
                self.assertIn(
                    'invalid run id', self.validate(manifest, expected=2)['error']
                )

    def test_balanced_partition_paths_balances_weights(self):
        scripts_dir = str(SCRIPT.resolve().parent)
        sys.path.insert(0, scripts_dir)
        try:
            from _flow.manifest_core import partition_paths
        finally:
            if sys.path[0] == scripts_dir:
                sys.path.pop(0)
        units = [['a.py'], ['b.py'], ['c.py'], ['d.py']]
        counts = {'a.py': 2000, 'b.py': 2000, 'c.py': 900, 'd.py': 900}
        balanced = partition_paths(units, counts, balanced=True)
        group_weights = sorted(sum(counts[p] for p in grp) for grp in balanced)
        self.assertEqual(group_weights, [2900, 2900])

    def test_init_accepts_external_constraint_paths(self):
        external_constraint = self.directory / 'external-rules.md'
        external_constraint.write_text('# External constraint\n', encoding='utf-8')
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py']),
            '--round-kind',
            'initial-correctness',
            '--group',
            'g1=src/alpha.py,src/beta.py',
            '--constraints',
            json.dumps([str(external_constraint), 'constraints/limits.md']),
        )
        self.assertEqual(
            manifest['constraints'],
            sorted(['constraints/limits.md', str(external_constraint)]),
        )
        self.assertEqual(self.validate(manifest)['valid'], True)

    def test_render_multigroup_criterion_renders_in_both_groups_and_owning_groups_guards(
        self,
    ):
        self.write('docs/new file.md', lines(2000))
        self.write('src/alpha.py', lines(2000))
        manifest = self.init(
            '--scope-from',
            json.dumps(['src/alpha.py', 'src/beta.py', 'docs/new file.md']),
            '--round-kind',
            'initial-correctness',
            '--auto-groups',
            '--acceptance',
            json.dumps(
                [self.criterion_input('A1', paths=['src/alpha.py', 'docs/new file.md'])]
            ),
        )
        self.assertEqual(manifest['acceptance'][0]['group'], ['g1', 'g2'])
        self.assertEqual(self.validate(manifest)['valid'], True)
        self.manifest_path.write_text(json.dumps(manifest), encoding='utf-8')

        for gid in ('g1', 'g2'):
            with self.subTest(group=gid):
                rendered = self.cli(
                    'render', '--manifest', self.manifest_path, '--group', gid
                )
                self.assertEqual(
                    rendered.returncode, 0, rendered.stdout + rendered.stderr
                )
                packet = json.loads(rendered.stdout)
                self.assertEqual([c['id'] for c in packet['criteria']], ['A1'])

        scripts_dir = str(SCRIPT.resolve().parent)
        sys.path.insert(0, scripts_dir)
        try:
            from _flow.manifest_core import owning_groups
        finally:
            if sys.path[0] == scripts_dir:
                sys.path.pop(0)

        owner_by_path = {'src/alpha.py': 'g1', 'docs/new file.md': 'g2'}
        self.assertEqual(
            owning_groups('A1', ['docs/new file.md', 'src/alpha.py'], owner_by_path),
            ['g1', 'g2'],
        )
        with self.assertRaises(ValueError):
            owning_groups('A1', [], owner_by_path)
        with self.assertRaises(ValueError):
            owning_groups('A1', ['src/unknown.py'], owner_by_path)


if __name__ == '__main__':
    unittest.main()
