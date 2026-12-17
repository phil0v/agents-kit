import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import (
    CANONICAL_STANDARDS,
    REPOSITORY,
    STANDARDS,
    SYNC_STANDARDS,
    copy_repository,
    load_script_module,
)


FLOW = 'plugins/code-flow/standards'
REVIEWER_REFERENCES = 'plugins/code-quality/skills/code-reviewer/references'
REVIEWER_DIR = 'plugins/code-quality/skills/code-reviewer'
DIRECTORIES = (FLOW, REVIEWER_REFERENCES, REVIEWER_DIR)


def canon(*regions):
    return "".join(regions)


class SyncStandardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sync = load_script_module(SYNC_STANDARDS, 'sync_standards_script')
        cls.targets = {name: cls.sync.HOMES[name] for name in cls.sync.SPECS}

    def copy_repository(self, directory):
        return copy_repository(directory, ('sync-standards.py',), ('code-quality',))

    def run_sync(self, repository, *arguments):
        return subprocess.run(
            [sys.executable, str(repository / 'tools/sync-standards.py'), *arguments],
            capture_output=True,
            text=True,
        )

    def snapshot(self, repository):
        paths = [
            path
            for directory in DIRECTORIES
            for path in (repository / directory).iterdir()
            if path.is_file()
        ]
        return {str(path.relative_to(repository)): path.read_bytes() for path in paths}

    def render(self, text, variant, alts=None, name='canon.md'):
        return self.sync.emit(
            self.sync.parse(text, name), text, variant, alts or {}, name
        )

    def test_committed_copies_reproduce_from_canon_byte_for_byte(self):
        rendered = self.sync.render_all(REPOSITORY)
        self.assertEqual(
            set(rendered),
            {target for pair in self.targets.values() for target in pair}
            | {f'{FLOW}/rules-index.json', f'{REVIEWER_REFERENCES}/rules-index.json'},
        )
        self.assertEqual(set(self.sync.HOMES), set(self.sync.SPECS))
        self.assertEqual(
            {Path(pair[0]).name for pair in self.targets.values()}, set(self.sync.SPECS)
        )
        self.assertEqual(
            {Path(pair[1]).name for pair in self.targets.values()} - {'SKILL.md'},
            set(self.sync.SPECS) - {'code-reviewer.md'},
        )
        self.assertEqual(
            self.sync.REPO_ROOT / self.sync.CANONICAL_STANDARDS, CANONICAL_STANDARDS
        )
        self.assertEqual(self.sync.REPO_ROOT / FLOW, STANDARDS)
        self.assertEqual(
            {path.name for path in STANDARDS.iterdir() if path.is_file()},
            set(self.sync.SPECS) | {'rules-index.json'},
        )
        for relative, text in sorted(rendered.items()):
            with self.subTest(copy=relative):
                self.assertEqual(
                    (REPOSITORY / relative).read_bytes(), text.encode('utf-8')
                )
                self.assertNotRegex(text, r'<!--')
                self.assertNotIn(b'](<package>/', text.encode('utf-8'))
                self.assertNotIn(b'../', text.encode('utf-8')) if relative.startswith(
                    FLOW
                ) else None
                self.assertNotRegex(text, r'\n{3,}')

    def test_every_copy_comes_from_one_canon_render(self):
        for name, (flow, quality) in sorted(self.targets.items()):
            with self.subTest(standard=name):
                source = REPOSITORY / self.sync.CANONICAL_STANDARDS / name
                self.assertTrue(source.is_file(), source)
                pair = self.sync.render(name, self.sync.SPECS[name], REPOSITORY)
                self.assertEqual(set(pair), {flow, quality})
                self.assertEqual(
                    pair[flow].encode('utf-8'), (REPOSITORY / flow).read_bytes()
                )
                self.assertEqual(
                    pair[quality].encode('utf-8'), (REPOSITORY / quality).read_bytes()
                )

    def test_check_passes_on_the_committed_tree(self):
        result = subprocess.run(
            [sys.executable, str(SYNC_STANDARDS), '--check'],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_check_detects_drifted_and_missing_copies_and_sync_restores_them(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            self.assertEqual(self.run_sync(repository, '--check').returncode, 0)
            drifted = repository / FLOW / 'symfony.md'
            drifted.write_text('drifted\n', encoding='utf-8')
            missing = repository / FLOW / 'golang.md'
            missing.unlink()
            flow_retired = repository / FLOW / 'retired.md'
            flow_retired.write_text('retired flow\n', encoding='utf-8')
            copy_drifted = repository / REVIEWER_REFERENCES / 'frontend.md'
            copy_drifted.write_text('left behind\n', encoding='utf-8')
            copy_missing = repository / REVIEWER_REFERENCES / 'code-style.md'
            copy_missing.unlink()
            (repository / REVIEWER_REFERENCES / 'golang.md').write_text(
                'stale extra\n', encoding='utf-8'
            )
            ref_retired = repository / REVIEWER_REFERENCES / 'retired.md'
            ref_retired.write_text('retired ref\n', encoding='utf-8')
            skill = repository / f'{REVIEWER_DIR}/SKILL.md'
            skill_before = skill.read_bytes()
            skill.write_text('stale skill\n', encoding='utf-8')
            protocol = repository / f'{REVIEWER_REFERENCES}/review-protocol.md'
            protocol_before = protocol.read_bytes()
            protocol.write_text('stale protocol\n', encoding='utf-8')
            unmanaged_note = repository / REVIEWER_DIR / 'notes.txt'
            unmanaged_note.write_text('keep note\n', encoding='utf-8')
            unmanaged_script = repository / REVIEWER_DIR / 'scripts' / 'helper.py'
            unmanaged_script.parent.mkdir(exist_ok=True)
            unmanaged_script.write_text('# keep helper\n', encoding='utf-8')

            check = self.run_sync(repository, '--check')
            self.assertEqual(check.returncode, 1, check.stderr)
            self.assertEqual(check.stdout, '')
            self.assertEqual(
                check.stderr.strip(),
                'stale standards: '
                f'{FLOW}/golang.md {FLOW}/retired.md {FLOW}/symfony.md '
                f'{REVIEWER_DIR}/SKILL.md '
                f'{REVIEWER_REFERENCES}/code-style.md {REVIEWER_REFERENCES}/frontend.md '
                f'{REVIEWER_REFERENCES}/golang.md {REVIEWER_REFERENCES}/retired.md '
                f'{REVIEWER_REFERENCES}/review-protocol.md',
            )
            self.assertEqual(skill.read_text(encoding='utf-8'), 'stale skill\n')
            self.assertFalse(missing.exists())

            written = self.run_sync(repository)
            self.assertEqual(written.returncode, 0, written.stderr)
            self.assertIn(
                f'flow standards: wrote {len(self.targets) + 1} files', written.stdout
            )
            self.assertIn(f'{REVIEWER_DIR}: wrote 1 files', written.stdout)
            self.assertFalse(flow_retired.exists())
            self.assertFalse(ref_retired.exists())
            self.assertEqual(unmanaged_note.read_text(encoding='utf-8'), 'keep note\n')
            self.assertEqual(
                unmanaged_script.read_text(encoding='utf-8'), '# keep helper\n'
            )
            self.assertEqual(skill.read_bytes(), skill_before)
            self.assertEqual(protocol.read_bytes(), protocol_before)
            self.assertNotEqual(
                (repository / REVIEWER_REFERENCES / 'golang.md').read_text(
                    encoding='utf-8'
                ),
                'stale extra\n',
            )
            for relative, text in self.sync.render_all(REPOSITORY).items():
                self.assertEqual(
                    (repository / relative).read_text(encoding='utf-8'), text, relative
                )
            self.assertEqual(self.run_sync(repository, '--check').returncode, 0)

    def test_canon_links_stay_inside_the_canon_directory_and_name_a_standard(self):
        for source in sorted(CANONICAL_STANDARDS.glob('*.md')):
            with self.subTest(canon=source.name):
                text = source.read_text(encoding='utf-8')
                self.assertNotIn('../', text)
                for name in self.sync.CANON_LINK.findall(text):
                    self.assertIn(name, self.sync.HOMES, (source.name, name))
                self.assertNotRegex(text, r'\]\((?!<package>/standards/)[a-z-]+\.md\)')

    def test_canon_link_rewrites_to_a_relative_path_per_target_directory(self):
        text = 'a [code style](<package>/standards/code-style.md>) and [frontend](<package>/standards/frontend.md>) and [skill](<package>/standards/code-reviewer.md>) tail'
        self.assertEqual(
            self.sync.lay(f'{FLOW}/frontend.md', text, 'x'),
            'a [code style](code-style.md) and [frontend](frontend.md) and [skill](code-reviewer.md) tail',
        )
        self.assertEqual(
            self.sync.lay(f'{REVIEWER_REFERENCES}/frontend.md', text, 'x'),
            'a [code style](code-style.md) and [frontend](frontend.md) and [skill](../SKILL.md) tail',
        )
        self.assertEqual(
            self.sync.lay(f'{REVIEWER_DIR}/SKILL.md', text, 'x'),
            'a [code style](references/code-style.md) and [frontend](references/frontend.md) and [skill](SKILL.md) tail',
        )
        literal = '`<package>/standards/code-style.md`'
        self.assertEqual(self.sync.lay(f'{FLOW}/frontend.md', literal, 'x'), literal)
        unknown = '[x](<package>/standards/unknown.md>)'
        self.assertTrue(self.sync.CANON_LINK.findall(unknown))
        with self.assertRaises(self.sync.SyncError):
            self.sync.lay(f'{FLOW}/frontend.md', unknown, 'x')
        malformed = '[x](<package>/standards/foo.md)'
        with self.assertRaises(self.sync.SyncError):
            self.sync.lay(f'{FLOW}/frontend.md', malformed, 'x')

    def test_workflow_render_swaps_paired_regions_and_drops_standalone_only_regions(
        self,
    ):
        text = canon(
            '<!-- flow:header -->\n',
            '# Title\n',
            '<!-- /flow:header -->\n',
            '<!-- flow-alt:header -->\n',
            'Workflow routing.\n',
            '<!-- /flow-alt:header -->\n',
            '\n',
            'Band of <!-- flow:link -->[code style](<package>/standards/code-style.md>)<!-- /flow:link -->',
            '<!-- flow-alt:link -->`<package>/standards/code-style.md`<!-- /flow-alt:link -->: tail\n',
            '<!-- flow:only -->\n',
            'Standalone only.\n',
            '<!-- /flow:only -->\n',
            'Shared.\n',
            '<!-- flow:none -->\n',
            '<!-- /flow:none -->\n',
            '<!-- flow-alt:none -->\n',
            'Workflow only.\n',
            '<!-- /flow-alt:none -->\n',
            'End\n',
        )
        self.assertEqual(
            self.render(text, self.sync.FLOW),
            'Workflow routing.\n\nBand of `<package>/standards/code-style.md`: tail\nShared.\nWorkflow only.\nEnd\n',
        )
        self.assertEqual(
            self.render(text, self.sync.STANDALONE),
            '# Title\n\nBand of [code style](<package>/standards/code-style.md>): tail\nStandalone only.\nShared.\nEnd\n',
        )

    def test_generator_alt_replaces_the_plain_region_in_the_workflow_copy(self):
        text = '<!-- flow:scope -->Keep.<!-- /flow:scope --><!-- flow-alt:scope -->Unused.<!-- /flow-alt:scope -->\n'
        tree = self.sync.parse(text, 'canon.md')
        self.assertEqual(self.sync.check_pairs(tree, 'canon.md'), {'scope'})
        self.assertEqual(
            self.render(text, self.sync.FLOW, {'scope': 'Generated.'}), 'Generated.\n'
        )
        self.assertEqual(
            self.render(text, self.sync.STANDALONE, {'scope': 'Generated.'}), 'Keep.\n'
        )
        with self.assertRaises(self.sync.SyncError) as ctx:
            self.render(text, self.sync.FLOW, {'missing': 'x'})
        self.assertIn('exactly one flow:missing', str(ctx.exception))
        unpaired = self.sync.parse(
            text.replace('<!-- flow:scope -->Keep.<!-- /flow:scope -->', ''), 'canon.md'
        )
        with self.assertRaises(self.sync.SyncError) as ctx:
            self.sync.check_pairs(unpaired, 'canon.md')
        self.assertIn('flow-alt:scope has no flow:scope', str(ctx.exception))

    def test_unpaired_mismatched_and_unclosed_markers_fail_loudly(self):
        cases = {
            'alt without plain': '<!-- flow-alt:x -->\nA\n<!-- /flow-alt:x -->\n',
            'plain closed by alt': '<!-- flow:x -->\nA\n<!-- /flow-alt:x -->\n',
            'closing without opening': 'A\n<!-- /flow:x -->\n',
            'unclosed': '<!-- flow:x -->\nA\n',
            'nested mismatch': '<!-- flow:x -->\n<!-- flow:y -->\nA\n<!-- /flow:x -->\n<!-- /flow:y -->\n',
            'duplicate plain': '<!-- flow:x -->\nA\n<!-- /flow:x -->\n<!-- flow:x -->\nB\n<!-- /flow:x -->\n',
            'duplicate alt': '<!-- flow:x -->\nA\n<!-- /flow:x -->\n<!-- flow-alt:x -->\nB\n<!-- /flow-alt:x -->\n<!-- flow-alt:x -->\nC\n<!-- /flow-alt:x -->\n',
            'cross-depth alt at root': '<!-- flow:outer -->\n<!-- flow:inner -->A<!-- /flow:inner -->\n<!-- /flow:outer -->\n<!-- flow-alt:inner -->B<!-- /flow-alt:inner -->\n',
            'cross-depth alt nested': '<!-- flow:inner -->A<!-- /flow:inner -->\n<!-- flow:outer -->\n<!-- flow-alt:inner -->B<!-- /flow-alt:inner -->\n<!-- /flow:outer -->\n',
        }
        for label, text in cases.items():
            with self.subTest(case=label), self.assertRaises(self.sync.SyncError):
                tree = self.sync.parse(text, 'canon.md')
                self.sync.check_pairs(tree, 'canon.md')
                self.sync.emit(tree, text, self.sync.STANDALONE, {}, 'canon.md')

    def test_malformed_canon_fails_before_any_copy_is_written(self):
        mutations = {
            'header opening removed': lambda text: text.replace(
                '<!-- flow:header -->\n', '', 1
            ),
            'header alt left unpaired': lambda text: text.replace(
                '<!-- flow:header -->', '<!-- flow:other -->', 1
            ),
            'region closing removed': lambda text: text.replace(
                '<!-- /flow:scope -->', '', 1
            ),
            'malformed closing marker': lambda text: text.replace(
                '<!-- /flow:scope -->', '<!-- /flow-scope -->', 1
            ),
            'malformed opening marker leaks': lambda text: text.replace(
                '<!-- flow:scope -->', '<!-- flow:scope->', 1
            ),
            'scope region duplicated': lambda text: (
                text + '<!-- flow:scope -->\nDuplicate.\n<!-- /flow:scope -->\n'
            ),
            'malformed canon link': lambda text: (
                text + '\nSee [x](<package>/standards/foo.md).\n'
            ),
        }
        for label, mutate in mutations.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                repository = self.copy_repository(directory)
                source = repository / self.sync.CANONICAL_STANDARDS / 'frontend.md'
                source.write_text(
                    mutate(source.read_text(encoding='utf-8')), encoding='utf-8'
                )
                before = self.snapshot(repository)
                with self.assertRaises(self.sync.SyncError) as ctx:
                    self.sync.render_all(repository)
                self.assertIn('frontend.md', str(ctx.exception))
                for arguments in ((), ('--check',)):
                    result = self.run_sync(repository, *arguments)
                    self.assertEqual(
                        result.returncode, 2, result.stdout + result.stderr
                    )
                    self.assertEqual(result.stdout, '')
                    payload = json.loads(result.stderr)
                    self.assertEqual(set(payload), {'error'})
                    self.assertIn('frontend.md', payload['error'])
                self.assertEqual(self.snapshot(repository), before)

    def test_unclosed_marker_in_a_pure_copy_source_fails_loudly(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            source = repository / self.sync.CANONICAL_STANDARDS / 'code-style.md'
            source.write_text(
                '<!-- flow:header -->\n' + source.read_text(encoding='utf-8'),
                encoding='utf-8',
            )
            before = self.snapshot(repository)
            result = self.run_sync(repository)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('not closed', json.loads(result.stderr)['error'])
            self.assertEqual(self.snapshot(repository), before)

    def test_missing_canon_directory_fails_loudly(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(self.sync.SyncError):
                self.sync.render_all(Path(directory))

    def test_unmapped_canonical_standard_fails_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            (repository / self.sync.CANONICAL_STANDARDS / 'extra.md').write_text(
                '# Extra\n', encoding='utf-8'
            )
            before = self.snapshot(repository)
            with self.assertRaises(self.sync.SyncError) as ctx:
                self.sync.render_all(repository)
            self.assertIn('extra.md', str(ctx.exception))
            for arguments in ((), ('--check',)):
                result = self.run_sync(repository, *arguments)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                payload = json.loads(result.stderr)
                self.assertEqual(set(payload), {'error'})
                self.assertIn('extra.md', payload['error'])
            self.assertEqual(self.snapshot(repository), before)

    def test_unknown_generator_arguments_preserve_every_copy(self):
        cases = (
            ('--chek',),
            ('--check', '--unknown'),
            ('unexpected',),
            ('--check=true',),
            ('--source', 'x'),
        )
        for arguments in cases:
            with (
                self.subTest(arguments=arguments),
                tempfile.TemporaryDirectory() as directory,
            ):
                repository = self.copy_repository(directory)
                before = self.snapshot(repository)
                result = self.run_sync(repository, *arguments)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('usage:', result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(self.snapshot(repository), before)

    def test_source_edit_reaches_both_generated_copies_on_the_next_sync(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            source = repository / self.sync.CANONICAL_STANDARDS / 'golang.md'
            source.write_text(
                source.read_text(encoding='utf-8') + '\nAppended rule.\n',
                encoding='utf-8',
            )
            check = self.run_sync(repository, '--check')
            self.assertEqual(check.returncode, 1)
            self.assertIn(f'{FLOW}/golang.md', check.stderr)
            self.assertIn(f'{REVIEWER_REFERENCES}/golang.md', check.stderr)
            self.assertNotIn('symfony.md', check.stderr)
            self.assertEqual(self.run_sync(repository).returncode, 0)
            for relative in (f'{FLOW}/golang.md', f'{REVIEWER_REFERENCES}/golang.md'):
                self.assertTrue(
                    (repository / relative)
                    .read_text(encoding='utf-8')
                    .endswith('\nAppended rule.\n')
                )

    def test_step_offset_applies_to_the_workflow_copy_only(self):
        self.assertEqual(
            self.sync.offset_steps(
                '**Step 1 — A**\n**Step 12 — B**\n`**Step 3 — C**`\n', 1
            ),
            '**Step 2 — A**\n**Step 13 — B**\n`**Step 3 — C**`\n',
        )
        flow, quality = self.targets['symfony.md']
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            (repository / self.sync.CANONICAL_STANDARDS / 'symfony.md').write_text(
                canon(
                    '<!-- flow:header -->\n',
                    '# Synthetic review\n',
                    '<!-- /flow:header -->\n',
                    '<!-- flow-alt:header -->\n',
                    '<!-- /flow-alt:header -->\n',
                    '<!-- flow:scope -->\n',
                    'Standalone scope.\n',
                    '<!-- /flow:scope -->\n',
                    '**Step 1 — First**\n',
                    '**Step 2 — Second**\n',
                ),
                encoding='utf-8',
            )
            pair = self.sync.render(
                'symfony.md', self.sync.SPECS['symfony.md'], repository
            )

            def steps(text):
                return [
                    line.split(' —')[0]
                    for line in text.splitlines()
                    if line.startswith('**Step ')
                ]

            self.assertEqual(steps(pair[flow]), ['**Step 1', '**Step 2', '**Step 3'])
            self.assertEqual(steps(pair[quality]), ['**Step 1', '**Step 2'])
            self.assertTrue(pair[flow].startswith(self.sync.FLOW_HEADER))
            self.assertIn(self.sync.SCOPE_STEP, pair[flow])
            self.assertTrue(pair[quality].startswith('# Synthetic review\n'))

    def test_the_skill_file_carries_portable_frontmatter_only_in_the_standalone_copy(
        self,
    ):
        flow, skill = self.targets['code-reviewer.md']
        with tempfile.TemporaryDirectory() as directory:
            repository = self.copy_repository(directory)
            (
                repository / self.sync.CANONICAL_STANDARDS / 'code-reviewer.md'
            ).write_text(
                canon(
                    '<!-- flow:frontmatter -->\n',
                    '---\nname: code-reviewer\ndescription: Demo\nargument-hint: "[branch]"\n---\n\n# Reviewer\n',
                    '<!-- /flow:frontmatter -->\n',
                    '<!-- flow-alt:frontmatter -->\n',
                    '<!-- /flow-alt:frontmatter -->\n',
                    '<!-- flow:scope -->\n',
                    'Standalone scope.\n',
                    '<!-- /flow:scope -->\n',
                    '**Step 1 — First**\n',
                ),
                encoding='utf-8',
            )
            pair = self.sync.render(
                'code-reviewer.md', self.sync.SPECS['code-reviewer.md'], repository
            )
            self.assertTrue(pair[skill].startswith('---\nname: code-reviewer\n'))
            self.assertFalse(pair[flow].startswith('---\n'))
            self.assertTrue(pair[flow].startswith(self.sync.FLOW_HEADER))
            self.assertIn('**Step 2 — First**', pair[flow])
            self.assertIn('**Step 1 — First**', pair[skill])
            self.assertNotIn('**Step 2 — First**', pair[skill])
        real_pair = self.sync.render(
            'code-reviewer.md', self.sync.SPECS['code-reviewer.md'], REPOSITORY
        )
        self.assertTrue(real_pair[skill].startswith('---\n'))
        self.assertFalse(real_pair[flow].startswith('---\n'))

    def test_rules_index_covers_all_rule_families_and_renders_per_target(self):
        flow_index = json.loads(
            (REPOSITORY / FLOW / 'rules-index.json').read_text(encoding='utf-8')
        )
        quality_index = json.loads(
            (REPOSITORY / REVIEWER_REFERENCES / 'rules-index.json').read_text(
                encoding='utf-8'
            )
        )
        self.assertIn('code-reviewer.md', flow_index)
        self.assertNotIn('code-reviewer.md', quality_index)

        flow_ids = {
            rid
            for sections in flow_index.values()
            for section in sections
            for rid in section['rule_ids']
        }
        quality_ids = {
            rid
            for sections in quality_index.values()
            for section in sections
            for rid in section['rule_ids']
        }
        for prefix in (
            'DESIGN-CODE-DESIGN-',
            'STYLE-CODE-STYLE-',
            'TEST-BUG-FIXES-',
            'PY-TYPES-',
            'GO-CONCURRENCY-',
            'JVM-JAVA-',
            'JVM-KT-',
            'JVM-SPRING-',
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(any(rid.startswith(prefix) for rid in flow_ids))
                self.assertTrue(any(rid.startswith(prefix) for rid in quality_ids))

        flow_fe = {item['heading']: item['bytes'] for item in flow_index['frontend.md']}
        quality_fe = {
            item['heading']: item['bytes'] for item in quality_index['frontend.md']
        }
        self.assertNotEqual(flow_fe, quality_fe)


if __name__ == '__main__':
    unittest.main()
