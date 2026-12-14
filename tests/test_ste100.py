from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import REPOSITORY as ROOT, load_script_module

SCRIPT = ROOT / 'tools' / 'ste100.py'
STE100 = load_script_module(SCRIPT, 'ste100')


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )


class Ste100Tests(unittest.TestCase):
    def _scan_markdown(self, body: str, name: str = 'sample.md') -> list[object]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_text(body, encoding='utf-8')
            return STE100.scan([str(path)])

    def test_clean_markdown_exits_zero_with_no_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clean.md'
            path.write_text(
                '---\n'
                'name: sample\n'
                'argument-hint: "[path]"\n'
                '---\n\n'
                '# Sample\n\n'
                'Run the check on the file.\n'
                'The script reads the input and prints the result.\n',
                encoding='utf-8',
            )
            proc = _run_cli([str(path)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, '')

    def test_findings_exit_one_with_path_line_rule_and_excerpt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bad.md'
            path.write_text('You should run this.\n', encoding='utf-8')
            proc = _run_cli([str(path)])
        self.assertEqual(proc.returncode, 1)
        self.assertIn(':1 modal_token:', proc.stdout)
        self.assertIn('You should run this.', proc.stdout)

    def test_missing_path_exits_two(self) -> None:
        proc = _run_cli(['/nonexistent/path/ste100-missing.md'])
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.strip())

    def test_modal_and_latinism_tokens_flagged_with_hints(self) -> None:
        cases = [
            ("Don't edit the file.", "don't"),
            ('The tool may fail.', 'may'),
            ('The tool might fail.', 'might'),
            ('You should stop.', 'should'),
            ('Send it via email.', 'via'),
            ('One check per file.', 'per'),
            ('Compare alpha vs beta.', 'vs'),
            ('Compare alpha versus beta.', 'versus'),
        ]
        for line, token in cases:
            with self.subTest(token=token):
                findings = self._scan_markdown(line + '\n')
                rules = [(f.rule, f.message) for f in findings]
                self.assertTrue(
                    any(
                        rule == 'modal_token' and f'"{token}"' in msg
                        for rule, msg in rules
                    ),
                    f'expected modal_token for {token!r}, got {rules}',
                )

    def test_filler_and_extra_tokens_flagged(self) -> None:
        tokens = (
            'require',
            'required',
            'provide',
            'perform',
            'obtain',
            'determine',
            'prefer',
            'avoid',
            'whether',
            'multiple',
            'additional',
            'currently',
            'automatically',
            'existing',
            'remaining',
            'otherwise',
            'thus',
            'therefore',
        )
        for token in tokens:
            with self.subTest(token=token):
                findings = self._scan_markdown(f'The tool uses {token} values.\n')
                self.assertTrue(
                    any(
                        f.rule == 'filler_token' and f'"{token}"' in f.message
                        for f in findings
                    ),
                    f'expected filler_token for {token!r}, got {findings}',
                )

    def test_hyphen_counts_as_word_boundary_for_token_matching(self) -> None:
        findings = self._scan_markdown('Use per-file checks.\n')
        self.assertTrue(
            any(f.rule == 'modal_token' and '"per"' in f.message for f in findings)
        )

    def test_non_us_spellings_flagged_with_us_hint(self) -> None:
        cases = (
            ('licence', 'license'),
            ('synchronise', 'synchronize'),
            ('minimise', 'minimize'),
            ('hypothesise', 'hypothesize'),
            ('neighbouring', 'neighboring'),
        )
        for uk, us in cases:
            with self.subTest(uk=uk):
                findings = self._scan_markdown(f'Check the {uk} rule.\n')
                self.assertTrue(
                    any(f.rule == 'spelling' and us in f.message for f in findings),
                    f'expected spelling hint {us!r} for {uk!r}, got {findings}',
                )

    def test_slash_pair_flagged_in_prose_and_ignored_in_backticks(self) -> None:
        findings = self._scan_markdown('Use read/write mode and `read/write` paths.\n')
        slash = [f for f in findings if f.rule == 'slash_pair']
        self.assertEqual(len(slash), 1)
        self.assertIn('read/write', slash[0].message)

    def test_passive_voice_flagged_on_imperative_line_only(self) -> None:
        text = (
            'Ensure the file is closed.\n'
            'The file is closed.\n'
            'Read the guide. Its output is replaced.\n'
        )
        findings = self._scan_markdown(text)
        passive = [f for f in findings if f.rule == 'passive_voice']
        self.assertEqual([(f.line, f.rule) for f in passive], [(1, 'passive_voice')])

    def test_long_sentences_produce_no_finding(self) -> None:
        procedural = 'Run ' + ' '.join(f'word{i}' for i in range(40)) + '.'
        descriptive = 'The ' + ' '.join(f'word{i}' for i in range(40)) + '.'
        cases = {
            'procedural': procedural,
            'descriptive': descriptive,
            'table row': '| ' + procedural + ' | Short cell. |',
        }
        for kind, body in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(self._scan_markdown(body + '\n'), [])

    def test_skips_fences_frontmatter_comments_backticks_links_and_anchor_quotes(
        self,
    ) -> None:
        body = (
            '<!-- flow:frontmatter -->\n'
            '---\n'
            'description: You should never fail here via frontmatter.\n'
            '---\n\n'
            '<!-- flow:example You should ignore comments via licence -->\n\n'
            '```sh\n'
            '<!-- unclosed comment inside fence\n'
            'echo "You should ignore fences via licence"\n'
            '```\n\n'
            'Read `should/via/licence` and [guide](https://example.com/should/via/licence).\n'
            'See `src/app.py:1` "You should ignore anchor quotes via licence".\n'
            "See `src/app.py:2` 'You should ignore single quotes via licence'.\n"
            'test: python3 -m unittest should/via/licence\n'
        )
        self.assertEqual(self._scan_markdown(body), [])

    def test_toml_scans_only_description_and_instructions_and_skips_double_quoted_spans(
        self,
    ) -> None:
        toml_body = (
            'name = "should-ignore-name"\n'
            'other = "You should ignore other keys via licence."\n'
            'description = "You may check this description."\n'
            "instructions = '''\n"
            'Run the check on "you should ignore quoted phrases via licence".\n'
            'You should fix this line.\n'
            "'''\n"
            '[nested]\n'
            'description = "You should ignore nested table keys."\n'
        )
        findings = self._scan_markdown(toml_body, name='role.toml')
        self.assertEqual(
            [(f.line, f.rule) for f in findings],
            [(3, 'modal_token'), (6, 'modal_token')],
        )

    def test_generated_trees_skipped_in_default_and_explicit_directory_scans(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            kept = fake_root / 'standards' / 'rule.md'
            kept.parent.mkdir(parents=True)
            kept.write_text('You should edit this.\n', encoding='utf-8')

            skipped = fake_root / 'plugins' / 'code-flow' / 'standards' / 'rule.md'
            skipped.parent.mkdir(parents=True)
            skipped.write_text('You should skip this.\n', encoding='utf-8')

            default_findings = STE100.scan(root=fake_root)
            self.assertEqual(
                [(f.path, f.rule) for f in default_findings],
                [('standards/rule.md', 'modal_token')],
            )

            explicit_findings = STE100.scan(
                [str(fake_root / 'plugins' / 'code-flow')], root=fake_root
            )
            self.assertEqual(explicit_findings, [])

    def test_default_scan_set_includes_expected_roots_and_excludes_generated_trees(
        self,
    ) -> None:
        files = STE100.collect_default_files()
        rel_paths = [p.relative_to(ROOT).as_posix() for p in files]
        self.assertIn('README.md', rel_paths)
        self.assertIn('AGENTS.md', rel_paths)
        self.assertTrue(any(p.startswith('standards/') for p in rel_paths))
        self.assertTrue(any(p.startswith('roles/') for p in rel_paths))
        for generated in STE100.GENERATED_TREES:
            self.assertFalse(
                any(p.startswith(generated) for p in rel_paths),
                f'generated tree {generated} must not be scanned',
            )

    def test_default_scan_set_of_repository_is_clean(self) -> None:
        proc = subprocess.run(
            [sys.executable, 'tools/ste100.py'],
            cwd=Path(__file__).resolve().parent.parent,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            proc.returncode,
            0,
            'default scan set must be clean:\n' + proc.stdout + proc.stderr,
        )


if __name__ == '__main__':
    unittest.main()
