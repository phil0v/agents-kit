import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, load_script_module


DESIGN_SCRIPT = ROOT / "skills" / "design-new" / "scripts" / "design.py"
design = load_script_module(DESIGN_SCRIPT, "design_script")


VALID_DESIGN = """# Greeting flag

## Problem

Callers cannot toggle greeting output without editing source code.

## Solution

Expose a flag switch through the existing command-line entrypoint.

## User stories

1. As a user, I want to pass a greeting flag, so that output changes cleanly.
2. As an administrator, I want a stable exit status, so that scripts remain safe.

## Decisions

Keep the default greeting unchanged when the flag is omitted.

## Testing

Verify through the CLI entrypoint and check stdout plus exit status.

```markdown
## Problem

1. Fake story inside fence

`src/app.py` and `src/app.py:1` "def greet():"
```

## Out of scope

Configuration file persistence.

## Open questions

None.
"""


class DesignTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "my repo"
        (self.repo / "designs").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def write_design(self, text=VALID_DESIGN, name="greeting.md"):
        path = self.repo / "designs" / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(DESIGN_SCRIPT), *args],
            cwd=cwd or self.repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )


class DesignValidationTests(DesignTestBase):
    def validate(self, text=VALID_DESIGN):
        path = self.write_design(text)
        parsed = design.parse_design(str(path))
        return parsed, design.validate_design(parsed)

    def codes(self, diagnostics):
        return [d["code"] for d in diagnostics]

    def test_valid_design_has_no_diagnostics_and_parses_stories(self):
        parsed, diagnostics = self.validate()
        self.assertEqual(diagnostics, [])
        self.assertEqual(parsed["stories"], [1, 2])
        self.assertEqual(parsed["title"], "Greeting flag")

    def test_absent_open_questions_produces_no_diagnostics(self):
        text = VALID_DESIGN.replace("\n## Open questions\n\nNone.\n", "\n")
        _, diagnostics = self.validate(text)
        self.assertEqual(diagnostics, [])

    def test_missing_required_section_reports_missing_section(self):
        text = VALID_DESIGN.replace(
            "## Testing\n\nVerify through the CLI entrypoint and check stdout plus exit status.\n\n",
            "",
        )
        _, diagnostics = self.validate(text)
        self.assertIn("missing_section", self.codes(diagnostics))

    def test_duplicate_section_reports_duplicate_section(self):
        text = VALID_DESIGN.replace(
            "## Out of scope\n\nConfiguration file persistence.\n",
            "## Out of scope\n\nConfiguration file persistence.\n\n## Out of scope\n\nRemote sync.\n",
        )
        _, diagnostics = self.validate(text)
        self.assertIn("duplicate_section", self.codes(diagnostics))

    def test_out_of_order_sections_report_section_order(self):
        decisions = "## Decisions\n\nKeep the default greeting unchanged when the flag is omitted.\n\n"
        testing = (
            "## Testing\n\nVerify through the CLI entrypoint and check stdout plus exit status.\n\n"
            "```markdown\n## Problem\n\n1. Fake story inside fence\n\n`src/app.py` and `src/app.py:1` \"def greet():\"\n```\n\n"
        )
        text = VALID_DESIGN.replace(decisions + testing, testing + decisions)
        _, diagnostics = self.validate(text)
        self.assertIn("section_order", self.codes(diagnostics))

    def test_story_format_rejects_malformed_unnumbered_and_zero_id(self):
        bad_grammar = VALID_DESIGN.replace(
            "2. As an administrator, I want a stable exit status, so that scripts remain safe.",
            "2. As an administrator, I want a stable exit status.",
        )
        _, diagnostics = self.validate(bad_grammar)
        self.assertIn("story_format", self.codes(diagnostics))

        unnumbered = VALID_DESIGN.replace(
            "2. As an administrator, I want a stable exit status, so that scripts remain safe.",
            "- As an administrator, I want a stable exit status, so that scripts remain safe.",
        )
        _, diagnostics = self.validate(unnumbered)
        self.assertIn("story_format", self.codes(diagnostics))

        zero_id = VALID_DESIGN.replace(
            "1. As a user, I want to pass a greeting flag, so that output changes cleanly.",
            "0. As a user, I want to pass a greeting flag, so that output changes cleanly.",
        )
        _, diagnostics = self.validate(zero_id)
        self.assertIn("story_format", self.codes(diagnostics))

    def test_duplicate_and_missing_story_ids(self):
        duplicate = VALID_DESIGN.replace(
            "2. As an administrator", "1. As an administrator"
        )
        _, diagnostics = self.validate(duplicate)
        self.assertIn("duplicate_story_id", self.codes(diagnostics))

        gap = VALID_DESIGN.replace("2. As an administrator", "3. As an administrator")
        _, diagnostics = self.validate(gap)
        self.assertIn("missing_story_id", self.codes(diagnostics))

        starts_at_two = VALID_DESIGN.replace(
            "1. As a user, I want to pass a greeting flag, so that output changes cleanly.\n",
            "",
        )
        _, diagnostics = self.validate(starts_at_two)
        self.assertIn("missing_story_id", self.codes(diagnostics))

        empty_stories = VALID_DESIGN.replace(
            "1. As a user, I want to pass a greeting flag, so that output changes cleanly.\n"
            "2. As an administrator, I want a stable exit status, so that scripts remain safe.\n",
            "",
        )
        _, diagnostics = self.validate(empty_stories)
        self.assertIn("missing_story_id", self.codes(diagnostics))

    def test_path_in_design_flags_unfenced_path_and_allows_non_paths_and_fences(self):
        with_path = VALID_DESIGN.replace(
            "Keep the default greeting unchanged when the flag is omitted.",
            "Keep `src/app.py` unchanged when the flag is omitted.",
        )
        _, diagnostics = self.validate(with_path)
        self.assertEqual(self.codes(diagnostics), ["path_in_design"])

        with_non_paths = VALID_DESIGN.replace(
            "Keep the default greeting unchanged when the flag is omitted.",
            "Support `validate / digest` and `design.py` without path spans.",
        )
        _, diagnostics = self.validate(with_non_paths)
        self.assertEqual(diagnostics, [])

    def test_anchor_in_design_flags_plan_form_anchors(self):
        slash_anchor = VALID_DESIGN.replace(
            "Keep the default greeting unchanged when the flag is omitted.",
            'Rests on `src/app.py:1` "def greet():".',
        )
        _, diagnostics = self.validate(slash_anchor)
        self.assertEqual(self.codes(diagnostics), ["anchor_in_design"])

        single_quoted = VALID_DESIGN.replace(
            "Keep the default greeting unchanged when the flag is omitted.",
            "Rests on `Makefile:1` 'all:'.",
        )
        _, diagnostics = self.validate(single_quoted)
        self.assertEqual(self.codes(diagnostics), ["anchor_in_design"])


