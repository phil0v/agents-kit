import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS_DIR))

from _flow import ast_audit  # noqa: E402
from _flow.ast_audit import audit_python_diff  # noqa: E402
from _flow.diff_facts import extract_diff_facts, render_diff_facts_markdown  # noqa: E402


class AstAuditTests(unittest.TestCase):
    def _init_git_repo(self, repo):
        repo.mkdir(parents=True, exist_ok=True)
        for git_args in (
            ('init', '-q'),
            ('config', 'user.name', 'AST Audit Test'),
            ('config', 'user.email', 'ast@example.test'),
        ):
            self._git(*git_args, repo=repo)

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.repo = Path(self.temp_dir.name) / 'repo'
        self._init_git_repo(self.repo)

    def _git(self, *args, repo=None):
        target_repo = self.repo if repo is None else repo
        return subprocess.run(
            ['git', '-C', str(target_repo), *args],
            check=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        ).stdout

    def _write(self, rel_path, content, repo=None):
        target_repo = self.repo if repo is None else repo
        target = target_repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
        return target

    def _commit(self, files, message='commit', repo=None):
        for rel_path, content in files.items():
            self._write(rel_path, content, repo=repo)
            self._git('add', rel_path, repo=repo)
        self._git('commit', '-qm', message, repo=repo)

    def _diff(self, baseline='HEAD', repo=None):
        return self._git('diff', baseline, '--', repo=repo)

    def test_signature_narrowing_flags_incompatible_call_sites_across_cases(self):
        cases = (
            (
                'mandatory_arity_increased',
                'def compute(a):\n    return a\n',
                'def compute(a, b):\n    return a + b\n',
                'from src.mod import compute\n\nval = compute(1)\n',
                'from src.mod import compute\n\nval = compute(1, 2)\n',
                'compute',
            ),
            (
                'positional_moved_to_kwonly',
                'def compute(a, b=1):\n    return a + b\n',
                'def compute(a, *, b=1):\n    return a + b\n',
                'from src.mod import compute\n\nval = compute(1, 2)\n',
                'from src.mod import compute\n\nval = compute(1, b=2)\n',
                'compute',
            ),
            (
                'param_moved_to_posonly',
                'def compute(a, b):\n    return a + b\n',
                'def compute(a, /, b):\n    return a + b\n',
                'from src.mod import compute\n\nval = compute(a=1, b=2)\n',
                'from src.mod import compute\n\nval = compute(1, 2)\n',
                'compute',
            ),
            (
                'keyword_param_renamed',
                'def compute(a, mode=1):\n    return a + mode\n',
                'def compute(a, kind=1):\n    return a + kind\n',
                'from src.mod import compute\n\nval = compute(1, mode=2)\n',
                'from src.mod import compute\n\nval = compute(1, kind=2)\n',
                'compute',
            ),
            (
                'required_kwonly_added',
                'def compute(a, *, flag=False):\n    return a\n',
                'def compute(a, *, flag):\n    return a\n',
                'from src.mod import compute\n\nval = compute(1)\n',
                'from src.mod import compute\n\nval = compute(1, flag=True)\n',
                'compute',
            ),
        )
        for name, base_src, new_src, bad_caller, good_caller, symbol in cases:
            with self.subTest(case=name):
                case_dir = Path(self.temp_dir.name) / f'case-{name}'
                self._init_git_repo(case_dir)
                self._commit(
                    {
                        'src/mod.py': base_src,
                        'src/bad_caller.py': bad_caller,
                        'src/good_caller.py': good_caller,
                        'tests/test_mod.py': f'def test_it():\n    assert "{symbol}"\n',
                    },
                    message='base',
                    repo=case_dir,
                )
                self._write('src/mod.py', new_src, repo=case_dir)
                diff_text = self._diff(repo=case_dir)

                findings = audit_python_diff(diff_text, repo_root=case_dir)
                mismatch = [f for f in findings if f['kind'] == 'signature_mismatch']
                self.assertEqual(len(mismatch), 1, findings)
                self.assertEqual(mismatch[0]['file'], 'src/bad_caller.py')
                self.assertEqual(mismatch[0]['line'], 3)
                self.assertEqual(mismatch[0]['symbol'], symbol)

    def test_method_signature_narrowing_ignores_unrelated_stdlib_calls(self):
        self._commit(
            {
                'src/worker.py': (
                    'class Runner:\n    def execute(self, job):\n        return job\n'
                ),
                'src/caller.py': (
                    'import subprocess\n'
                    'from src.worker import Runner\n\n'
                    'def dispatch_job(job):\n'
                    '    subprocess.run(["echo", "ok"])\n'
                    '    return Runner().execute(job)\n'
                ),
                'tests/test_worker.py': 'def test_runner():\n    assert True\n',
            }
        )
        self._write(
            'src/worker.py',
            (
                'class Runner:\n'
                '    def execute(self, job, timeout):\n'
                '        return (job, timeout)\n'
            ),
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        mismatch = [f for f in findings if f['kind'] == 'signature_mismatch']
        self.assertEqual(len(mismatch), 1, findings)
        self.assertEqual(mismatch[0]['file'], 'src/caller.py')
        self.assertEqual(mismatch[0]['line'], 6)
        self.assertEqual(mismatch[0]['symbol'], 'Runner.execute')

    def test_method_signature_narrowing_ignores_unrelated_non_builtin_calls(self):
        self._commit(
            {
                'src/worker.py': (
                    'class Validator:\n    def validate(self, payload):\n        return payload\n'
                ),
                'src/real_caller.py': (
                    'from src.worker import Validator\n\n'
                    'def check_real(payload):\n'
                    '    return Validator().validate(payload)\n'
                ),
                'src/unrelated.py': (
                    'def check_other(other):\n    return other.validate({"ok": True})\n'
                ),
                'tests/test_worker.py': 'def test_validator():\n    assert True\n',
            }
        )
        self._write(
            'src/worker.py',
            (
                'class Validator:\n'
                '    def validate(self, payload, strict):\n'
                '        return (payload, strict)\n'
            ),
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        mismatch = [f for f in findings if f['kind'] == 'signature_mismatch']
        self.assertEqual(len(mismatch), 1, findings)
        self.assertEqual(mismatch[0]['file'], 'src/real_caller.py')
        self.assertEqual(mismatch[0]['line'], 4)
        self.assertEqual(mismatch[0]['symbol'], 'Validator.validate')

    def test_diff_parser_keeps_hunk_active_across_plus_plus_lines(self):
        self._commit(
            {
                'src/parser_target.py': 'def existing():\n    return 1\n',
                'tests/test_parser_target.py': (
                    'def test_existing():\n    assert existing() == 1\n'
                ),
            }
        )
        self._write(
            'src/parser_target.py',
            (
                'BANNER = """\n'
                '++ b/src/other.py\n'
                '++ marker line\n'
                '"""\n\n\n'
                'def added_after_plus_plus():\n'
                '    try:\n'
                '        return 1\n'
                '    except Exception:\n'
                '        pass\n'
            ),
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        swallowed = [f for f in findings if f['kind'] == 'swallowed_exception']
        self.assertEqual(
            [(f['file'], f['line']) for f in swallowed],
            [('src/parser_target.py', 10)],
        )
        untested = [f for f in findings if f['kind'] == 'untested_public_function']
        self.assertEqual(
            [(f['file'], f['line'], f['symbol']) for f in untested],
            [('src/parser_target.py', 7, 'added_after_plus_plus')],
        )

    def test_swallowed_broad_exceptions_flagged_only_on_changed_noop_handlers(self):
        self._commit(
            {
                'src/handlers.py': (
                    'def existing():\n'
                    '    try:\n'
                    '        return 1\n'
                    '    except Exception:\n'
                    '        pass\n'
                ),
                'tests/test_handlers.py': (
                    'def test_handlers():\n    assert "existing" and "updated"\n'
                ),
            }
        )
        self._write(
            'src/handlers.py',
            (
                'def existing():\n'
                '    try:\n'
                '        return 1\n'
                '    except Exception:\n'
                '        pass\n\n'
                'def updated():\n'
                '    try:\n'
                '        return 2\n'
                '    except:\n'
                '        pass\n'
                '    try:\n'
                '        return 3\n'
                '    except Exception:\n'
                '        ...\n'
                '    try:\n'
                '        return 4\n'
                '    except ValueError:\n'
                '        pass\n'
                '    try:\n'
                '        return 5\n'
                '    except Exception as err:\n'
                '        raise RuntimeError("boom") from err\n'
            ),
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        swallowed = [f for f in findings if f['kind'] == 'swallowed_exception']
        self.assertEqual(
            [(f['file'], f['line']) for f in swallowed],
            [
                ('src/handlers.py', 10),
                ('src/handlers.py', 14),
            ],
        )

    def test_unclosed_open_calls_flagged_outside_with_and_direct_return(self):
        self._commit(
            {
                'src/files.py': 'def placeholder():\n    return None\n',
                'tests/test_files.py': (
                    'def test_files():\n'
                    '    assert "read_bad" and "read_in_lock" and "read_good" and "open_direct"\n'
                ),
            }
        )
        self._write(
            'src/files.py',
            (
                'import contextlib\n\n'
                'def read_bad(path):\n'
                '    handle = open(path, encoding="utf-8")\n'
                '    return handle.read()\n\n'
                'def read_in_lock(lock, path):\n'
                '    with lock:\n'
                '        return open(path).read()\n\n'
                'def read_good(path):\n'
                '    with open(path, encoding="utf-8") as handle:\n'
                '        return handle.read()\n\n'
                'async def read_async(path):\n'
                '    async with open(path) as handle:\n'
                '        return handle\n\n'
                'def open_direct(path):\n'
                '    return open(path, encoding="utf-8")\n\n'
                'def read_exit_stack(path):\n'
                '    with contextlib.ExitStack() as stack:\n'
                '        return stack.enter_context(open(path))\n'
            ),
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        unclosed = [f for f in findings if f['kind'] == 'unclosed_open']
        self.assertEqual(
            [(f['file'], f['line']) for f in unclosed],
            [
                ('src/files.py', 4),
                ('src/files.py', 9),
            ],
        )

    def test_untested_public_top_level_functions_detected_and_untracked_tests_counted(
        self,
    ):
        self._commit(
            {
                'src/api.py': 'def existing_tested():\n    return 1\n',
                'tests/test_api.py': 'def test_existing():\n    assert existing_tested() == 1\n',
            }
        )
        self._write(
            'src/api.py',
            (
                'def existing_tested():\n'
                '    return 1\n\n'
                'def _private_helper():\n'
                '    return 2\n\n'
                'def new_covered_later():\n'
                '    return 3\n\n'
                'def new_untested():\n'
                '    return 4\n'
            ),
        )
        self._write(
            'tests/test_extra.py',
            'from src.api import new_covered_later\n\ndef test_cov():\n    assert new_covered_later() == 3\n',
        )
        findings = audit_python_diff(self._diff(), repo_root=self.repo)
        untested = [f for f in findings if f['kind'] == 'untested_public_function']
        self.assertEqual(len(untested), 1, findings)
        self.assertEqual(untested[0]['file'], 'src/api.py')
        self.assertEqual(untested[0]['symbol'], 'new_untested')
        self.assertEqual(untested[0]['line'], 10)

    def test_clean_diff_produces_zero_ast_findings_and_respects_baseline(self):
        self._commit(
            {
                'src/clean.py': 'def greet(name):\n    return f"hi {name}"\n',
                'tests/test_clean.py': 'from src.clean import greet\n\ndef test_greet():\n    assert greet("a") == "hi a"\n',
            },
            message='v1',
        )
        self._commit(
            {
                'src/clean.py': (
                    'def greet(name, punctuation="!"):\n'
                    '    with open("msg.txt", encoding="utf-8") as handle:\n'
                    '        _ = handle.read()\n'
                    '    try:\n'
                    '        return f"hi {name}{punctuation}"\n'
                    '    except ValueError as err:\n'
                    '        raise RuntimeError("bad") from err\n'
                ),
            },
            message='v2',
        )
        diff_from_v1 = self._diff('HEAD~1')
        facts = extract_diff_facts(diff_from_v1, repo_root=self.repo, baseline='HEAD~1')
        self.assertEqual(facts['ast_findings'], [])
        self.assertNotIn('Python AST findings:', render_diff_facts_markdown(facts))

    def test_missing_or_cached_baseline_in_repo_without_commits_treats_files_as_new(
        self,
    ):
        self._write('src/fresh.py', 'def fresh_api():\n    return 1\n')
        self._git('add', 'src/fresh.py')
        diff_text = self._git('diff', '--cached', '--')
        for baseline in (None, '--cached'):
            with self.subTest(baseline=baseline):
                facts = extract_diff_facts(
                    diff_text, repo_root=self.repo, baseline=baseline
                )
                self.assertEqual(
                    [
                        (f['kind'], f['file'], f['symbol'])
                        for f in facts['ast_findings']
                    ],
                    [('untested_public_function', 'src/fresh.py', 'fresh_api')],
                )

    def test_failed_baseline_lookup_reports_only_changed_functions(self):
        self._commit(
            {
                'src/stable.py': (
                    'def untouched_api():\n    return 1\n\n'
                    'def edited_api():\n    return 2\n'
                ),
                'src/added.py': 'VALUE = 1\n',
            }
        )
        self._write(
            'src/stable.py',
            ('def untouched_api():\n    return 1\n\ndef edited_api():\n    return 3\n'),
        )
        self._write('src/new_file.py', 'def brand_new_api():\n    return 4\n')
        self._git('add', 'src/new_file.py')
        diff_text = self._diff()
        real_run = ast_audit.subprocess.run

        def show_times_out(cmd, *args, **kwargs):
            if 'show' in cmd:
                raise subprocess.TimeoutExpired(cmd, kwargs.get('timeout'))
            return real_run(cmd, *args, **kwargs)

        def untested(findings):
            return sorted(
                (f['file'], f['symbol'])
                for f in findings
                if f['kind'] == 'untested_public_function'
            )

        expected = [
            ('src/new_file.py', 'brand_new_api'),
            ('src/stable.py', 'edited_api'),
        ]
        with self.subTest(failure='unknown baseline revision'):
            findings = audit_python_diff(
                diff_text, repo_root=self.repo, baseline='no-such-ref'
            )
            self.assertEqual(untested(findings), expected)
        with self.subTest(failure='baseline file read timeout'):
            with mock.patch.object(
                ast_audit.subprocess, 'run', side_effect=show_times_out
            ):
                findings = audit_python_diff(diff_text, repo_root=self.repo)
            self.assertEqual(untested(findings), expected)

    def test_render_diff_facts_markdown_caps_ast_findings_at_fifteen(self):
        self._commit({'src/many.py': 'def base():\n    return 0\n'})
        lines = ['def base():\n    return 0\n']
        for idx in range(20):
            lines.append(f'def pub_{idx}():\n    return {idx}\n')
        self._write('src/many.py', '\n'.join(lines))
        facts = extract_diff_facts(self._diff(), repo_root=self.repo)
        self.assertEqual(len(facts['ast_findings']), 20)
        markdown = render_diff_facts_markdown(facts)
        rendered_items = [
            line for line in markdown.splitlines() if line.startswith('  - `[')
        ]
        self.assertEqual(len(rendered_items), 15)

    def test_diff_facts_skip_paths_under_bare_venv_directory(self):
        self._commit(
            {
                'src/mod.py': 'def legacy_helper():\n    return 42\n',
                'src/caller.py': 'from src.mod import legacy_helper\n',
                'venv/lib/ref.py': 'from src.mod import legacy_helper\n',
            }
        )
        self._write('src/mod.py', '')
        self._write(
            'venv/lib/ref.py',
            'from src.mod import legacy_helper\n\n\n'
            'def vendored_helper():\n    return legacy_helper()\n',
        )

        facts = extract_diff_facts(self._diff(), repo_root=self.repo)

        refs = facts['residual_references'].get('legacy_helper') or []
        self.assertEqual([ref['path'] for ref in refs], ['src/caller.py'])
        self.assertEqual([item['path'] for item in facts['changed_definitions']], [])


if __name__ == '__main__':
    unittest.main()
