import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import load_script_module


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/context-pack.py'
REPOSITORY_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/repository.py'


class ContextPackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name) / 'repository with spaces'
        self.repo.mkdir()
        self.write(
            'src/alpha.py',
            'import os\nimport json\n\n\ndef alpha_run():\n    return helper()\n\n\ndef helper():\n    return 1\n\n\nclass Worker:\n    def act(self):\n        return 2\n',
        )
        self.write(
            'src/caller.py',
            'from src.alpha import alpha_run\n\n\ndef consume():\n    return alpha_run()\n',
        )
        self.write('tests/test_alpha.py', 'def test_alpha_run():\n    assert True\n')
        self.write(
            'src/server.go',
            'package main\n\nimport "fmt"\n\nfunc Serve() {\n\tfmt.Println()\n}\n\nconst port = 1\n',
        )
        self.write(
            'src/server_test.go',
            'package main\n\nfunc TestServe(t interface{}) {\n\t_ = port\n}\n',
        )
        self.write(
            'src/Util.php',
            '<?php\nuse Vendor\\Thing;\n\nclass Util {\n    public function gather() {\n    }\n}\n',
        )
        self.write('tests/UtilTest.php', '<?php\nclass UtilTest {\n}\n')
        self.write(
            'src/app.ts',
            "import {x} from './dep';\n\nexport function render(): number {\n  return 1;\n}\n\nexport const config = {};\n",
        )
        self.write('src/app.test.ts', "import {render} from './app';\n\nrender();\n")
        self.write('tools/run.sh', '#!/bin/sh\ndeploy() {\n  :\n}\n')
        self.write('tools/release.sh', '#!/bin/sh\nsource tools/run.sh\ndeploy\n')
        self.write('agents/worker.toml', '[agents.worker]\nmodel = "sonnet"\n')
        self.write('src/worker.py', 'def worker():\n    return 1\n')
        self.write('docs/notes.txt', 'plain prose\n')
        self.write('vendor/ignored.py', 'def alpha_run():\n    pass\n')

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def number_definitions(self, count, prefix='number'):
        return ''.join(
            f'def {prefix}_{index}():\n    pass\n\n' for index in range(count)
        )

    def cli(self, *arguments):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                '--repo',
                str(self.repo),
                *map(str, arguments),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env=dict(os.environ, AGENTS_METRICS='off'),
        )

    def pack(self, *arguments):
        result = self.cli(*arguments)
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        return result.stdout

    def test_python_outline_imports_callers_and_tests(self):
        output = json.loads(self.pack('--format', 'json', 'src/alpha.py'))
        entry = output['files'][0]
        self.assertTrue(entry['supported'])
        names = [symbol['name'] for symbol in entry['outline']]
        self.assertEqual(['alpha_run', 'helper', 'Worker', 'act'], names)
        self.assertEqual(5, entry['outline'][0]['line'])
        self.assertEqual(['os', 'json'], entry['imports'])
        self.assertIn('src/caller.py:1', entry['callers']['alpha_run'])
        self.assertNotIn('Worker', entry['callers'])
        self.assertEqual(['tests/test_alpha.py'], entry['tests'])

    def test_symbol_less_file_produces_empty_callers(self):
        self.write('src/constants.py', 'VALUE = 1\nOTHER = 2\n')
        output = json.loads(self.pack('--format', 'json', 'src/constants.py'))
        entry = output['files'][0]
        self.assertTrue(entry['supported'])
        self.assertEqual(entry['outline'], [])
        self.assertEqual(entry['callers'], {})

    def test_go_outline_and_tests(self):
        output = json.loads(self.pack('--format', 'json', 'src/server.go'))
        entry = output['files'][0]
        self.assertEqual(
            ['Serve', 'port'], [symbol['name'] for symbol in entry['outline']]
        )
        self.assertEqual(['fmt'], entry['imports'])
        self.assertEqual(['src/server_test.go'], entry['tests'])
        self.assertIn('src/server_test.go:4', entry['callers']['port'])

    def test_php_outline(self):
        output = json.loads(self.pack('--format', 'json', 'src/Util.php'))
        entry = output['files'][0]
        self.assertEqual(
            ['Util', 'gather'], [symbol['name'] for symbol in entry['outline']]
        )
        self.assertEqual(['Vendor\\Thing'], entry['imports'])
        self.assertEqual(['tests/UtilTest.php'], entry['tests'])

    def test_typescript_outline_imports_and_callers(self):
        output = json.loads(self.pack('--format', 'json', 'src/app.ts'))
        entry = output['files'][0]
        self.assertEqual(
            ['render', 'config'], [symbol['name'] for symbol in entry['outline']]
        )
        self.assertEqual(['./dep'], entry['imports'])
        self.assertIn('src/app.test.ts:1', entry['callers']['render'])
        self.assertEqual(['src/app.test.ts'], entry['tests'])

    def test_shell_outline_and_callers(self):
        output = json.loads(self.pack('--format', 'json', 'tools/run.sh'))
        entry = output['files'][0]
        self.assertEqual(['deploy'], [symbol['name'] for symbol in entry['outline']])
        self.assertIn('tools/release.sh:3', entry['callers']['deploy'])

    def test_markdown_outline_excludes_fenced_code(self):
        self.write(
            'docs/guide.md',
            '# Guide\n\nIntro text.\n\n```sh\n# not a heading\necho hello\n```\n\n'
            '## Usage ##\n\nMore text.\n\n~~~\n# hidden to end of file\n',
        )
        output = json.loads(self.pack('--format', 'json', 'docs/guide.md'))
        entry = output['files'][0]
        self.assertTrue(entry['supported'])
        self.assertEqual(
            [{'name': 'Guide', 'line': 1}, {'name': 'Usage', 'line': 10}],
            entry['outline'],
        )
        self.assertEqual([], entry['imports'])

    def test_markdown_outline_callers_and_tests(self):
        self.write(
            'docs/deploy.md', '# Deploy runbook\n\nIntro.\n\n## Retry policy\n\nText.\n'
        )
        self.write('src/pipeline.py', 'RUNBOOK = "Deploy runbook"\n')
        self.write('tests/test_deploy.py', 'def test_deploy():\n    assert True\n')
        output = json.loads(self.pack('--format', 'json', 'docs/deploy.md'))
        entry = output['files'][0]
        self.assertEqual(
            ['Deploy runbook', 'Retry policy'],
            [symbol['name'] for symbol in entry['outline']],
        )
        self.assertIn('src/pipeline.py:1', entry['callers']['Deploy runbook'])
        self.assertNotIn('Retry policy', entry['callers'])
        self.assertEqual(['tests/test_deploy.py'], entry['tests'])

    def test_toml_outline_sections_and_top_level_keys(self):
        self.write(
            'agents/runner.toml',
            'name = "runner"\n\n[agents.worker]\ndescription = "does work"\n  indented = true\n\n'
            '[[forms]]\nname = "form"\n',
        )
        output = json.loads(self.pack('--format', 'json', 'agents/runner.toml'))
        entry = output['files'][0]
        self.assertTrue(entry['supported'])
        self.assertEqual(
            [
                {'name': 'name', 'line': 1},
                {'name': 'agents.worker', 'line': 3},
                {'name': 'description', 'line': 4},
                {'name': 'name', 'line': 8},
            ],
            entry['outline'],
        )
        self.assertEqual([], entry['imports'])

    def test_vendored_files_are_excluded_from_caller_search(self):
        output = json.loads(self.pack('--format', 'json', 'src/alpha.py'))
        self.assertNotIn('vendor/ignored.py', json.dumps(output))

    def test_unsupported_file_contributes_path_only(self):
        output = json.loads(self.pack('--format', 'json', 'docs/notes.txt'))
        entry = output['files'][0]
        self.assertEqual('docs/notes.txt', entry['path'])
        self.assertFalse(entry['supported'])
        self.assertNotIn('outline', entry)

    def test_directory_symlink_maps_the_link_and_its_target(self):
        self.write('plugins/code-flow/skills/spec-flow/SKILL.md', '# Spec flow\n')
        (self.repo / 'skills').mkdir()
        os.symlink(
            '../plugins/code-flow/skills/spec-flow', self.repo / 'skills' / 'spec-flow'
        )
        output = json.loads(self.pack('--format', 'json', 'skills/spec-flow'))
        entry = output['files'][0]
        self.assertEqual('skills/spec-flow', entry['path'])
        self.assertFalse(entry['supported'])
        self.assertEqual(
            '../plugins/code-flow/skills/spec-flow', entry['symlink_target']
        )
        self.assertNotIn('outline', entry)
        text = self.pack('skills/spec-flow')
        self.assertIn('== skills/spec-flow', text)
        self.assertIn('symlink: ../plugins/code-flow/skills/spec-flow', text)

    def test_mixed_file_set_in_text_form(self):
        output = self.pack('src/alpha.py', 'docs/notes.txt')
        self.assertIn('== src/alpha.py', output)
        self.assertIn('alpha_run', output)
        self.assertIn('== docs/notes.txt', output)
        self.assertIn('unsupported file type', output)

    def test_multi_file_entries_equal_single_file_entries(self):
        files = (
            'src/alpha.py',
            'src/caller.py',
            'src/server.go',
            'src/Util.php',
            'src/app.ts',
            'tools/run.sh',
            'agents/worker.toml',
            'src/worker.py',
            'docs/notes.txt',
        )
        combined = json.loads(self.pack('--format', 'json', *files))
        self.assertEqual(list(files), [entry['path'] for entry in combined['files']])
        for path, entry in zip(files, combined['files']):
            alone = json.loads(self.pack('--format', 'json', path))['files'][0]
            self.assertEqual(alone, entry)
        sections = [self.pack(path).split('\n', 1)[1] for path in files]
        self.assertEqual(''.join(sections), self.pack(*files).split('\n', 1)[1])

    def test_callers_stay_limited_to_each_files_own_symbols(self):
        output = json.loads(
            self.pack('--format', 'json', 'src/alpha.py', 'src/caller.py')
        )
        alpha, caller = output['files']
        self.assertIn('src/caller.py:1', alpha['callers']['alpha_run'])
        self.assertNotIn('consume', alpha['callers'])
        self.assertNotIn('alpha_run', caller['callers'])

    def test_repository_is_scanned_once_per_invocation(self):
        module = load_script_module(SCRIPT, 'context_pack')
        with patch.object(
            module.repository,
            'iter_text_lines',
            wraps=module.repository.iter_text_lines,
        ) as scanned:
            files = module.analyze_files(
                self.repo, ['src/alpha.py', 'src/server.go', 'docs/notes.txt']
            )
            self.assertEqual(3, len(files))
            self.assertEqual([call(self.repo)], scanned.call_args_list)
        with patch.object(
            module.repository,
            'iter_text_lines',
            wraps=module.repository.iter_text_lines,
        ) as scanned:
            module.analyze_files(self.repo, ['docs/notes.txt'])
            self.assertEqual(0, scanned.call_count)

    def test_outline_cap_marks_truncation(self):
        self.write('src/many.py', self.number_definitions(30))
        output = json.loads(self.pack('--format', 'json', 'src/many.py'))
        entry = output['files'][0]
        self.assertEqual(20, len(entry['outline']))
        self.assertIn('outline', entry['truncated'])

    def test_files_from_json(self):
        listing = Path(self.temporary.name) / 'files.json'
        listing.write_text(json.dumps(['src/app.ts', 'tools/run.sh']))
        output = json.loads(self.pack('--files-from', str(listing), '--format', 'json'))
        self.assertEqual(
            ['src/app.ts', 'tools/run.sh'], [entry['path'] for entry in output['files']]
        )

    def test_usage_failure_exits_2(self):
        result = self.cli()
        self.assertEqual(2, result.returncode)
        self.assertIn('error', json.loads(result.stdout))

    def test_missing_file_exits_2(self):
        result = self.cli('src/absent.py')
        self.assertEqual(2, result.returncode)

    def test_total_output_is_bounded(self):
        for index in range(110):
            imports = ''.join(
                f'import dependency_{index}_{item}\n' for item in range(20)
            )
            self.write(
                f'src/module_{index:03}.py',
                imports + '\n' + self.number_definitions(20, f'number_{index}'),
            )
        modules = [f'src/module_{index:03}.py' for index in range(110)]
        output = self.pack(*modules)
        self.assertLessEqual(len(output.encode()), 65536 + 32)
        self.assertTrue(output.endswith('... truncated: output\n'))

    def test_json_output_bounds_omitted_paths_and_preserves_the_total(self):
        cases = (
            ('ascii', 'a' * 200),
            ('unicode', '\u00e9' * 100),
        )
        for label, stem in cases:
            with self.subTest(case=label):
                relative = f'docs/{stem}.txt'
                self.write(relative, 'content\n')
                listing = Path(self.temporary.name) / f'{label}.json'
                listing.write_text(json.dumps([relative] * 400))
                output = self.pack('--format', 'json', '--files-from', listing)
                self.assertLessEqual(len(output.encode()), 65536)
                payload = json.loads(output)
                self.assertGreater(payload['omitted_count'], 0)
                self.assertEqual(len(payload['files']) + payload['omitted_count'], 400)
                self.assertLess(len(payload['omitted_files']), payload['omitted_count'])
                self.assertTrue(
                    all(path == relative for path in payload['omitted_files'])
                )
                self.assertEqual(payload['repository'], str(self.repo.resolve()))

    def init_git_repo(self, directory):
        for arguments in (
            ('init',),
            ('config', 'user.name', 'Test User'),
            ('config', 'user.email', 'test@example.com'),
        ):
            subprocess.run(
                ['git', '-C', str(directory), *arguments],
                check=True,
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )

    def test_git_worktree_skips_gitignore_and_preserves_excluded_dirs(self):
        self.write('.gitignore', 'ignored_dir/\n*.ignored.py\n')
        self.write('ignored_dir/secret.py', 'def secret():\n    return alpha_run()\n')
        self.write('src/skip.ignored.py', 'def skipped():\n    return alpha_run()\n')
        self.init_git_repo(self.repo)
        subprocess.run(
            [
                'git',
                '-C',
                str(self.repo),
                'add',
                '.gitignore',
                'src/alpha.py',
                'vendor/ignored.py',
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'commit', '-m', 'initial'],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        self.write('src/untracked.py', 'def added():\n    return alpha_run()\n')

        repository = load_script_module(REPOSITORY_SCRIPT, 'repository_script')
        discovered = [
            os.path.relpath(path, self.repo)
            for path in repository.iter_files(str(self.repo))
        ]
        self.assertIn('src/alpha.py', discovered)
        self.assertIn('src/untracked.py', discovered)
        self.assertNotIn('ignored_dir/secret.py', discovered)
        self.assertNotIn('src/skip.ignored.py', discovered)
        self.assertNotIn('vendor/ignored.py', discovered)

        output = json.loads(self.pack('--format', 'json', 'src/alpha.py'))
        callers = output['files'][0]['callers']['alpha_run']
        self.assertIn('src/untracked.py:2', callers)
        self.assertNotIn('ignored_dir/secret.py:2', callers)
        self.assertNotIn('src/skip.ignored.py:2', callers)
        self.assertNotIn('vendor/ignored.py', json.dumps(output))

    def test_git_iter_files_preserves_top_down_order_and_linked_worktrees(self):
        work_root = Path(self.temporary.name) / 'ordered repo'
        work_root.mkdir()
        for relpath in (
            'z_root.txt',
            'a_root.txt',
            'build/dropped.txt',
            'b_dir/deep/leaf.txt',
            'a_dir/build',
            'a_dir/m.txt',
            'a_dir/a.txt',
        ):
            target = work_root / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('x\n')
        (work_root / '.gitignore').write_text('ignored.txt\n')
        (work_root / 'ignored.txt').write_text('x\n')

        self.init_git_repo(work_root)
        subprocess.run(
            [
                'git',
                '-C',
                str(work_root),
                'add',
                '.gitignore',
                'z_root.txt',
                'a_root.txt',
                'build/dropped.txt',
                'b_dir/deep/leaf.txt',
                'a_dir/build',
                'a_dir/m.txt',
                'a_dir/a.txt',
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        subprocess.run(
            ['git', '-C', str(work_root), 'commit', '-m', 'seed'],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )

        repository = load_script_module(REPOSITORY_SCRIPT, 'repository_script')
        expected = [
            os.path.join(str(work_root), '.gitignore'),
            os.path.join(str(work_root), 'a_root.txt'),
            os.path.join(str(work_root), 'z_root.txt'),
            os.path.join(str(work_root), 'a_dir', 'a.txt'),
            os.path.join(str(work_root), 'a_dir', 'build'),
            os.path.join(str(work_root), 'a_dir', 'm.txt'),
            os.path.join(str(work_root), 'b_dir', 'deep', 'leaf.txt'),
        ]
        self.assertEqual(expected, list(repository.iter_files(str(work_root))))

        linked = Path(self.temporary.name) / 'linked worktree'
        subprocess.run(
            ['git', '-C', str(work_root), 'worktree', 'add', '--detach', str(linked)],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        (linked / 'ignored.txt').write_text('ignored in linked\n')
        linked_expected = [
            os.path.join(str(linked), os.path.relpath(path, work_root))
            for path in expected
        ]
        self.assertEqual(linked_expected, list(repository.iter_files(str(linked))))

    def test_iter_files_falls_back_to_os_walk_without_git_or_on_git_error(self):
        repository = load_script_module(REPOSITORY_SCRIPT, 'repository_script')
        with patch.object(repository.subprocess, 'run') as mock_run:
            non_git_files = list(repository.iter_files(str(self.repo)))
        mock_run.assert_not_called()
        self.assertIn(os.path.join(str(self.repo), 'src', 'alpha.py'), non_git_files)
        self.assertNotIn(
            os.path.join(str(self.repo), 'vendor', 'ignored.py'), non_git_files
        )

        self.write('.gitignore', 'ignored.txt\n')
        self.write('ignored.txt', 'x\n')
        self.init_git_repo(self.repo)
        expected_command = [
            'git',
            '-C',
            str(self.repo),
            'ls-files',
            '-z',
            '--cached',
            '--others',
            '--exclude-standard',
        ]
        for error in (
            OSError('missing git'),
            subprocess.TimeoutExpired(['git'], 10),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(
                    repository.subprocess, 'run', side_effect=error
                ) as mock_run:
                    fallback = list(repository.iter_files(str(self.repo)))
                mock_run.assert_called_once()
                self.assertEqual(expected_command, mock_run.call_args.args[0])
                self.assertEqual(subprocess.DEVNULL, mock_run.call_args.kwargs['stdin'])
                self.assertTrue(mock_run.call_args.kwargs['capture_output'])
                self.assertEqual(10, mock_run.call_args.kwargs['timeout'])
                self.assertEqual(
                    '0', mock_run.call_args.kwargs['env']['GIT_OPTIONAL_LOCKS']
                )
                self.assertIn(os.path.join(str(self.repo), 'ignored.txt'), fallback)
                self.assertNotIn(
                    os.path.join(str(self.repo), 'vendor', 'ignored.py'), fallback
                )
        failed = subprocess.CompletedProcess(['git'], 128, b'', b'fatal')
        with patch.object(
            repository.subprocess, 'run', return_value=failed
        ) as mock_run:
            fallback = list(repository.iter_files(str(self.repo)))
        mock_run.assert_called_once()
        self.assertEqual(expected_command, mock_run.call_args.args[0])
        self.assertIn(os.path.join(str(self.repo), 'ignored.txt'), fallback)
        self.assertNotIn(os.path.join(str(self.repo), 'vendor', 'ignored.py'), fallback)

    def test_repo_containment_and_invalid_targets_exit_2(self):
        outside = Path(self.temporary.name) / 'outside.py'
        outside.write_text('def outside():\n    pass\n')
        (self.repo / 'escape.py').symlink_to(outside)
        fifo = self.repo / 'pipe.py'
        os.mkfifo(fifo)

        for target in (
            str(outside),
            '../outside.py',
            'escape.py',
            'src/',
            'src',
            'pipe.py',
        ):
            with self.subTest(target=target):
                result = self.cli(target)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn('error', json.loads(result.stdout))

    def test_internal_absolute_path_works_and_excludes_self_from_callers(self):
        output = json.loads(
            self.pack('--format', 'json', str(self.repo / 'src' / 'alpha.py'))
        )
        entry = output['files'][0]
        self.assertEqual('src/alpha.py', entry['path'])
        hits = [hit for symbol_hits in entry['callers'].values() for hit in symbol_hits]
        self.assertTrue(any(hit.startswith('src/caller.py:') for hit in hits))
        self.assertFalse(any(hit.startswith('src/alpha.py:') for hit in hits))

    def test_non_utf8_bytes_and_multibyte_text_output_bound(self):
        (self.repo / 'src' / 'raw.py').write_bytes(
            b'def raw_fn():\n    # \xff\xfe\xfd\n    return 1\n'
        )
        raw_output = json.loads(self.pack('--format', 'json', 'src/raw.py'))
        self.assertEqual(
            [{'name': 'raw_fn', 'line': 1}], raw_output['files'][0]['outline']
        )

        # Exceed MAX_OUTPUT_BYTES near multibyte UTF-8 characters (\u00e9 is 2 bytes).
        long_prefix = '\u00e9' * 40
        modules = []
        for index in range(110):
            name = f'src/{long_prefix}_{index:03}.py'
            imports = ''.join(
                f'import dependency_{index}_{item}\n' for item in range(20)
            )
            self.write(
                name, imports + '\n' + self.number_definitions(20, f'sym_{index}')
            )
            modules.append(name)
        text = self.pack(*modules)
        encoded = text.encode('utf-8')
        self.assertLessEqual(len(encoded), 65536)
        self.assertTrue(text.endswith('... truncated: output\n'))

    def test_iter_text_lines_skips_fifo_and_external_symlink(self):
        os.mkfifo(self.repo / 'src' / 'pipe.py')
        outside = Path(self.temporary.name) / 'secret.py'
        outside.write_text('def alpha_run():\n    pass\n')
        (self.repo / 'src' / 'external_link.py').symlink_to(outside)

        repository = load_script_module(REPOSITORY_SCRIPT, 'repository_script')
        collected = dict(repository.iter_text_lines(str(self.repo)))
        self.assertNotIn('src/pipe.py', collected)
        self.assertNotIn('src/external_link.py', collected)

    def test_truncation_caps_mark_imports_callers_hits_and_tests(self):
        imports = ''.join(f'import dep_{index}\n' for index in range(25))
        definitions = ''.join(f'def fn_{index}():\n    pass\n' for index in range(15))
        self.write('src/capped.py', imports + definitions)
        caller_lines = [f'fn_{index}()\n' for index in range(15)]
        caller_lines.extend(['fn_0()\n'] * 6)
        self.write('src/many_callers.py', ''.join(caller_lines))
        for index in range(12):
            self.write(f'tests/test_capped_{index:02}.py', 'assert True\n')

        output = json.loads(self.pack('--format', 'json', 'src/capped.py'))
        entry = output['files'][0]
        self.assertEqual(20, len(entry['imports']))
        self.assertEqual(10, len(entry['callers']))
        self.assertEqual(5, len(entry['callers']['fn_0']))
        self.assertEqual(10, len(entry['tests']))
        self.assertEqual(['callers', 'imports', 'tests'], entry['truncated'])

    def test_non_directory_repo_and_malformed_files_from_exit_2(self):
        regular_file = Path(self.temporary.name) / 'not-a-dir.txt'
        regular_file.write_text('x\n')
        non_dir = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(regular_file), 'src/alpha.py'],
            capture_output=True,
            text=True,
            timeout=30,
            env=dict(os.environ, AGENTS_METRICS='off'),
        )
        self.assertEqual(2, non_dir.returncode)
        self.assertIn('error', json.loads(non_dir.stdout))

        bad_json = Path(self.temporary.name) / 'bad.json'
        non_list = Path(self.temporary.name) / 'non_list.json'
        bad_elem = Path(self.temporary.name) / 'bad_elem.json'
        missing = Path(self.temporary.name) / 'missing.json'
        bad_json.write_text('{broken')
        non_list.write_text('{"files": ["src/alpha.py"]}')
        bad_elem.write_text('[123]')

        for listing in (bad_json, non_list, bad_elem, missing):
            with self.subTest(listing=listing.name):
                result = self.cli('--files-from', str(listing))
                self.assertEqual(2, result.returncode)
                self.assertIn('error', json.loads(result.stdout))

    def test_include_standards_attaches_recommendations_only_when_requested(self):
        without_flag = json.loads(self.pack('--format', 'json', 'src/alpha.py'))
        self.assertNotIn('recommended_standards', without_flag)

        with_flag = json.loads(
            self.pack('--format', 'json', '--include-standards', 'src/alpha.py')
        )
        stds = {item['standard'] for item in with_flag['recommended_standards']}
        self.assertTrue({'python.md', 'code-design.md', 'code-style.md'} <= stds)

    def test_include_standards_text_format_and_custom_standards_dir(self):
        text_output = self.pack(
            '--format', 'text', '--include-standards', 'src/alpha.py'
        )
        self.assertIn('recommended_standards:', text_output)
        self.assertIn('python.md:', text_output)

        custom_dir = Path(self.temporary.name) / 'custom-standards'
        custom_dir.mkdir()
        (custom_dir / 'python.md').write_text('# Python\n', encoding='utf-8')
        filtered = json.loads(
            self.pack(
                '--format',
                'json',
                '--include-standards',
                '--standards-dir',
                str(custom_dir),
                'src/alpha.py',
            )
        )
        self.assertEqual(
            [item['standard'] for item in filtered['recommended_standards']],
            ['python.md'],
        )

    def test_slice_standards_emits_only_when_requested(self):
        self.write(
            'src/service.py',
            'import subprocess\n\nasync def run():\n    try:\n        return 1\n    except ValueError:\n        return 0\n',
        )
        without_flag = json.loads(self.pack('--format', 'json', 'src/service.py'))
        self.assertNotIn('sliced_standards', without_flag)
        self.assertNotIn('sliced_standards:', self.pack('src/service.py'))

    def test_slice_standards_prioritizes_signals_and_renders_text(self):
        self.write(
            'src/service.py',
            'import subprocess\n\nasync def run():\n    try:\n        return 1\n    except ValueError:\n        return 0\n',
        )
        std_dir = Path(self.temporary.name) / 'slice-standards'
        std_dir.mkdir()
        (std_dir / 'python.md').write_text(
            '# Python\n\n'
            'Intro overview.\n\n'
            '## Formatting\n\nKeep lines short.\n\n'
            '## Concurrency & Async\n\nAwait async operations carefully.\n\n'
            '## Security & Subprocesses\n\nNever pass untrusted input to subprocess.\n',
            encoding='utf-8',
        )
        (std_dir / 'code-design.md').write_text(
            '# Code design\n\n## Errors\n\nHandle errors explicitly.\n',
            encoding='utf-8',
        )

        sliced_json = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--standards-dir',
                str(std_dir),
                'src/service.py',
            )
        )
        self.assertNotIn('recommended_standards', sliced_json)
        sliced = sliced_json['sliced_standards']
        self.assertEqual(sliced['selected_standards'], ['python.md', 'code-design.md'])
        self.assertEqual(sliced['signals'], ['async', 'errors', 'security'])
        self.assertFalse(sliced['truncated'])
        self.assertEqual(
            [
                (section['standard'], section['heading'])
                for section in sliced['sections'][:3]
            ],
            [
                ('python.md', 'Concurrency & Async'),
                ('python.md', 'Security & Subprocesses'),
                ('code-design.md', 'Errors'),
            ],
        )

        sliced_text = self.pack(
            '--format',
            'text',
            '--include-standards',
            '--slice-standards',
            '--standards-dir',
            str(std_dir),
            'src/service.py',
        )
        self.assertIn('recommended_standards:', sliced_text)
        self.assertIn('sliced_standards:', sliced_text)
        self.assertIn('selected_standards: python.md, code-design.md', sliced_text)
        self.assertIn('signals: async, errors, security', sliced_text)
        self.assertIn('### python.md :: Concurrency & Async', sliced_text)
        self.assertIn('### code-design.md :: Errors', sliced_text)

    def test_max_standard_bytes_truncates_sliced_standards(self):
        budget = 220
        self.write('src/async_worker.py', 'async def work():\n    await step()\n')
        std_dir = Path(self.temporary.name) / 'budget-standards'
        std_dir.mkdir()
        (std_dir / 'python.md').write_text(
            '# Python\n\n'
            '## Concurrency & Async\n\n' + ('Await carefully. ' * 20) + '\n\n'
            '## Extra\n\n' + ('Extra prose. ' * 30) + '\n',
            encoding='utf-8',
        )

        truncated_json = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--max-standard-bytes',
                str(budget),
                '--standards-dir',
                str(std_dir),
                'src/async_worker.py',
            )
        )
        sliced = truncated_json['sliced_standards']
        self.assertTrue(sliced['truncated'])
        self.assertEqual(len(sliced['sections']), 1)
        self.assertEqual(sliced['sections'][0]['heading'], 'Concurrency & Async')
        body = sliced['sections'][0]['body']
        self.assertTrue(body.endswith('\n... truncated'), body)
        self.assertLessEqual(len(body.encode('utf-8')), budget)

        truncated_text = self.pack(
            '--format',
            'text',
            '--slice-standards',
            '--max-standard-bytes',
            str(budget),
            '--standards-dir',
            str(std_dir),
            'src/async_worker.py',
        )
        self.assertIn('... truncated to max-standard-bytes', truncated_text)

    def test_default_max_standard_bytes_keeps_12kb_whole_and_truncates_over_16kb(self):
        self.write('src/worker.py', 'def work():\n    return 1\n')
        small_dir = Path(self.temporary.name) / 'standards-12kb'
        small_dir.mkdir()
        body_12kb = 'Keep modules small.\n' * 600
        self.assertGreater(len(body_12kb.encode('utf-8')), 11500)
        self.assertLess(len(body_12kb.encode('utf-8')), 13000)
        (small_dir / 'code-design.md').write_text(
            f'## Core Principles\n\n{body_12kb}\n',
            encoding='utf-8',
        )
        whole = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--standards-dir',
                str(small_dir),
                'src/worker.py',
            )
        )
        self.assertFalse(whole['sliced_standards']['truncated'])
        self.assertEqual(len(whole['sliced_standards']['sections']), 1)
        self.assertIn(
            body_12kb.strip(), whole['sliced_standards']['sections'][0]['body']
        )

        large_dir = Path(self.temporary.name) / 'standards-over-16kb'
        large_dir.mkdir()
        body_18kb = 'Keep modules small.\n' * 950
        self.assertGreater(len(body_18kb.encode('utf-8')), 17000)
        (large_dir / 'code-design.md').write_text(
            f'## Core Principles\n\n{body_18kb}\n',
            encoding='utf-8',
        )
        clipped = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--standards-dir',
                str(large_dir),
                'src/worker.py',
            )
        )
        self.assertTrue(clipped['sliced_standards']['truncated'])
        self.assertTrue(
            clipped['sliced_standards']['sections'][0]['body'].endswith(
                '\n... truncated'
            )
        )

    def test_max_standard_bytes_rejects_non_positive(self):
        self.write('src/async_worker.py', 'async def work():\n    await step()\n')
        for value in ('0', '-1'):
            with self.subTest(value=value):
                invalid = self.cli(
                    '--slice-standards',
                    '--max-standard-bytes',
                    value,
                    'src/async_worker.py',
                )
                self.assertEqual(2, invalid.returncode)
                self.assertIn('error', json.loads(invalid.stdout))

    def test_json_output_bounds_oversized_sliced_standards(self):
        self.write('src/async_worker.py', 'async def work():\n    await step()\n')
        cases = (
            (
                'multiple_sections',
                '# Python\n\n'
                '## Concurrency & Async\n\n' + ('Await carefully. ' * 2000) + '\n\n'
                '## Formatting\n\n' + ('Keep lines short. ' * 2000) + '\n\n'
                '## Extra\n\n' + ('Extra prose. ' * 2000) + '\n',
                ['Concurrency & Async', 'Overview'],
            ),
            (
                'single_oversized_section',
                '# Python\n\n'
                '## Concurrency & Async\n\n' + ('Await carefully. ' * 4500) + '\n',
                [],
            ),
        )
        for label, markdown, expected_headings in cases:
            with self.subTest(case=label):
                std_dir = Path(self.temporary.name) / f'oversized-{label}'
                std_dir.mkdir()
                (std_dir / 'python.md').write_text(markdown, encoding='utf-8')
                output = self.pack(
                    '--format',
                    'json',
                    '--slice-standards',
                    '--max-standard-bytes',
                    '200000',
                    '--standards-dir',
                    str(std_dir),
                    'src/async_worker.py',
                )
                self.assertLessEqual(len(output.encode('utf-8')), 65536)
                payload = json.loads(output)
                sliced = payload['sliced_standards']
                self.assertTrue(sliced['truncated'])
                self.assertEqual(
                    [section['heading'] for section in sliced['sections']],
                    expected_headings,
                )
                self.assertEqual(
                    [entry['path'] for entry in payload['files']],
                    ['src/async_worker.py'],
                )
                self.assertNotIn('omitted_files', payload)

    def test_json_output_omits_files_after_emptying_sliced_sections(self):
        self.write('src/async_worker.py', 'async def work():\n    await step()\n')
        std_dir = Path(self.temporary.name) / 'combined-overflow'
        std_dir.mkdir()
        (std_dir / 'python.md').write_text(
            '# Python\n\n'
            '## Concurrency & Async\n\n' + ('Await carefully. ' * 1200) + '\n',
            encoding='utf-8',
        )
        relative = 'docs/' + ('a' * 200) + '.txt'
        self.write(relative, 'content\n')
        listing = Path(self.temporary.name) / 'combined-files.json'
        listing.write_text(json.dumps(['src/async_worker.py', *([relative] * 400)]))

        output = self.pack(
            '--format',
            'json',
            '--files-from',
            str(listing),
            '--slice-standards',
            '--max-standard-bytes',
            '40000',
            '--standards-dir',
            str(std_dir),
        )
        self.assertLessEqual(len(output.encode('utf-8')), 65536)
        payload = json.loads(output)
        self.assertTrue(payload['sliced_standards']['truncated'])
        self.assertEqual(payload['sliced_standards']['sections'], [])
        self.assertGreater(payload['omitted_count'], 0)
        self.assertEqual(len(payload['files']) + payload['omitted_count'], 401)

    def test_parse_sections_ignores_fenced_headings(self):
        module = load_script_module(SCRIPT, 'context_pack_sections')
        markdown = (
            '# Title\n\n'
            'Intro line.\n\n'
            '```markdown\n'
            '## Fake Backtick Heading\n'
            '```\n\n'
            '## Real Section\n\n'
            'Body line.\n\n'
            '~~~\n'
            '## Fake Tilde Heading\n'
            '~~~\n'
        )
        sections = module.parse_sections(markdown)
        self.assertEqual(
            [heading for heading, _ in sections], ['Overview', 'Real Section']
        )
        self.assertIn('## Fake Backtick Heading', sections[0][1])
        self.assertIn('## Fake Tilde Heading', sections[1][1])

    def test_flow_build_context_pack_passes_include_and_slice_standards(self):
        scripts_dir = str((Path(__file__).resolve().parents[1] / 'scripts').resolve())
        with patch.object(sys, 'path', [scripts_dir, *sys.path]):
            from _flow.rounds import _build_context_pack

            run_dir = Path(self.temporary.name) / 'flow-run'
            run_dir.mkdir()
            pack_file = _build_context_pack(
                run_dir,
                1,
                'g1',
                str(self.repo),
                ['src/alpha.py'],
                {'name': 'reviewer', 'model': 'test-model'},
                dict(os.environ, AGENTS_METRICS='off'),
            )
        self.assertIsNotNone(pack_file)
        pack_text = Path(pack_file).read_text(encoding='utf-8')
        self.assertIn('recommended_standards:', pack_text)
        self.assertIn('sliced_standards:', pack_text)
        self.assertIn('### python.md ::', pack_text)

    def test_cache_dir_reuses_pack_and_invalidates_on_edit(self):
        for args in (
            ('init', '-q'),
            ('config', 'user.name', 'Cache Test'),
            ('config', 'user.email', 'cache@example.test'),
            ('add', '.'),
            ('commit', '-qm', 'base'),
        ):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True)
        cache_dir = Path(self.temporary.name) / 'cp-cache'
        out1 = self.pack('--cache-dir', str(cache_dir), 'src/alpha.py')
        self.assertIn('src/alpha.py', out1)
        entries = list(cache_dir.glob('*.out'))
        self.assertEqual(len(entries), 1)
        sentinel = 'SENTINEL_CACHED_PACK\n'
        entries[0].write_text(sentinel, encoding='utf-8')
        out2 = self.pack('--cache-dir', str(cache_dir), 'src/alpha.py')
        self.assertEqual(out2, sentinel)

        self.write('src/alpha.py', 'def alpha_changed():\n    return 2\n')
        out3 = self.pack('--cache-dir', str(cache_dir), 'src/alpha.py')
        self.assertIn('alpha_changed', out3)
        self.assertEqual(len(list(cache_dir.glob('*.out'))), 2)

    def test_cache_invalidates_when_standard_markdown_changes(self):
        for args in (
            ('init', '-q'),
            ('config', 'user.name', 'Cache Test'),
            ('config', 'user.email', 'cache@example.test'),
            ('add', '.'),
            ('commit', '-qm', 'base'),
        ):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True)
        std_dir = Path(self.temporary.name) / 'cache-standards'
        std_dir.mkdir()
        python_std = std_dir / 'python.md'
        python_std.write_text('## Core\n\nOriginal rule.\n', encoding='utf-8')
        cache_dir = Path(self.temporary.name) / 'std-cache'

        first = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--standards-dir',
                str(std_dir),
                '--cache-dir',
                str(cache_dir),
                'src/alpha.py',
            )
        )
        self.assertIn(
            'Original rule.', first['sliced_standards']['sections'][0]['body']
        )
        self.assertEqual(len(list(cache_dir.glob('*.out'))), 1)

        python_std.write_text('## Core\n\nUpdated rule.\n', encoding='utf-8')
        second = json.loads(
            self.pack(
                '--format',
                'json',
                '--slice-standards',
                '--standards-dir',
                str(std_dir),
                '--cache-dir',
                str(cache_dir),
                'src/alpha.py',
            )
        )
        self.assertIn(
            'Updated rule.', second['sliced_standards']['sections'][0]['body']
        )
        self.assertEqual(len(list(cache_dir.glob('*.out'))), 2)

    def test_linked_worktree_discovers_callers_via_git_grep(self):
        for args in (
            ('init', '-q'),
            ('config', 'user.name', 'Worktree Test'),
            ('config', 'user.email', 'wt@example.test'),
            ('add', '.'),
            ('commit', '-qm', 'base'),
        ):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True)
        wt_dir = Path(self.temporary.name) / 'linked-wt'
        subprocess.run(
            [
                'git',
                '-C',
                str(self.repo),
                'worktree',
                'add',
                '-q',
                str(wt_dir),
                '-b',
                'wt',
            ],
            check=True,
        )
        module = load_script_module(SCRIPT, 'context_pack_worktree')
        contexts = {
            'src/alpha.py': {
                'stem': 'alpha',
                'pattern': module.re.compile(r'\balpha_run\b'),
                'hits': {'alpha_run': []},
                'candidates': [],
            }
        }
        self.assertTrue((wt_dir / '.git').is_file())
        self.assertTrue(
            module._git_grep_callers_and_tests(str(wt_dir), contexts, ['alpha_run'])
        )
        self.assertIn('src/caller.py:5', contexts['src/alpha.py']['hits']['alpha_run'])
        self.assertIn('tests/test_alpha.py', contexts['src/alpha.py']['candidates'])

    def test_jvm_files_recommend_standards_and_extract_declarations(self):
        self.write(
            'src/main/java/OrderService.java',
            'package app;\nimport java.util.List;\npublic class OrderService {\n'
            '    public void createOrder() {}\n'
            '    public Map<String, Integer> totals() {\n        return Map.of();\n    }\n'
            '    @Override public String toString() {\n        return "";\n    }\n'
            '}\n',
        )
        self.write(
            'src/main/kotlin/OrderController.kt',
            'package app\nimport org.springframework.web.bind.annotation.RestController\nclass OrderController {\n'
            '    suspend fun listOrders(): List<String> = emptyList()\n'
            '    private fun Map<String, Int>.total(): Int = values.sum()\n'
            '}\n'
            'fun <T> List<T>.second(): T = this[1]\n',
        )
        self.write('src/test/java/OrderServiceTest.java', 'class OrderServiceTest {}\n')
        self.write('src/test/kotlin/OrderSpec.kt', 'class OrderSpec {}\n')

        pack = json.loads(
            self.pack(
                '--format',
                'json',
                '--include-standards',
                'src/main/java/OrderService.java',
                'src/main/kotlin/OrderController.kt',
                'src/test/java/OrderServiceTest.java',
                'src/test/kotlin/OrderSpec.kt',
            )
        )
        stds = {item['standard'] for item in pack['recommended_standards']}
        self.assertTrue(
            {'jvm.md', 'code-design.md', 'code-style.md', 'test-quality.md'} <= stds
        )
        by_path = {entry['path']: entry for entry in pack['files']}
        java_entry = by_path['src/main/java/OrderService.java']
        self.assertIn('java.util.List', java_entry['imports'])
        self.assertEqual(
            [item['name'] for item in java_entry['outline']],
            ['OrderService', 'createOrder', 'totals', 'toString'],
        )
        kt_entry = by_path['src/main/kotlin/OrderController.kt']
        self.assertIn(
            'org.springframework.web.bind.annotation.RestController',
            kt_entry['imports'],
        )
        self.assertEqual(
            [item['name'] for item in kt_entry['outline']],
            ['OrderController', 'listOrders', 'total', 'second'],
        )

    def test_jvm_test_name_outside_test_directory_is_a_test(self):
        self.write('src/main/java/OrderServiceIT.java', 'class OrderServiceIT {}\n')

        pack = json.loads(
            self.pack(
                '--format',
                'json',
                '--include-standards',
                'src/main/java/OrderServiceIT.java',
            )
        )
        stds = {item['standard'] for item in pack['recommended_standards']}
        self.assertIn('test-quality.md', stds)

    def test_jvm_tokens_produce_async_http_and_sql_signals(self):
        self.write(
            'src/main/kotlin/OrderApi.kt',
            'package app\n'
            '@RestController\n'
            'class OrderApi(private val repo: OrderRepo) {\n'
            '    @Query("select o from Order o")\n'
            '    suspend fun orders(): List<Order> = repo.all()\n'
            '}\n',
        )

        pack = json.loads(
            self.pack(
                '--format', 'json', '--slice-standards', 'src/main/kotlin/OrderApi.kt'
            )
        )
        self.assertEqual(pack['sliced_standards']['signals'], ['async', 'http', 'sql'])


if __name__ == '__main__':
    unittest.main()