class DesignCliTests(DesignTestBase):
    def test_validate_exits_zero_for_valid_design(self):
        path = self.write_design()
        result = self.run_cli("validate", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["design"], str(path))
        self.assertEqual(payload["diagnostics"], [])
        self.assertEqual(
            payload["sha256"], hashlib.sha256(path.read_bytes()).hexdigest()
        )

    def test_validate_exits_one_for_invalid_design(self):
        path = self.write_design(
            VALID_DESIGN.replace(
                "Configuration file persistence.", "See `src/config.py`."
            )
        )
        result = self.run_cli("validate", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [d["code"] for d in payload["diagnostics"]], ["path_in_design"]
        )

    def test_digest_matches_hashlib_and_design_sha256(self):
        path = self.write_design()
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(design.design_sha256(str(path)), expected)

        result = self.run_cli("digest", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload, {"design": str(path), "sha256": expected})

    def test_openspec_repo_refused_for_validate_and_digest(self):
        (self.repo / "openspec").mkdir()
        path = self.write_design()
        expected_openspec = str((self.repo / "openspec").resolve())
        for subcommand in ("validate", "digest"):
            result = self.run_cli(subcommand, str(path))
            self.assertEqual(result.returncode, 1, subcommand)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["design"], str(path))
            codes = [d["code"] for d in payload["diagnostics"]]
            self.assertEqual(codes, ["openspec_project"], subcommand)
            diagnostic = payload["diagnostics"][0]
            self.assertEqual(diagnostic["path"], expected_openspec)
            self.assertIn(
                str(ROOT / "skills" / "spec-flow" / "SKILL.md"), diagnostic["message"]
            )

    def test_missing_file_and_usage_errors_exit_two(self):
        missing = self.repo / "designs" / "absent.md"
        for subcommand in ("validate", "digest"):
            result = self.run_cli(subcommand, str(missing))
            self.assertEqual(result.returncode, 2, subcommand)
            self.assertEqual(json.loads(result.stderr)["error"]["code"], "io_error")

        for args in ((), ("unknown", str(missing)), ("digest",)):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(json.loads(result.stderr)["error"]["code"], "usage")


if __name__ == "__main__":
    unittest.main()
