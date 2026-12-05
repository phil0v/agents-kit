import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import (
    REPOSITORY,
    URI_SCHEME,
    inline_code_spans,
    strip_inline_code,
    unfenced_lines,
)


SKILL_ROOTS = (REPOSITORY / 'skills',) + tuple(
    sorted(path for path in (REPOSITORY / 'plugins').glob('*/skills') if path.is_dir())
)
LINK = re.compile(r'\[[^\]]*\]\(([^)\s]+)\)')
PACKAGE_SECTION = re.compile(r'^## Package resources$', re.MULTILINE)


def skill_directories():
    for root in SKILL_ROOTS:
        for skill in sorted(root.glob('*/')):
            if (skill / 'SKILL.md').is_file():
                yield skill


def boundary(skill):
    skill_text = (skill / 'SKILL.md').read_text(encoding='utf-8')
    if PACKAGE_SECTION.search(skill_text) and skill.parents[2].name == 'plugins':
        return skill.resolve().parents[1]
    return skill.resolve()


def references(skill):
    allows_package_resources = boundary(skill) != skill.resolve()
    for document in sorted(skill.rglob('*.md')):
        for _, line in unfenced_lines(document.read_text(encoding='utf-8')):
            for target in LINK.findall(strip_inline_code(line)):
                if URI_SCHEME.match(target) or target.startswith('#'):
                    continue
                if target.startswith('<package>'):
                    if not allows_package_resources:
                        yield document, target
                    continue
                yield document, target.partition('#')[0]
            for code in inline_code_spans(line):
                for raw in code.split():
                    token = raw.strip('"\',;()')
                    if token.startswith('<package>/') and not allows_package_resources:
                        yield document, token
                    elif '../' in token and '…' not in token and '<' not in token:
                        path = (
                            token.split('=', 1)[-1]
                            if '=' in token and '../' in token.split('=', 1)[-1]
                            else token
                        )
                        yield document, path.rstrip('/')


def reference_errors(skill):
    inside = boundary(skill)
    allows_package_resources = inside != skill.resolve()
    checked = 0
    errors = []
    for document, target in references(skill):
        checked += 1
        if target.startswith('<package>') and not allows_package_resources:
            errors.append(
                (
                    document,
                    target,
                    f'{target} uses <package> without ## Package resources',
                )
            )
            continue
        resolved = (document.parent / target).resolve()
        if not resolved.exists():
            errors.append((document, target, f'{target} does not exist'))
        elif not resolved.is_relative_to(inside):
            errors.append((document, target, f'{target} leaves {inside}'))
    return checked, errors


class SkillClosureTest(unittest.TestCase):
    def test_every_reference_stays_inside_the_skill_directory_unless_the_skill_declares_package_resources(
        self,
    ):
        checked = 0
        for skill in skill_directories():
            skill_checked, errors = reference_errors(skill)
            checked += skill_checked
            for document, target, message in errors:
                with self.subTest(
                    skill=str(skill.relative_to(REPOSITORY)),
                    document=str(document.relative_to(REPOSITORY)),
                    target=target,
                ):
                    self.fail(message)
        self.assertGreater(checked, 20)

    def test_a_skill_without_package_resources_cannot_reach_a_sibling(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / 'plugins' / 'sample' / 'skills' / 'linked'
            (package / 'references').mkdir(parents=True)
            (Path(directory) / 'plugins' / 'sample' / 'scripts').mkdir(parents=True)
            (Path(directory) / 'plugins' / 'sample' / 'scripts' / 'run.py').write_text(
                '', encoding='utf-8'
            )

            (package / 'SKILL.md').write_text(
                '# Linked\n\nRead [run](../../scripts/run.py).\n', encoding='utf-8'
            )
            self.assertEqual(boundary(package), package.resolve())
            _, errors = reference_errors(package)
            self.assertEqual(
                [target for _, target, _ in errors], ['../../scripts/run.py']
            )

            for snippet in (
                'Run `python3 ../../scripts/run.py`.\n',
                'Run ``python3 ../../scripts/run.py``.\n',
                'Read [run](<package>/scripts/run.py).\n',
                'Run `python3 <package>/scripts/run.py`.\n',
            ):
                with self.subTest(snippet=snippet):
                    (package / 'SKILL.md').write_text(
                        f'# Linked\n\n{snippet}', encoding='utf-8'
                    )
                    _, errors = reference_errors(package)
                    self.assertEqual(len(errors), 1, errors)

            (package / 'SKILL.md').write_text(
                '# Linked\n\n## Package resources\n\nRead [run](../../scripts/run.py) and `python3 ../../scripts/run.py`.\n',
                encoding='utf-8',
            )
            self.assertEqual(boundary(package), package.resolve().parents[1])
            checked, errors = reference_errors(package)
            self.assertEqual(checked, 2)
            self.assertEqual(errors, [])

    def test_root_and_package_skills_without_package_resources_are_covered(self):
        names = {str(skill.relative_to(REPOSITORY)) for skill in skill_directories()}
        for expected in (
            'skills/retro',
            'skills/review-fix',
            'plugins/code-quality/skills/code-reviewer',
        ):
            self.assertIn(expected, names)
            self.assertEqual(
                boundary(REPOSITORY / expected), (REPOSITORY / expected).resolve()
            )
        metrics_report = 'plugins/usage-metrics/skills/metrics-report'
        self.assertIn(metrics_report, names)
        self.assertEqual(
            boundary(REPOSITORY / metrics_report),
            (REPOSITORY / 'plugins/usage-metrics').resolve(),
        )


if __name__ == '__main__':
    unittest.main()
