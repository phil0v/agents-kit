import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import FLOW_PACKAGE, PLUGINS, load_script_module


REVIEW_MANIFEST = load_script_module(
    FLOW_PACKAGE / 'scripts/review-manifest.py',
    'parity_review_manifest',
)
REVIEW_SCOPE = load_script_module(
    PLUGINS / 'code-quality/skills/code-reviewer/scripts/review-scope.py',
    'parity_review_scope',
)


class ScopeBudgetParityTest(unittest.TestCase):
    def test_default_group_caps_match_review_manifest(self):
        self.assertEqual(REVIEW_SCOPE.MAX_GROUP_FILES, REVIEW_MANIFEST.MAX_GROUP_FILES)
        self.assertEqual(REVIEW_SCOPE.MAX_GROUP_LINES, REVIEW_MANIFEST.MAX_GROUP_LINES)
        parser = REVIEW_SCOPE.build_parser()
        self.assertEqual(
            parser.get_default('max_files'), REVIEW_MANIFEST.MAX_GROUP_FILES
        )
        self.assertEqual(
            parser.get_default('max_lines'), REVIEW_MANIFEST.MAX_GROUP_LINES
        )


if __name__ == '__main__':
    unittest.main()
