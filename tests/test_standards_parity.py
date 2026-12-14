import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import (
    CANONICAL_STANDARDS,
    REPOSITORY,
    SYNC_STANDARDS,
    load_script_module,
    unfenced_lines,
)


SYNC_MODULE = load_script_module(SYNC_STANDARDS, 'standards_parity_sync')
STANDARD_PAIRS = tuple(
    (Path(name).stem, flow, quality)
    for name, (flow, quality) in sorted(SYNC_MODULE.HOMES.items())
)
SKIPPED_SECTIONS = frozenset({'## Routing'})
LINK_DESTINATION = re.compile(r'\[([^\]]+)\]\([^)]+\)')


def extract_section_items(text):
    sections = {}
    current = ''
    for _, line in unfenced_lines(text):
        if line.startswith('## '):
            current = line.strip()
            if current not in SKIPPED_SECTIONS:
                sections.setdefault(current, [])
            continue
        if current in SKIPPED_SECTIONS:
            continue
        stripped = line.strip()
        if stripped.startswith(('- ', '* ', '|')):
            normalized = LINK_DESTINATION.sub(r'[\1]', stripped)
            sections.setdefault(current, []).append(normalized)
    return sections


def _shared_skeleton(canon_text, name):
    tree = SYNC_MODULE.parse(canon_text, name)
    parts = []
    pos = 0
    for child in tree.children:
        parts.append(canon_text[pos : child.start])
        pos = child.end
    parts.append(canon_text[pos:])
    return ''.join(parts)


def swapped_items_for_canon(canon_text, name, spec=None):
    spec = {} if spec is None else spec
    tree = SYNC_MODULE.parse(canon_text, name)
    shared = extract_section_items(_shared_skeleton(canon_text, name))
    flow_canon = extract_section_items(
        SYNC_MODULE.emit(tree, canon_text, SYNC_MODULE.FLOW, spec.get('alt', {}), name)
    )
    quality_canon = extract_section_items(
        SYNC_MODULE.emit(tree, canon_text, SYNC_MODULE.STANDALONE, {}, name)
    )
    flow_only = {
        section: set(items) - set(shared.get(section, ()))
        for section, items in flow_canon.items()
    }
    quality_only = {
        section: set(items) - set(shared.get(section, ()))
        for section, items in quality_canon.items()
    }
    return flow_only, quality_only


def _missing_items(
    source_sections, target_sections, source_path, target_path, ignored=None
):
    ignored = {} if ignored is None else ignored
    for section, items in source_sections.items():
        target_items = set(target_sections.get(section, ()))
        skip = ignored.get(section, ())
        for item in items:
            if item in skip:
                continue
            if item not in target_items:
                label = section or '(top)'
                return (
                    f'Missing line in {target_path} (present in {source_path}) '
                    f'under {label}: {item}'
                )
    return None


def assert_pair_parity(left_path, right_path, *, left_ignored=None, right_ignored=None):
    left_sections = extract_section_items(left_path.read_text(encoding='utf-8'))
    right_sections = extract_section_items(right_path.read_text(encoding='utf-8'))
    failure = _missing_items(
        left_sections, right_sections, left_path, right_path, left_ignored
    )
    if failure is None:
        failure = _missing_items(
            right_sections, left_sections, right_path, left_path, right_ignored
        )
    if failure is not None:
        raise AssertionError(failure)


class StandardsParityTest(unittest.TestCase):
    def test_paired_standards_match(self):
        self.assertEqual(len(STANDARD_PAIRS), 10)
        for name, flow_rel, quality_rel in STANDARD_PAIRS:
            filename = f'{name}.md'
            canon_text = (CANONICAL_STANDARDS / filename).read_text(encoding='utf-8')
            flow_only, quality_only = swapped_items_for_canon(
                canon_text, filename, SYNC_MODULE.SPECS[filename]
            )
            with self.subTest(standard=name):
                assert_pair_parity(
                    REPOSITORY / flow_rel,
                    REPOSITORY / quality_rel,
                    left_ignored=flow_only,
                    right_ignored=quality_only,
                )

    def test_parity_check_fails_when_bullet_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            left = root / 'flow.md'
            right = root / 'quality.md'
            for section in ('## Rules', '## Conventions'):
                removed = '- Second rule'
                full_text = f'# Standard\n\n{section}\n- First rule\n- Second rule\n'
                short_text = f'# Standard\n\n{section}\n- First rule\n'
                for missing_side in ('left', 'right'):
                    with self.subTest(section=section, missing_side=missing_side):
                        left.write_text(
                            short_text if missing_side == 'left' else full_text,
                            encoding='utf-8',
                        )
                        right.write_text(
                            short_text if missing_side == 'right' else full_text,
                            encoding='utf-8',
                        )
                        with self.assertRaises(AssertionError) as ctx:
                            assert_pair_parity(left, right)
                        message = str(ctx.exception)
                        self.assertIn(removed, message)
                        self.assertIn(str(left), message)
                        self.assertIn(str(right), message)

    def test_swapped_flow_regions_are_permitted_while_shared_drift_still_fails(self):
        canon_text = (
            '# Standard\n\n'
            '## Rules\n'
            '- Shared rule\n'
            '<!-- flow:variant -->\n'
            '- Standalone rule\n'
            '<!-- /flow:variant -->\n'
            '<!-- flow-alt:variant -->\n'
            '- Workflow rule\n'
            '<!-- /flow-alt:variant -->\n'
        )
        flow_only, quality_only = swapped_items_for_canon(canon_text, 'canon.md')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flow = root / 'flow.md'
            quality = root / 'quality.md'
            flow.write_text(
                '# Standard\n\n## Rules\n- Shared rule\n- Workflow rule\n',
                encoding='utf-8',
            )
            quality.write_text(
                '# Standard\n\n## Rules\n- Shared rule\n- Standalone rule\n',
                encoding='utf-8',
            )
            assert_pair_parity(
                flow, quality, left_ignored=flow_only, right_ignored=quality_only
            )
            quality.write_text(
                '# Standard\n\n## Rules\n- Standalone rule\n', encoding='utf-8'
            )
            with self.assertRaises(AssertionError) as ctx:
                assert_pair_parity(
                    flow, quality, left_ignored=flow_only, right_ignored=quality_only
                )
            self.assertIn('- Shared rule', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
