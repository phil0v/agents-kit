import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import (
    REPOSITORY,
    URI_SCHEME,
    markdown_anchors,
    slug_heading,
    strip_inline_code,
    unfenced_lines as raw_unfenced_lines,
)


VERBATIM_QUOTE_DIRECTORIES = ('plans',)
LINK = re.compile(r'\[[^\]]*\]\(([^\s)]+)\)')
CANON_STANDARD_LINK = re.compile(r'^<package>/standards/([a-z-]+\.md)>$')
SKILL_TABLE_ROW = re.compile(r'^\|\s*\[[^\]]+\]\(([^\s)]+)\)\s*\|')


def is_checked_markdown(relative):
    return bool(relative) and not relative.startswith(VERBATIM_QUOTE_DIRECTORIES)


def tracked_markdown():
    result = subprocess.run(
        ['git', 'ls-files', '-z', '*.md'],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted(
        REPOSITORY / path
        for path in result.stdout.split('\0')
        if is_checked_markdown(path) and (REPOSITORY / path).is_file()
    )


def unfenced_lines(text):
    for number, line in raw_unfenced_lines(text):
        yield number, strip_inline_code(line)


def resolve_target(document, target):
    path, _, fragment = target.partition('#')
    if path.startswith('<package>/standards/'):
        match = CANON_STANDARD_LINK.match(path)
        if match is None:
            raise AssertionError(
                f'malformed canon link (expected <package>/standards/<name>.md>): {target}'
            )
        if document.parent != REPOSITORY / 'standards':
            raise AssertionError(f'canon link outside standards/: {target}')
        return document.parent / match.group(1), fragment
    destination = (document.parent / path).resolve() if path else document
    return destination, fragment


def disk_skill_paths():
    paths = (
        *(REPOSITORY / 'skills').glob('*/SKILL.md'),
        *(REPOSITORY / 'plugins').glob('*/skills/*/SKILL.md'),
    )
    return {path.relative_to(REPOSITORY).as_posix() for path in paths if path.is_file()}


def readme_skill_table_targets():
    readme = REPOSITORY / 'README.md'
    in_skills = False
    targets = set()
    for _, line in raw_unfenced_lines(readme.read_text(encoding='utf-8')):
        stripped = line.strip()
        if stripped == '## Skills':
            in_skills = True
            continue
        if not in_skills:
            continue
        if stripped.startswith('## '):
            break
        match = SKILL_TABLE_ROW.match(stripped)
        if match is not None:
            targets.add(match.group(1))
    if not in_skills:
        raise AssertionError('missing ## Skills section in README.md')
    return targets


class DocumentationLinksTest(unittest.TestCase):
    def test_every_tracked_markdown_file_is_checked(self):
        documents = [str(path.relative_to(REPOSITORY)) for path in tracked_markdown()]
        for expected in (
            'README.md',
            'docs/install.md',
            'standards/review-protocol.md',
            'plugins/code-quality/skills/code-reviewer/SKILL.md',
        ):
            self.assertIn(expected, documents)
        self.assertFalse(any(path.startswith('plans/') for path in documents))

    def test_relative_links_and_anchors_resolve(self):
        checked = 0
        for document in tracked_markdown():
            lines = list(unfenced_lines(document.read_text(encoding='utf-8')))
            for number, line in lines:
                for target in LINK.findall(line):
                    if URI_SCHEME.match(target):
                        continue
                    checked += 1
                    with self.subTest(
                        document=str(document.relative_to(REPOSITORY)),
                        line=number,
                        target=target,
                    ):
                        destination, fragment = resolve_target(document, target)
                        self.assertTrue(destination.exists(), target)
                        if (
                            fragment
                            and destination.is_file()
                            and destination.suffix == '.md'
                        ):
                            self.assertIn(
                                fragment, markdown_anchors(destination), target
                            )
        self.assertGreater(checked, 100)

    def test_canon_links_require_closing_angle_bracket(self):
        standard = REPOSITORY / 'standards/code-style.md'
        destination, fragment = resolve_target(
            standard, '<package>/standards/code-design.md>#errors'
        )
        self.assertEqual(destination, REPOSITORY / 'standards/code-design.md')
        self.assertEqual(fragment, 'errors')
        with self.assertRaises(AssertionError):
            resolve_target(standard, '<package>/standards/code-design.md')

    def test_fenced_code_inline_code_and_plans_are_skipped(self):
        text = (
            '[real](../README.md)\n'
            '````markdown\n'
            '```\n'
            '[fake](missing.md)\n'
            '```\n'
            '[still-fenced](missing.md)\n'
            '````\n'
            '~~~bash\n'
            '[tilde-fenced](missing.md)\n'
            '~~~\n'
            '[after](../README.md#nothing)\n'
        )
        self.assertEqual([number for number, _ in unfenced_lines(text)], [1, 11])
        self.assertEqual(
            [
                line
                for _, line in unfenced_lines(
                    '[a](x.md) `[b](y.md)` ``[c](`z.md`)`` [d](w.md)'
                )
            ],
            ['[a](x.md)   [d](w.md)'],
        )
        self.assertEqual(slug_heading('Scope and comparison'), 'scope-and-comparison')
        self.assertFalse(is_checked_markdown('plans/example.md'))
        self.assertTrue(is_checked_markdown('docs/install.md'))
        plan_files = list((REPOSITORY / 'plans').rglob('*.md'))
        self.assertTrue(plan_files)
        checked_docs = set(tracked_markdown())
        for plan_file in plan_files:
            self.assertNotIn(plan_file, checked_docs)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'doc.md'
            target.write_text(
                '```bash\n# inside-fence\n```\n# Real Heading\n', encoding='utf-8'
            )
            self.assertEqual(markdown_anchors(target), {'real-heading'})

    def test_readme_skill_table_lists_every_skill(self):
        self.assertEqual(readme_skill_table_targets(), disk_skill_paths())


if __name__ == '__main__':
    unittest.main()
