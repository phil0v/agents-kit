import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = (
    Path(__file__).resolve().parents[1] / 'skills/code-reviewer/scripts/review-scope.py'
)
REVIEW_SCOPE_SPEC = importlib.util.spec_from_file_location('review_scope', SCRIPT)
review_scope = importlib.util.module_from_spec(REVIEW_SCOPE_SPEC)
sys.modules['review_scope'] = review_scope
REVIEW_SCOPE_SPEC.loader.exec_module(review_scope)


def lines(count):
    return ''.join(f'line {number}\n' for number in range(count))


def run_git(path, *arguments):
    return subprocess.run(
        ['git', '-C', str(path), *arguments],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def init_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    run_git(path, 'init', '-q')
    run_git(path, 'config', 'user.name', 'Scope Test')
    run_git(path, 'config', 'user.email', 'scope@example.test')
    return path


def reviewable(path, added, deleted):
    return {
        'path': path,
        'status': 'reviewable',
        'reason': None,
        'added': added,
        'deleted': deleted,
        'lines': added + deleted,
    }


def uncounted(path, status, reason):
    return {
        'path': path,
        'status': status,
        'reason': reason,
        'added': None,
        'deleted': None,
        'lines': None,
    }


class ReviewScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.seed = Path(temporary.name) / 'seed'
        (cls.seed / 'src').mkdir(parents=True)
        (cls.seed / 'docs').mkdir(parents=True)
        (cls.seed / 'src/alpha.py').write_text('a1\na2\na3\n')
        (cls.seed / 'src/beta.py').write_text('b1\nb2\n')
        (cls.seed / 'docs/readme.md').write_text('title\n')
        (cls.seed / '.gitignore').write_text('*.ignored\n')
        init_repo(cls.seed)
        run_git(cls.seed, 'add', '.')
        run_git(cls.seed, 'commit', '-qm', 'Initial fixture')

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.repo = self.directory / 'repo with spaces'
        shutil.copytree(self.seed, self.repo)

    def git(self, *arguments):
        return run_git(self.repo, *arguments)

    def write(self, relative, content):
        path = self.repo / relative
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content)
        except PermissionError:
            if not any(part.startswith('.env') for part in path.parts):
                raise
            self.skipTest('environment denies .env file creation')

    def run_cli(self, *arguments, cwd=None, env=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            cwd=cwd or self.directory,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def run_manifest(self, *arguments, cwd=None, use_repo_flag=True, env=None):
        full_args = (
            ['--repo', self.repo, *arguments] if use_repo_flag else list(arguments)
        )
        result = self.run_cli(*full_args, cwd=cwd, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout)

    def assert_error(self, *arguments, env=None):
        result = self.run_cli(*arguments, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertTrue(result.stderr.strip())
        return result.stderr

    def test_clean_worktree_produces_empty_manifest(self):
        manifest = self.run_manifest()
        head = self.git('rev-parse', 'HEAD')
        self.assertEqual(
            manifest,
            {
                'scope': {
                    'mode': 'worktree',
                    'refs': {
                        'from': None,
                        'to': None,
                        'commit': None,
                        'pathspecs': [],
                    },
                    'head': head,
                },
                'files': [],
                'bundles': [],
                'coverage': {
                    'total': 0,
                    'reviewable': 0,
                    'excluded': 0,
                    'blocked': 0,
                    'bundles': 0,
                },
            },
        )

    def test_worktree_defaults_to_cwd_and_counts_staged_unstaged_deleted_and_untracked(
        self,
    ):
        self.write('src/alpha.py', 'a1\nchanged\nadded\n')
        self.write('src/staged.py', lines(4))
        self.git('add', 'src/staged.py')
        (self.repo / 'src/beta.py').unlink()
        self.write('docs/notes.md', lines(5))
        self.write('scratch.ignored', 'ignore me\n')

        explicit = self.run_manifest('--worktree')
        implicit_cwd = self.run_manifest(cwd=self.repo, use_repo_flag=False)
        self.assertEqual(explicit, implicit_cwd)

        self.assertEqual(
            explicit['files'],
            [
                reviewable('docs/notes.md', 5, 0),
                reviewable('src/alpha.py', 2, 2),
                reviewable('src/beta.py', 0, 2),
                reviewable('src/staged.py', 4, 0),
            ],
        )
        self.assertEqual(
            explicit['bundles'],
            [
                {
                    'id': 'bundle-1',
                    'files': ['docs/notes.md'],
                    'file_count': 1,
                    'line_total': 5,
                },
                {
                    'id': 'bundle-2',
                    'files': ['src/alpha.py', 'src/beta.py', 'src/staged.py'],
                    'file_count': 3,
                    'line_total': 10,
                },
            ],
        )
        self.assertEqual(
            explicit['coverage'],
            {
                'total': 4,
                'reviewable': 4,
                'excluded': 0,
                'blocked': 0,
                'bundles': 2,
            },
        )

    def test_unborn_head_lists_staged_additions_and_untracked_files(self):
        self.repo = init_repo(self.directory / 'unborn')
        self.write('src/staged.py', lines(3))
        self.git('add', 'src/staged.py')
        self.write('src/staged.py', lines(5))
        self.write('src/deleted_after_stage.py', lines(2))
        self.git('add', 'src/deleted_after_stage.py')
        (self.repo / 'src/deleted_after_stage.py').unlink()
        self.write('untracked.txt', lines(6))

        manifest = self.run_manifest()
        self.assertIsNone(manifest['scope']['head'])
        self.assertEqual(manifest['scope']['mode'], 'worktree')
        by_path = {entry['path']: entry for entry in manifest['files']}
        self.assertEqual(
            by_path,
            {
                'src/deleted_after_stage.py': reviewable(
                    'src/deleted_after_stage.py', 2, 0
                ),
                'src/staged.py': reviewable('src/staged.py', 5, 0),
                'untracked.txt': reviewable('untracked.txt', 6, 0),
            },
        )

    def test_range_diffs_merge_base_against_to_ref(self):
        base_branch = self.git('rev-parse', '--abbrev-ref', 'HEAD')
        self.git('checkout', '-qb', 'feature')
        self.write('src/feature.py', lines(7))
        self.git('add', 'src/feature.py')
        self.git('commit', '-qm', 'Feature commit')
        self.git('checkout', '-q', base_branch)
        self.write('src/base_only.py', lines(9))
        self.git('add', 'src/base_only.py')
        self.git('commit', '-qm', 'Diverged base commit')

        manifest = self.run_manifest('--from', base_branch, '--to', 'feature')
        self.assertEqual(manifest['scope']['mode'], 'range')
        self.assertEqual(
            manifest['scope']['refs'],
            {
                'from': base_branch,
                'to': 'feature',
                'commit': None,
                'pathspecs': [],
            },
        )
        self.assertEqual(manifest['files'], [reviewable('src/feature.py', 7, 0)])

    def test_commit_mode_handles_parented_and_root_commits(self):
        root_sha = self.git('rev-parse', 'HEAD')
        self.write('src/alpha.py', 'a1\nupdated\n')
        self.git('add', 'src/alpha.py')
        self.git('commit', '-qm', 'Second commit')
        second_sha = self.git('rev-parse', 'HEAD')

        second_manifest = self.run_manifest('--commit', second_sha)
        self.assertEqual(second_manifest['scope']['mode'], 'commit')
        self.assertEqual(
            second_manifest['scope']['refs'],
            {'from': None, 'to': None, 'commit': second_sha, 'pathspecs': []},
        )
        self.assertEqual(second_manifest['files'], [reviewable('src/alpha.py', 1, 2)])

        root_manifest = self.run_manifest('--commit', root_sha)
        by_path = {entry['path']: entry for entry in root_manifest['files']}
        self.assertEqual(
            list(by_path),
            ['.gitignore', 'docs/readme.md', 'src/alpha.py', 'src/beta.py'],
        )
        self.assertEqual(by_path['src/alpha.py']['added'], 3)
        self.assertEqual(by_path['src/alpha.py']['deleted'], 0)
        self.assertEqual(by_path['src/alpha.py']['lines'], 3)

    def test_binary_files_emit_null_counts_and_stay_reviewable(self):
        self.write('assets/tracked.bin', b'\x89PNG\r\n\x1a\n\x00\x01\x02')
        self.git('add', 'assets/tracked.bin')
        self.git('commit', '-qm', 'Add tracked binary')
        bin_commit = self.git('rev-parse', 'HEAD')
        self.write('assets/untracked.bin', b'\x00\xff\xfe\x00')

        worktree_manifest = self.run_manifest()
        self.assertEqual(
            worktree_manifest['files'],
            [uncounted('assets/untracked.bin', 'reviewable', None)],
        )

        commit_manifest = self.run_manifest('--commit', bin_commit)
        self.assertEqual(
            commit_manifest['files'],
            [uncounted('assets/tracked.bin', 'reviewable', None)],
        )

    def test_literal_and_filtering_pathspecs_across_modes(self):
        self.write('src/glob[1].txt', 'clean\n')
        self.write('src/glob1.txt', 'clean sibling\n')
        self.git('add', 'src/glob[1].txt', 'src/glob1.txt')
        self.git('commit', '-qm', 'Add bracketed file')
        commit_sha = self.git('rev-parse', 'HEAD')

        self.write('src/alpha.py', 'a1\na2\na3\na4\n')
        self.write('docs/readme.md', 'title\nmore\n')

        narrowed = self.run_manifest('src/')
        self.assertEqual([f['path'] for f in narrowed['files']], ['src/alpha.py'])
        self.assertEqual(narrowed['scope']['refs']['pathspecs'], ['src/'])

        literal = self.run_manifest('src/glob[1].txt', './src/glob[1].txt')
        self.assertEqual(literal['files'], [reviewable('src/glob[1].txt', 0, 0)])

        commit_literal = self.run_manifest('--commit', commit_sha, 'src/alpha.py')
        self.assertEqual(commit_literal['files'], [reviewable('src/alpha.py', 0, 0)])

    def test_unmatched_pathspecs_and_git_errors_fail_on_stderr_only(self):
        self.write('src/alpha.py', 'a1\nchanged\n')

        for arguments in (
            ('--repo', self.repo, 'src/does-not-exist.py'),
            ('--repo', self.repo, 'src/alpha.py', 'src/missing.py'),
            ('--repo', self.repo, 'docs/'),
            ('--repo', self.repo, '*.nope'),
            ('--repo', self.repo, '--commit', 'nonexistent-ref'),
            ('--repo', self.directory / 'not-a-repo'),
        ):
            with self.subTest(arguments=arguments):
                self.assert_error(*arguments)

        initial_branch = self.git('rev-parse', '--abbrev-ref', 'HEAD')
        self.git('checkout', '--orphan', 'orphan')
        self.git('rm', '-rfq', '.')
        self.write('orphan.txt', 'orphan\n')
        self.git('add', 'orphan.txt')
        self.git('commit', '-qm', 'Orphan root')
        self.assert_error('--repo', self.repo, '--from', 'HEAD', '--to', initial_branch)

    def test_diff_config_isolation_and_special_filenames(self):
        helper = self.directory / 'helper.py'
        marker = self.directory / 'helper-ran'
        helper.write_text(f'import pathlib\npathlib.Path({str(marker)!r}).touch()\n')
        command = f'"{sys.executable}" "{helper}"'
        self.git('config', 'diff.external', command)
        self.git('config', 'diff.hostile.textconv', command)
        self.git('config', 'diff.relative', 'true')
        self.git('config', 'color.ui', 'always')
        self.git('config', 'core.pager', command)
        self.write('.gitattributes', '*.py diff=hostile\n')
        self.write('src/tab\t"name.txt', 'one\ntwo\n')
        self.write('--', 'dash\n')
        self.git('add', '--', '.gitattributes', 'src/tab\t"name.txt', '--')
        self.git('commit', '-qm', 'Special files baseline')
        self.write('src/tab\t"name.txt', 'one\ntwo\nthree\n')
        self.write('--', 'dash\nmore\n')
        self.write('src/alpha.py', 'a1\na2\na3\na4\n')

        manifest = self.run_manifest(cwd=self.repo / 'src', use_repo_flag=False)
        self.assertEqual(
            manifest['files'],
            [
                reviewable('--', 1, 0),
                reviewable('src/alpha.py', 1, 0),
                reviewable('src/tab\t"name.txt', 1, 0),
            ],
        )
        self.assertFalse(marker.exists())

        dash_only = self.run_manifest('--', '--')
        self.assertEqual(dash_only['files'], [reviewable('--', 1, 0)])

    def test_symlink_untracked_and_literal_pathspec_do_not_escape_or_crash(self):
        outside = self.directory / 'outside.txt'
        outside.write_text('secret\n')
        os.symlink(outside, self.repo / 'link.txt')
        manifest = self.run_manifest()
        self.assertEqual(manifest['files'], [reviewable('link.txt', 0, 0)])
        self.assert_error('--repo', self.repo, '../outside.txt')

    def test_default_exclusions_classify_without_line_counting(self):
        worktree_excluded = {
            'package-lock.json': '*-lock.json',
            'bun.lockb': '*.lockb',
            'packages.lock.json': 'packages.lock.json',
            'go.sum': 'go.sum',
            'pnpm-lock.yaml': 'pnpm-lock.yaml',
            'npm-shrinkwrap.json': 'npm-shrinkwrap.json',
            'node_modules/pkg/index.js': 'node_modules/',
            'packages/app/node_modules/pkg/index.js': 'node_modules/',
            'vendor/lib/util.go': 'vendor/',
            'dist/bundle.js': '/dist/',
            'build/out.txt': '/build/',
            'web/app.min.js': '*.min.js',
            'web/app.min.css': '*.min.css',
            'web/app.js.map': '*.map',
            'proto/service.pb.go': '*.pb.go',
            'proto/service_pb2.py': '*_pb2.py',
            'snapshots/root.snap': '**/snapshots/',
            'src/ui/snapshots/nested/card.snap': '**/snapshots/',
        }
        committed_excluded = {
            'dist/bundle.js': '/dist/',
            'yarn.lock': '*.lock',
        }
        worktree_reviewable = ['sub/build/out.txt', 'sub/node_modules', 'src/snapshots']
        committed_reviewable = ['packages/app/dist/bundle.js']
        for path in {**worktree_excluded, **committed_excluded}:
            self.write(path, 'generated\ncontent\n')
        for path in [*worktree_reviewable, *committed_reviewable]:
            self.write(path, 'one\ntwo\n')
        self.git('add', *committed_excluded, *committed_reviewable)
        self.git('commit', '-qm', 'Add tracked excluded and anchored files')
        commit_sha = self.git('rev-parse', 'HEAD')
        self.write('dist/bundle.js', 'updated\n')

        manifest = self.run_manifest()
        by_path = {entry['path']: entry for entry in manifest['files']}
        for path, expected_reason in worktree_excluded.items():
            self.assertEqual(
                by_path[path], uncounted(path, 'excluded', expected_reason)
            )
        for path in worktree_reviewable:
            self.assertEqual(by_path[path], reviewable(path, 2, 0))

        commit_manifest = self.run_manifest('--commit', commit_sha)
        commit_by_path = {entry['path']: entry for entry in commit_manifest['files']}
        for path, expected_reason in committed_excluded.items():
            self.assertEqual(
                commit_by_path[path], uncounted(path, 'excluded', expected_reason)
            )
        for path in committed_reviewable:
            self.assertEqual(commit_by_path[path], reviewable(path, 2, 0))

    @unittest.skipIf(os.geteuid() == 0, 'chmod 0o000 cannot block reads as root')
    def test_unreadable_excluded_files_are_never_read(self):
        self.write('package-lock.json', 'generated\n')
        self.write('vendor/lib/util.go', 'generated\n')
        os.chmod(self.repo / 'package-lock.json', 0o000)
        os.chmod(self.repo / 'vendor/lib/util.go', 0o000)

        manifest = self.run_manifest()
        self.assertEqual(
            manifest['files'],
            [
                uncounted('package-lock.json', 'excluded', '*-lock.json'),
                uncounted('vendor/lib/util.go', 'excluded', 'vendor/'),
            ],
        )

    def test_secret_paths_block_before_exclude(self):
        self.write('.env.tracked', 'SECRET=old\n')
        self.git('add', '.env.tracked')
        self.git('commit', '-qm', 'Baseline tracked env')
        self.write('.env.tracked', 'SECRET=new\n')

        blocked_cases = {
            '.env': '.env*',
            '.env.tracked': '.env*',
            'config/.env.local': '.env*',
            'node_modules/pkg/.env': '.env*',
            'dist/private.key': '*.key',
            'certs/server.pem': '*.pem',
            'certs/server.key': '*.key',
            'keys/id_rsa': 'id_rsa*',
            'keys/id_rsa.pub': 'id_rsa*',
            'certs/client.p12': '*.p12',
            'foo.example/.env': '.env*',
        }
        untracked_blocked = [path for path in blocked_cases if path != '.env.tracked']
        for path in untracked_blocked:
            self.write(path, 'TOP_SECRET\n')
        self.write('.env.example', 'KEY=\nVALUE=\n')
        self.write('config/.env.example', 'TOKEN=\n')
        self.write('node_modules/pkg/.env.example', 'EXAMPLE=\n')
        self.write('src/alpha.py', 'a1\na2\na3\na4\n')

        manifest = self.run_manifest('--exclude', '.env')
        by_path = {entry['path']: entry for entry in manifest['files']}
        for path, expected_reason in blocked_cases.items():
            self.assertEqual(by_path[path], uncounted(path, 'blocked', expected_reason))
        self.assertEqual(by_path['.env.example'], reviewable('.env.example', 2, 0))
        self.assertEqual(
            by_path['config/.env.example'], reviewable('config/.env.example', 1, 0)
        )
        self.assertEqual(
            by_path['node_modules/pkg/.env.example'],
            uncounted('node_modules/pkg/.env.example', 'excluded', 'node_modules/'),
        )
        self.assertEqual(by_path['src/alpha.py'], reviewable('src/alpha.py', 1, 0))
        self.assertEqual(
            manifest['bundles'],
            [
                {
                    'id': 'bundle-1',
                    'files': ['.env.example'],
                    'file_count': 1,
                    'line_total': 2,
                },
                {
                    'id': 'bundle-2',
                    'files': ['config/.env.example'],
                    'file_count': 1,
                    'line_total': 1,
                },
                {
                    'id': 'bundle-3',
                    'files': ['src/alpha.py'],
                    'file_count': 1,
                    'line_total': 1,
                },
            ],
        )
        self.assertEqual(
            manifest['coverage'],
            {
                'total': len(blocked_cases) + 4,
                'reviewable': 3,
                'excluded': 1,
                'blocked': len(blocked_cases),
                'bundles': 3,
            },
        )

    @unittest.skipIf(os.geteuid() == 0, 'chmod 0o000 cannot block reads as root')
    def test_unreadable_blocked_files_are_never_read(self):
        self.write('.env', 'SECRET=1\n')
        self.write('certs/server.key', 'KEY\n')
        os.chmod(self.repo / '.env', 0o000)
        os.chmod(self.repo / 'certs/server.key', 0o000)

        manifest = self.run_manifest()
        self.assertEqual(
            manifest['files'],
            [
                uncounted('.env', 'blocked', '.env*'),
                uncounted('certs/server.key', 'blocked', '*.key'),
            ],
        )

    def test_literal_blocked_pathspec_reports_blocked(self):
        self.write('.env', 'SECRET=1\n')
        self.write('src/alpha.py', 'a1\na2\na3\na4\n')

        manifest = self.run_manifest('.env')
        self.assertEqual(manifest['files'], [uncounted('.env', 'blocked', '.env*')])

    def test_example_files_under_secret_directories_stay_blocked(self):
        self.write('.env.d/prod.example', 'TOKEN=\n')
        self.write('id_rsa.d/x.example', 'KEY\n')
        self.write('.env.example', 'KEY=\nVALUE=\n')

        manifest = self.run_manifest()
        self.assertEqual(
            manifest['files'],
            [
                uncounted('.env.d/prod.example', 'blocked', '.env*'),
                reviewable('.env.example', 2, 0),
                uncounted('id_rsa.d/x.example', 'blocked', 'id_rsa*'),
            ],
        )

    def test_rename_lists_old_and_new_paths_in_worktree_and_commit_scopes(self):
        self.write('.env', 'SECRET=1\n')
        self.git('add', '.env')
        self.git('commit', '-qm', 'Track env file')
        self.git('mv', '.env', 'config.txt')
        self.git('mv', 'src/beta.py', 'src/gamma.py')
        self.write('src/gamma.py', 'b1\nb2\nb3\n')
        expected = [
            uncounted('.env', 'blocked', '.env*'),
            reviewable('config.txt', 1, 0),
            reviewable('src/beta.py', 0, 2),
            reviewable('src/gamma.py', 3, 0),
        ]

        for renames in ('true', 'false'):
            with self.subTest(scope='worktree', renames=renames):
                self.git('config', 'diff.renames', renames)
                self.assertEqual(self.run_manifest()['files'], expected)

        self.git('commit', '-qam', 'Rename files')
        for renames in ('true', 'false'):
            with self.subTest(scope='commit', renames=renames):
                self.git('config', 'diff.renames', renames)
                manifest = self.run_manifest('--commit', 'HEAD')
                self.assertEqual(manifest['files'], expected)

    def test_subdirectory_run_lists_untracked_files_of_whole_repo(self):
        self.write('root.txt', lines(2))
        self.write('src/new.py', lines(3))

        manifest = self.run_manifest(cwd=self.repo / 'src', use_repo_flag=False)
        self.assertEqual(
            manifest['files'],
            [reviewable('root.txt', 2, 0), reviewable('src/new.py', 3, 0)],
        )

    def test_untracked_line_counts_follow_newline_bytes(self):
        self.write('notes/cr_only.txt', b'one\rtwo\n')
        self.write('notes/empty.txt', b'')
        self.write('notes/no_final_newline.txt', b'one\ntwo')

        manifest = self.run_manifest()
        self.assertEqual(
            manifest['files'],
            [
                reviewable('notes/cr_only.txt', 1, 0),
                reviewable('notes/empty.txt', 0, 0),
                reviewable('notes/no_final_newline.txt', 2, 0),
            ],
        )

    def test_inherited_pathspec_env_does_not_change_scope(self):
        self.write('src/glob[1].txt', 'clean\n')
        self.write('src/glob1.txt', 'clean sibling\n')
        self.git('add', 'src/glob[1].txt', 'src/glob1.txt')
        self.git('commit', '-qm', 'Add bracketed file')
        self.write('src/alpha.py', 'a1\na2\na3\na4\n')
        self.write('src/glob[1].txt', 'clean\nmore\n')
        self.write('.env', 'SECRET=1\n')
        environments = {
            'literal and icase': {
                **os.environ,
                'GIT_LITERAL_PATHSPECS': '1',
                'GIT_ICASE_PATHSPECS': '1',
            },
            'literal': {**os.environ, 'GIT_LITERAL_PATHSPECS': '1'},
        }

        for name, env in environments.items():
            with self.subTest(env=name):
                self.assertEqual(
                    self.run_manifest(env=env)['files'],
                    [
                        uncounted('.env', 'blocked', '.env*'),
                        reviewable('src/alpha.py', 1, 0),
                        reviewable('src/glob[1].txt', 1, 0),
                    ],
                )
                self.assertEqual(
                    self.run_manifest('src/glob[1].txt', env=env)['files'],
                    [reviewable('src/glob[1].txt', 1, 0)],
                )

        for variable in ('GIT_GLOB_PATHSPECS', 'GIT_NOGLOB_PATHSPECS'):
            with self.subTest(env=variable):
                env = {**os.environ, variable: '1'}
                self.assertEqual(
                    self.run_manifest('*.py', env=env)['files'],
                    [reviewable('src/alpha.py', 1, 0)],
                )

        with self.subTest(env='icase'):
            (self.repo / 'docs/readme.md').unlink()
            env = {**os.environ, 'GIT_ICASE_PATHSPECS': '1'}
            self.assert_error('--repo', self.repo, 'DOCS/README.MD', env=env)

    def test_numstat_batches_cover_every_changed_path(self):
        def long_path(index):
            return f'{"d" * 200}/{index:06d}{"n" * 200}.txt'

        spec_bytes = len(f':(top,literal){long_path(0)}') + 1
        byte_case_count = review_scope.NUMSTAT_BATCH_MAX_BYTES // spec_bytes + 1
        self.assertLess(byte_case_count, review_scope.NUMSTAT_BATCH_MAX_ARGS)
        cases = {
            'argument count': [
                f'many/f{index:06d}.txt'
                for index in range(review_scope.NUMSTAT_BATCH_MAX_ARGS + 1)
            ],
            'pathspec bytes': [long_path(index) for index in range(byte_case_count)],
        }
        for name, paths in cases.items():
            with self.subTest(case=name):
                self.repo = self.directory / name
                shutil.copytree(self.seed, self.repo)
                expected = []
                for index, path in enumerate(paths):
                    self.write(path, lines(index % 3 + 1))
                    expected.append(reviewable(path, index % 3 + 1, 0))
                self.git('add', '.')
                self.assertEqual(self.run_manifest()['files'], expected)

    def test_custom_exclude_flags_classify_paths(self):
        self.write('src/types.gen.ts', 'export type X = string;\n')
        self.write('generated/client.py', 'client = 1\n')
        self.write('sub/generated/client.py', 'client = 2\n')
        self.write('a/temp/one.txt', 'tmp\n')
        self.write('a/b/c/temp/two.txt', 'tmp\n')
        self.write('b/temp/keep.txt', 'keep\n')
        self.write('keep.lock', 'lock\n')
        self.write('.env', 'SECRET=1\n')

        manifest = self.run_manifest(
            '--exclude',
            '*.gen.ts',
            '--exclude',
            '/generated/',
            '--exclude',
            'a/**/temp/',
            '--exclude',
            '!keep.lock',
        )
        self.assertEqual(
            manifest['files'],
            [
                uncounted('.env', 'blocked', '.env*'),
                uncounted('a/b/c/temp/two.txt', 'excluded', 'a/**/temp/'),
                uncounted('a/temp/one.txt', 'excluded', 'a/**/temp/'),
                reviewable('b/temp/keep.txt', 1, 0),
                uncounted('generated/client.py', 'excluded', '/generated/'),
                reviewable('keep.lock', 1, 0),
                uncounted('src/types.gen.ts', 'excluded', '*.gen.ts'),
                reviewable('sub/generated/client.py', 1, 0),
            ],
        )

    def test_invalid_mode_budget_and_pattern_flags_fail_on_stderr_only(self):
        for arguments in (
            ('--from', 'HEAD'),
            ('--to', 'HEAD'),
            ('--worktree', '--commit', 'HEAD'),
            ('--max-files', '0'),
            ('--max-files', '-1'),
            ('--max-lines', '0'),
            ('--max-lines', '-1'),
            ('--max-files', 'abc'),
            ('--exclude', ''),
            ('--exclude', '!'),
            ('--exclude', '/'),
        ):
            with self.subTest(arguments=arguments):
                self.assert_error('--repo', self.repo, *arguments)

    def test_bundles_split_by_top_level_dir_and_budgets(self):
        self.write('Makefile', lines(3))
        self.write('README.md', lines(2))
        self.write('app/01.py', lines(4))
        self.write('app/02.py', lines(4))
        self.write('app/03.py', lines(4))
        self.write('app/04.py', lines(3))
        self.write('app/05.py', lines(1))
        self.write('app/sub/deep.py', lines(2))
        self.write('z_root.txt', lines(2))

        manifest = self.run_manifest('--max-files', '3', '--max-lines', '10')
        self.assertEqual(
            manifest['bundles'],
            [
                {
                    'id': 'bundle-1',
                    'files': ['Makefile', 'README.md'],
                    'file_count': 2,
                    'line_total': 5,
                },
                {
                    'id': 'bundle-2',
                    'files': ['app/01.py', 'app/02.py'],
                    'file_count': 2,
                    'line_total': 8,
                },
                {
                    'id': 'bundle-3',
                    'files': ['app/03.py', 'app/04.py', 'app/05.py'],
                    'file_count': 3,
                    'line_total': 8,
                },
                {
                    'id': 'bundle-4',
                    'files': ['app/sub/deep.py'],
                    'file_count': 1,
                    'line_total': 2,
                },
                {
                    'id': 'bundle-5',
                    'files': ['z_root.txt'],
                    'file_count': 1,
                    'line_total': 2,
                },
            ],
        )
        self.assertEqual(
            manifest['coverage'],
            {
                'total': 9,
                'reviewable': 9,
                'excluded': 0,
                'blocked': 0,
                'bundles': 5,
            },
        )
        bundled = [path for bundle in manifest['bundles'] for path in bundle['files']]
        self.assertEqual(
            bundled,
            [entry['path'] for entry in manifest['files']],
        )

    def test_oversized_file_isolates_and_binary_counts_zero_lines(self):
        self.write('src/a_small.py', lines(3))
        self.write('src/b_oversized.py', lines(15))
        self.write('src/c_binary.bin', b'\x89PNG\r\n\x00\x01\x02')
        self.write('src/d_exact.py', lines(10))
        self.write('src/e_binary.bin', b'\x00\xff\xfe\x00')

        manifest = self.run_manifest('--max-lines', '10')
        self.assertEqual(
            manifest['bundles'],
            [
                {
                    'id': 'bundle-1',
                    'files': ['src/a_small.py'],
                    'file_count': 1,
                    'line_total': 3,
                },
                {
                    'id': 'bundle-2',
                    'files': ['src/b_oversized.py'],
                    'file_count': 1,
                    'line_total': 15,
                },
                {
                    'id': 'bundle-3',
                    'files': ['src/c_binary.bin', 'src/d_exact.py', 'src/e_binary.bin'],
                    'file_count': 3,
                    'line_total': 10,
                },
            ],
        )
        self.assertEqual(
            manifest['coverage'],
            {
                'total': 5,
                'reviewable': 5,
                'excluded': 0,
                'blocked': 0,
                'bundles': 3,
            },
        )

    def test_default_bundle_budgets_split_at_24_files_and_3000_lines(self):
        for index in range(1, 26):
            self.write(f'bulk/f{index:02d}.py', lines(25))
        self.write('wide/part1.py', lines(1500))
        self.write('wide/part2.py', lines(1500))
        self.write('wide/part3.py', 'line\n')
        self.write('wide/part4.py', lines(3001))

        manifest = self.run_manifest()
        self.assertEqual(
            manifest['bundles'],
            [
                {
                    'id': 'bundle-1',
                    'files': [f'bulk/f{index:02d}.py' for index in range(1, 25)],
                    'file_count': 24,
                    'line_total': 600,
                },
                {
                    'id': 'bundle-2',
                    'files': ['bulk/f25.py'],
                    'file_count': 1,
                    'line_total': 25,
                },
                {
                    'id': 'bundle-3',
                    'files': ['wide/part1.py', 'wide/part2.py'],
                    'file_count': 2,
                    'line_total': 3000,
                },
                {
                    'id': 'bundle-4',
                    'files': ['wide/part3.py'],
                    'file_count': 1,
                    'line_total': 1,
                },
                {
                    'id': 'bundle-5',
                    'files': ['wide/part4.py'],
                    'file_count': 1,
                    'line_total': 3001,
                },
            ],
        )
        self.assertEqual(manifest['coverage']['bundles'], 5)

    def test_small_diff_and_impl_test_pairing(self):
        for index in range(1, 31):
            self.write(f'small/m{index:02d}.py', 'line\n')
        self.write('alpha/a.py', 'a = 1\n')
        self.write('pkg/parser.py', 'def parse():\n    return 1\n')
        self.write('tests/test_parser.py', 'def test_parse():\n    assert True\n')
        manifest = self.run_manifest()
        by_first = {b['files'][0]: b for b in manifest['bundles']}
        self.assertEqual(by_first['alpha/a.py']['files'], ['alpha/a.py'])
        self.assertEqual(by_first['small/m01.py']['file_count'], 30)
        self.assertEqual(
            by_first['pkg/parser.py']['files'],
            ['pkg/parser.py', 'tests/test_parser.py'],
        )

    def test_grouping_defaults_load_from_json_with_fallback(self):
        custom = self.directory / 'custom-defaults.json'
        custom.write_text(
            json.dumps(
                {
                    'grouping': {
                        'max_group_files': 12,
                        'small_diff_max_group_files': 40,
                        'small_diff_line_threshold': 200,
                        'max_group_lines': 1000,
                    }
                }
            ),
            encoding='utf-8',
        )
        self.assertEqual(
            review_scope._load_grouping_defaults(custom),
            {
                'max_group_files': 12,
                'small_diff_max_group_files': 40,
                'small_diff_line_threshold': 200,
                'max_group_lines': 1000,
            },
        )
        self.assertEqual(
            review_scope._load_grouping_defaults(self.directory / 'missing.json'),
            review_scope._DEFAULT_GROUPING,
        )
        self.assertEqual(
            review_scope._stripped_test_basename('widget.spec.tsx'), 'widget.tsx'
        )


if __name__ == '__main__':
    unittest.main()
