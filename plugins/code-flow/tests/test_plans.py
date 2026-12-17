import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, RUN_STATE_SCRIPT, SCRIPT, load_plan_module


plan = load_plan_module()

APP_PY = 'def greet():\n    return "hello"\n\n\ndef flag():\n    return True\n'

VALID_PLAN = """# Greeting

## Context

Behavior lives in `src/app.py`.

## Summary

| File | Change |
|------|--------|
| `src/app.py` | Add a flag call. |

## Steps

1. [ ] Add flag call — wire flag into greet.
   depends on: none
   acceptance: A1
   - Call flag from greet, rests on `src/app.py:1` "def greet():".
   done when: greet calls flag
   test: python3 -m unittest tests.test_app -v
2. [ ] Polish docstring — tidy the module docstring.
   depends on: 1
   acceptance: A2
   creates: src/extra.py
   - Tidy prose.
   done when: docstring reads clean
   test: none — manual review

## Acceptance

- A1. greet calls flag
- A2. docstring is tidy

## Decisions

Sequential execution only.

## Out of scope

Packaging.

## Open questions

None.

## Verification

- python3 -m unittest discover -s tests -v
"""


class PlanTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "my repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "app.py").write_text(APP_PY, encoding="utf-8")
        (self.repo / "plans").mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def write_plan(self, text=VALID_PLAN, name="my plan.md"):
        path = self.repo / "plans" / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd or self.repo,
            capture_output=True,
            text=True,
        )

    def codes(self, diagnostics):
        return [d["code"] for d in diagnostics]


class PlanTests(PlanTestBase):
    def parse(self, path=None, text=VALID_PLAN):
        path = path or self.write_plan(text)
        return plan.parse_plan(str(path))

    def code_set(self, diagnostics):
        return {d["code"] for d in diagnostics}

    def validate(self, text=VALID_PLAN):
        parsed = self.parse(text=text)
        return plan.validate_plan(parsed, str(self.repo))

    def test_valid_plan_has_no_diagnostics(self):
        self.assertEqual(self.validate(), [])

    def test_parse_returns_sections_steps_and_contracts(self):
        parsed = self.parse()
        self.assertEqual(
            list(parsed["sections"].keys())[:3], ["Context", "Summary", "Steps"]
        )
        self.assertEqual([s["id"] for s in parsed["steps"]], [1, 2])
        step1, step2 = parsed["steps"]
        self.assertTrue(step1["checkbox"])
        self.assertFalse(step1["done"])
        self.assertEqual(step1["depends_on"], [])
        self.assertEqual(step1["acceptance"], ["A1"])
        self.assertEqual(step1["done_when"], "greet calls flag")
        self.assertEqual(step2["depends_on"], [1])
        self.assertEqual(step2["creates"], ["src/extra.py"])
        self.assertEqual(step2["test"], "none — manual review")
        self.assertNotIn("checklist", parsed)
        self.assertEqual(parsed["acceptance"], ["A1", "A2"])

    def test_bare_heading_fails_missing_step_checkbox(self):
        text = VALID_PLAN.replace("1. [ ] Add flag call", "1. Add flag call")
        diagnostics = self.validate(text)
        self.assertIn("missing_step_checkbox", self.codes(diagnostics))
        self.assertEqual(
            [d["step"] for d in diagnostics if d["code"] == "missing_step_checkbox"],
            [1],
        )

    def test_ticked_heading_reports_done(self):
        text = VALID_PLAN.replace("1. [ ] Add flag call", "1. [x] Add flag call")
        parsed = self.parse(text=text)
        self.assertTrue(parsed["steps"][0]["done"])
        self.assertFalse(parsed["steps"][1]["done"])

    def test_checklist_section_fails_obsolete_section(self):
        text = VALID_PLAN.replace(
            "## Steps",
            "## Checklist\n\n- [ ] 1. Add flag call\n- [ ] 2. Polish docstring\n\n## Steps",
        )
        diagnostics = self.validate(text)
        self.assertIn("obsolete_section", self.codes(diagnostics))
        self.assertTrue(
            any(
                "tick step headings" in d["message"]
                for d in diagnostics
                if d["code"] == "obsolete_section"
            )
        )

    def test_out_of_order_sections_fail_section_order(self):
        decisions = "## Decisions\n\nSequential execution only.\n\n"
        out_of_scope = "## Out of scope\n\nPackaging.\n\n"
        text = VALID_PLAN.replace(decisions + out_of_scope, out_of_scope + decisions)
        self.assertIn("section_order", self.codes(self.validate(text)))

    def test_absent_optional_sections_produce_no_diagnostics(self):
        text = VALID_PLAN.replace("## Decisions\n\nSequential execution only.\n\n", "")
        text = text.replace("## Out of scope\n\nPackaging.\n\n", "")
        text = text.replace("## Open questions\n\nNone.\n\n", "")
        self.assertEqual(self.validate(text), [])
        parsed = self.parse(text=text)
        self.assertEqual(parsed["open_questions"], [])

    def test_missing_section_is_reported(self):
        text = VALID_PLAN.replace(
            "## Verification\n\n- python3 -m unittest discover -s tests -v\n", ""
        )
        parsed = self.parse(text=text)
        diagnostics = plan.validate_plan(parsed, str(self.repo))
        self.assertIn("missing_section", self.code_set(diagnostics))
        self.assertTrue(
            any(
                d["message"] == "## Verification section is missing"
                for d in diagnostics
            )
        )

    def test_fenced_examples_are_not_parsed(self):
        text = VALID_PLAN.replace(
            "Behavior lives in `src/app.py`.",
            "Example plan, not real steps:\n\n"
            "```markdown\n## Steps\n\n9. Fake step\n   depends on: nope\n\n"
            "/etc/passwd and `../escape.py`\n```",
        )
        parsed = self.parse(text=text)
        self.assertEqual([s["id"] for s in parsed["steps"]], [1, 2])
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])

    def test_malformed_dependency_value(self):
        text = VALID_PLAN.replace("depends on: none", "depends on: one")
        self.assertIn("malformed_dependency", self.codes(self.validate(text)))

    def test_unknown_dependency_is_reported(self):
        unknown = VALID_PLAN.replace("depends on: none", "depends on: 9")
        self.assertIn("unknown_dependency", self.codes(self.validate(unknown)))

    def test_self_dependency_is_reported(self):
        self_dep = VALID_PLAN.replace(
            "depends on: 1\n   acceptance: A2", "depends on: 2\n   acceptance: A2"
        )
        self.assertIn("self_dependency", self.codes(self.validate(self_dep)))

    def test_cyclic_dependency_is_reported(self):
        cyclic = VALID_PLAN.replace("depends on: none", "depends on: 2")
        diagnostics = self.validate(cyclic)
        self.assertIn("cyclic_dependency", self.codes(diagnostics))
        self.assertIn(
            1, [d["step"] for d in diagnostics if d["code"] == "cyclic_dependency"]
        )

    def test_missing_and_duplicate_step_ids(self):
        duplicate = VALID_PLAN.replace(
            "2. [ ] Polish docstring", "1. [ ] Polish docstring"
        )
        self.assertIn("duplicate_step_id", self.codes(self.validate(duplicate)))

        gap = VALID_PLAN.replace("2. [ ] Polish docstring", "3. [ ] Polish docstring")
        gap = gap.replace(
            "depends on: 1\n   acceptance: A2", "depends on: 2\n   acceptance: A2"
        )
        diagnostics = self.validate(gap)
        self.assertIn("missing_step_id", self.codes(diagnostics))
        self.assertIn("unknown_dependency", self.codes(diagnostics))

    def test_acceptance_references(self):
        unknown = VALID_PLAN.replace("acceptance: A1", "acceptance: A9")
        self.assertIn(
            "unknown_acceptance_reference", self.codes(self.validate(unknown))
        )

        missing = VALID_PLAN.replace("   acceptance: A1\n", "")
        self.assertIn(
            "missing_acceptance_reference", self.codes(self.validate(missing))
        )

    def test_missing_per_step_contract(self):
        no_done = VALID_PLAN.replace("   done when: greet calls flag\n", "")
        diagnostics = self.validate(no_done)
        self.assertIn("missing_step_contract", self.codes(diagnostics))

        no_test = VALID_PLAN.replace(
            "   test: python3 -m unittest tests.test_app -v\n", ""
        )
        self.assertIn("missing_step_contract", self.codes(self.validate(no_test)))

        bare_none = VALID_PLAN.replace(
            "   test: python3 -m unittest tests.test_app -v",
            "   test: none",
        )
        self.assertIn("missing_step_contract", self.codes(self.validate(bare_none)))

    def test_unresolved_open_question_blocks_attached_step(self):
        text = VALID_PLAN.replace(
            "None.\n\n## Verification", "- Ship it? [step 1]\n\n## Verification"
        )
        diagnostics = self.validate(text)
        blocked = [d for d in diagnostics if d["code"] == "open_question_unresolved"]
        self.assertEqual([d["step"] for d in blocked], [1])

        resolved = text.replace("- Ship it? [step 1]", "- [resolved] Ship it? [step 1]")
        self.assertNotIn(
            "open_question_unresolved", self.codes(self.validate(resolved))
        )

    def test_absolute_escaping_and_symlinked_paths(self):
        absolute = VALID_PLAN.replace("`src/app.py`", "`/etc/hosts`", 1)
        self.assertIn("absolute_path", self.codes(self.validate(absolute)))

        escaping = VALID_PLAN.replace("`src/app.py`", "`../outside.md`", 1)
        self.assertIn("escaping_path", self.codes(self.validate(escaping)))

        outside = Path(self.tmp.name) / "outside.py"
        outside.write_text("x = 1\n", encoding="utf-8")
        (self.repo / "src" / "link.py").symlink_to(outside)
        linked = VALID_PLAN.replace(
            "creates: src/extra.py",
            "creates: src/extra.py\n   - Also reads `src/link.py`.",
        )
        self.assertIn("symlink_escape", self.codes(self.validate(linked)))

    def test_new_file_must_be_declared_as_creation(self):
        undeclared = VALID_PLAN.replace(
            "   - Tidy prose.",
            "   - Tidy prose in `src/brand_new.py`.",
        )
        self.assertIn("missing_file", self.codes(self.validate(undeclared)))

        declared = VALID_PLAN.replace(
            "creates: src/extra.py", "creates: src/extra.py, src/brand_new.py"
        )
        declared = declared.replace(
            "   - Tidy prose.",
            "   - Tidy prose in `src/brand_new.py`.",
        )
        self.assertEqual(self.validate(declared), [])

    def test_deleted_file_is_reported(self):
        path = self.write_plan()
        (self.repo / "src" / "app.py").unlink()
        parsed = plan.parse_plan(str(path))
        self.assertIn(
            "missing_file", self.code_set(plan.validate_plan(parsed, str(self.repo)))
        )

    def test_anchors_follow_moved_quotes(self):
        path = self.write_plan()
        (self.repo / "src" / "app.py").write_text(
            "# header\n" + APP_PY, encoding="utf-8"
        )
        parsed = plan.parse_plan(str(path))
        self.assertEqual(plan.check_anchors(parsed, str(self.repo), [1, 2]), [])

    def test_utf8_bom_changes_neither_title_nor_digest(self):
        plain_path = self.write_plan(VALID_PLAN, name="plain.md")
        bom_path = self.repo / "plans" / "bom.md"
        bom_path.write_bytes(b"\xef\xbb\xbf" + VALID_PLAN.encode("utf-8"))
        plain = plan.parse_plan(str(plain_path))
        bom = plan.parse_plan(str(bom_path))
        self.assertEqual(bom["title"], "Greeting")
        self.assertEqual(bom["title"], plain["title"])
        self.assertEqual(plan.plan_digest(bom), plan.plan_digest(plain))
        self.assertEqual(plan.validate_plan(bom, str(self.repo)), [])

    def test_single_quoted_anchor(self):
        source = 'def greet(name="world"):\n    return "hello"\n'
        (self.repo / "src" / "app.py").write_text(source, encoding="utf-8")
        text = VALID_PLAN.replace(
            "   - Call flag from greet, rests on `src/app.py:1` \"def greet():\".",
            "   - Call flag from greet, rests on `src/app.py:1` 'def greet(name=\"world\"):'.",
        )
        parsed = self.parse(text=text)
        self.assertEqual(plan.check_anchors(parsed, str(self.repo), [1]), [])
        changed = source.replace('"world"', '"universe"')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_missing"])

    def test_single_quoted_anchor_cut_by_apostrophe_reports_unparsable(self):
        source = 'def greet(name="world"):\n    return "it\'s hello"\n'
        (self.repo / "src" / "app.py").write_text(source, encoding="utf-8")
        text = VALID_PLAN.replace(
            "   - Call flag from greet, rests on `src/app.py:1` \"def greet():\".",
            "   - Call flag from greet, rests on `src/app.py:2` 'return \"it's hello\"'.",
        )
        parsed = self.parse(text=text)
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_unparsable"])
        self.assertEqual(diagnostics[0]["step"], 1)
        self.assertIn("other quote form", diagnostics[0]["message"])
        self.assertIn("neighbouring line", diagnostics[0]["message"])

    def test_cut_anchor_followed_by_digit_reports_unparsable(self):
        source = 'x = "a\'1"\n'
        (self.repo / "src" / "app.py").write_text(source, encoding="utf-8")
        text = VALID_PLAN.replace(
            "   - Call flag from greet, rests on `src/app.py:1` \"def greet():\".",
            "   - Call flag from greet, rests on `src/app.py:1` 'x = \"a'1\"'.",
        )
        parsed = self.parse(text=text)
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_unparsable"])

    def test_double_quoted_anchor_still_works(self):
        parsed = self.parse()
        self.assertEqual(plan.check_anchors(parsed, str(self.repo), [1]), [])

    def test_anchor_missing_when_quote_changes(self):
        path = self.write_plan()
        changed = APP_PY.replace('def greet():', 'def hello():')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")
        parsed = plan.parse_plan(str(path))
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_missing"])
        self.assertEqual(diagnostics[0]["step"], 1)

    def test_anchor_ambiguous_when_quote_matches_several_lines(self):
        (self.repo / "src" / "dup.py").write_text("dup\nother\ndup\n", encoding="utf-8")
        text = VALID_PLAN.replace(
            "   - Call flag from greet, rests on `src/app.py:1` \"def greet():\".",
            "   - Call flag from greet, rests on `src/dup.py:2` \"dup\".",
        )
        path = self.write_plan(text)
        parsed = plan.parse_plan(str(path))
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_ambiguous"])

    def test_anchor_source_missing_for_deleted_file(self):
        path = self.write_plan()
        (self.repo / "src" / "app.py").unlink()
        parsed = plan.parse_plan(str(path))
        diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
        self.assertEqual(self.codes(diagnostics), ["anchor_source_missing"])

    def test_unselected_step_anchors_are_not_checked(self):
        path = self.write_plan()
        changed = APP_PY.replace('def greet():', 'def hello():')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")
        parsed = plan.parse_plan(str(path))
        self.assertEqual(plan.check_anchors(parsed, str(self.repo), [2]), [])

    def test_digest_ignores_progress_and_anchor_spans(self):
        base = plan.plan_digest(self.parse())
        ticked = plan.plan_digest(
            self.parse(
                text=VALID_PLAN.replace("1. [ ] Add flag call", "1. [x] Add flag call")
            )
        )
        moved = plan.plan_digest(
            self.parse(text=VALID_PLAN.replace("`src/app.py:1`", "`src/app.py:9`"))
        )
        repinned = plan.plan_digest(
            self.parse(
                text=VALID_PLAN.replace(
                    '`src/app.py:1` "def greet():"',
                    '`src/app.py:2` \'return "hello"\'',
                )
            )
        )
        self.assertEqual(base, ticked)
        self.assertEqual(base, moved)
        self.assertEqual(base, repinned)

    def test_digest_changes_on_semantic_edit(self):
        base = plan.plan_digest(self.parse())
        edited = plan.plan_digest(
            self.parse(
                text=VALID_PLAN.replace(
                    "done when: greet calls flag", "done when: greet returns a flag"
                )
            )
        )
        self.assertNotEqual(base, edited)

    def test_dependency_order_topological(self):
        reversed_plan = VALID_PLAN.replace(
            "1. [ ] Add flag call — wire flag into greet.\n   depends on: none",
            "1. [ ] Add flag call — wire flag into greet.\n   depends on: 2",
        ).replace(
            "2. [ ] Polish docstring — tidy the module docstring.\n   depends on: 1",
            "2. [ ] Polish docstring — tidy the module docstring.\n   depends on: none",
        )
        parsed = self.parse(text=reversed_plan)
        self.assertEqual(plan.dependency_order(parsed), [2, 1])

        cyclic = VALID_PLAN.replace("depends on: none", "depends on: 2")
        parsed_cyclic = self.parse(text=cyclic)
        self.assertIsNone(plan.dependency_order(parsed_cyclic))

    def test_in_place_verification_step_validates_clean(self):
        text = VALID_PLAN.replace(
            "2. [ ] Polish docstring — tidy the module docstring.\n   depends on: 1\n   acceptance: A2\n   creates: src/extra.py\n   - Tidy prose.\n   done when: docstring reads clean\n   test: none — manual review",
            "2. [ ] Verify greeting unchanged — confirm existing behavior still holds.\n   depends on: 1\n   acceptance: A2\n   - No code change needed; verify `src/app.py:1` \"def greet():\".\n   done when: existing greet behavior is confirmed\n   test: none — verification by inspection",
        )
        parsed = self.parse(text=text)
        self.assertEqual(parsed["steps"][1]["id"], 2)
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])

    def test_appended_undo_step_keeps_consecutive_ids(self):
        text = """# Greeting

## Context

Behavior lives in `src/app.py`.

## Summary

| File | Change |
|------|--------|
| `src/app.py` | Add and revert flag call. |

## Steps

1. [ ] Add flag call — wire flag into greet.
   depends on: none
   acceptance: A1
   - Call flag from greet, rests on `src/app.py:1` "def greet():".
   done when: greet calls flag
   test: python3 -m unittest tests.test_app -v
2. [ ] Polish docstring — tidy the module docstring.
   depends on: 1
   acceptance: A2
   creates: src/extra.py
   - Tidy prose.
   done when: docstring reads clean
   test: none — manual review
3. [ ] Revert flag call — remove the flag call if it proves unnecessary.
   depends on: 1
   acceptance: A3
   - Remove flag call from greet, rests on `src/app.py:1` "def greet():".
   done when: greet no longer calls flag
   test: python3 -m unittest tests.test_app -v

## Acceptance

- A1. greet calls flag
- A2. docstring is tidy
- A3. undo step is present

## Decisions

Sequential execution only.

## Out of scope

Packaging.

## Open questions

None.

## Verification

- python3 -m unittest discover -s tests -v
"""
        parsed = self.parse(text=text)
        self.assertEqual([s["id"] for s in parsed["steps"]], [1, 2, 3])
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])


class PlanCliTests(PlanTestBase):
    def test_validate_exits_zero_for_valid_plan(self):
        path = self.write_plan()
        result = self.run_cli("validate", str(path))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["diagnostics"], [])
        self.assertEqual(len(payload["digest"]), 64)

    def test_validate_exits_one_for_invalid_plan(self):
        path = self.write_plan(VALID_PLAN.replace("depends on: none", "depends on: 9"))
        result = self.run_cli("validate", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["diagnostics"][0]["code"], "unknown_dependency")

    def test_validate_steps_scopes_unresolved_open_question(self):
        text = VALID_PLAN.replace(
            "None.\n\n## Verification", "- Ship it? [step 1]\n\n## Verification"
        )
        path = self.write_plan(text)
        result = self.run_cli("validate", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [
                d["step"]
                for d in payload["diagnostics"]
                if d["code"] == "open_question_unresolved"
            ],
            [1],
        )

        scoped = self.run_cli("validate", str(path), "--steps", "2")
        self.assertEqual(scoped.returncode, 0)
        self.assertEqual(json.loads(scoped.stdout)["diagnostics"], [])

    def test_validate_steps_rejects_malformed_step_list(self):
        path = self.write_plan()
        result = self.run_cli("validate", str(path), "--steps", "1,x")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")

    def test_validate_steps_rejects_unknown_step_id(self):
        path = self.write_plan()
        result = self.run_cli("validate", str(path), "--steps", "1,9")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")
        self.assertIn("9", payload["error"]["message"])

    def test_missing_plan_file_exits_two(self):
        result = self.run_cli("validate", str(self.repo / "plans" / "nope.md"))
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "io_error")

    def test_unknown_command_exits_two(self):
        result = self.run_cli("frobnicate")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")

    def test_inspect_reports_dependency_order(self):
        reversed_plan = VALID_PLAN.replace(
            "1. [ ] Add flag call — wire flag into greet.\n   depends on: none",
            "1. [ ] Add flag call — wire flag into greet.\n   depends on: 2",
        ).replace(
            "2. [ ] Polish docstring — tidy the module docstring.\n   depends on: 1",
            "2. [ ] Polish docstring — tidy the module docstring.\n   depends on: none",
        )
        path = self.write_plan(reversed_plan)
        result = self.run_cli("inspect", str(path))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        orders = {step["id"]: step["order"] for step in payload["steps"]}
        self.assertEqual(orders, {2: 0, 1: 1})

    def test_inspect_reports_per_step_done_and_no_checklist(self):
        path = self.write_plan(
            VALID_PLAN.replace("1. [ ] Add flag call", "1. [x] Add flag call")
        )
        result = self.run_cli("inspect", str(path))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertNotIn("checklist", payload)
        done = {step["id"]: step["done"] for step in payload["steps"]}
        self.assertEqual(done, {1: True, 2: False})

    def test_inspect_to_init_refuses_checked_steps_without_durable_state(self):
        state_root = Path(self.tmp.name) / "state"
        for text in (
            VALID_PLAN.replace("1. [ ] Add flag call", "1. [x] Add flag call"),
            VALID_PLAN.replace("[ ]", "[x]"),
        ):
            with self.subTest(text=text):
                path = self.write_plan(text)
                inspected = self.run_cli("inspect", str(path))
                self.assertEqual(inspected.returncode, 0, inspected.stderr)
                steps = json.loads(inspected.stdout)["steps"]
                request = {
                    "identity": {
                        "worktree_root": str(self.repo),
                        "git_dir": str(self.repo / ".git"),
                        "branch": "master",
                        "head": "",
                        "plan_realpath": str(path.resolve()),
                    },
                    "step_ids": [step["id"] for step in steps],
                    "step_dependencies": {
                        str(step["id"]): step["depends_on"] for step in steps
                    },
                }
                for attempted in (
                    request,
                    request
                    | {
                        "step_ids": [step["id"] for step in steps if not step["done"]],
                        "step_dependencies": {},
                    },
                ):
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(RUN_STATE_SCRIPT),
                            "--state-root",
                            str(state_root),
                            "init",
                        ],
                        input=json.dumps(attempted),
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(
                        json.loads(result.stderr)["error"]["code"],
                        "completion_state_missing",
                    )
                    self.assertEqual(list(state_root.glob("*.json")), [])

    def initialize_plan_state(self):
        path = self.write_plan()
        inspected = self.run_cli("inspect", str(path))
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        steps = json.loads(inspected.stdout)["steps"]
        state_root = Path(self.tmp.name) / "state"
        request = {
            "identity": {
                "worktree_root": str(self.repo),
                "git_dir": str(self.repo / ".git"),
                "branch": "master",
                "head": "",
                "plan_realpath": str(path.resolve()),
            },
            "step_ids": [step["id"] for step in steps],
            "step_dependencies": {
                str(step["id"]): step["depends_on"] for step in steps
            },
        }
        initialized = subprocess.run(
            [
                sys.executable,
                str(RUN_STATE_SCRIPT),
                "--state-root",
                str(state_root),
                "init",
            ],
            input=json.dumps(request),
            capture_output=True,
            text=True,
        )
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        state_path = next(state_root.glob("*.json"))
        return path, state_root, request, state_path

    def test_inspect_to_init_keeps_all_steps_and_dependencies_pending(self):
        _, _, _, state_path = self.initialize_plan_state()
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(
            {step_id: step["status"] for step_id, step in state["steps"].items()},
            {"1": "pending", "2": "pending"},
        )
        self.assertEqual(state["steps"]["2"]["depends_on"], ["1"])
        self.assertTrue(all(not step["evidence"] for step in state["steps"].values()))

    def test_existing_state_remains_authoritative_after_plan_checkbox_changes(self):
        path, state_root, request, state_path = self.initialize_plan_state()
        state = json.loads(state_path.read_text(encoding="utf-8"))
        before = state_path.read_bytes()
        path.write_text(
            VALID_PLAN.replace("1. [ ] Add flag call", "1. [x] Add flag call"),
            encoding="utf-8",
        )
        shown = subprocess.run(
            [
                sys.executable,
                str(RUN_STATE_SCRIPT),
                "--state-root",
                str(state_root),
                "show",
            ],
            input=json.dumps({"identity": request["identity"]}),
            capture_output=True,
            text=True,
        )
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout)["steps"], state["steps"])
        self.assertEqual(state_path.read_bytes(), before)

    def test_inspect_returns_plan_title(self):
        path = self.write_plan()
        result = self.run_cli("inspect", str(path))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["title"], "Greeting")

    def test_openspec_repo_refused_with_stable_code(self):
        (self.repo / "openspec").mkdir()
        path = self.write_plan()
        for args in (
            ("validate", str(path)),
            ("inspect", str(path)),
            ("anchors", str(path)),
        ):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 1, args)
            payload = json.loads(result.stdout)
            codes = [d["code"] for d in payload["diagnostics"]]
            self.assertIn("openspec_project", codes, args)
            diagnostic = payload["diagnostics"][codes.index("openspec_project")]
            self.assertEqual(
                diagnostic["path"], str((self.repo / "openspec").resolve())
            )
            self.assertIn(
                str(ROOT / "skills" / "spec-flow" / "SKILL.md"), diagnostic["message"]
            )
            self.assertIn(
                "plugins/code-flow/skills/spec-flow/SKILL.md", diagnostic["message"]
            )

    def test_openspec_repo_select_refused_with_stable_code(self):
        (self.repo / "openspec").mkdir()
        self.write_plan(name="only.md")
        result = self.run_cli("select", str(self.repo))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [d["code"] for d in payload["diagnostics"]], ["openspec_project"]
        )

    def test_non_openspec_repo_has_no_openspec_diagnostic(self):
        path = self.write_plan()
        for args in (
            ("validate", str(path)),
            ("inspect", str(path)),
            ("anchors", str(path)),
            ("select", str(self.repo)),
        ):
            result = self.run_cli(*args)
            payload = json.loads(result.stdout)
            codes = [d["code"] for d in payload["diagnostics"]]
            self.assertNotIn("openspec_project", codes, args)

    def test_select_single_candidate(self):
        self.write_plan(name="only.md")
        result = self.run_cli("select", str(self.repo))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["selected"], "plans/only.md")
        self.assertEqual(payload["candidates"], ["plans/only.md"])

    def test_select_excludes_root_and_ticket_archives(self):
        self.write_plan(name="only.md")
        root_archive = self.repo / "plans" / "archive"
        ticket_archive = self.repo / "plans" / "TICKET-1" / "archive"
        root_archive.mkdir()
        ticket_archive.mkdir(parents=True)
        (root_archive / "2026-11-06-finished.md").write_text(
            VALID_PLAN, encoding="utf-8"
        )
        (ticket_archive / "2026-11-06-finished.md").write_text(
            VALID_PLAN, encoding="utf-8"
        )

        result = self.run_cli("select", str(self.repo))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["candidates"], ["plans/only.md"])

    def test_select_without_active_plans_excludes_archives(self):
        archive = self.repo / "plans" / "archive"
        archive.mkdir()
        (archive / "2026-11-06-finished.md").write_text(VALID_PLAN, encoding="utf-8")

        result = self.run_cli("select", str(self.repo))

        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["candidates"], [])
        self.assertIsNone(json.loads(result.stdout)["selected"])

    def test_relocated_select_excludes_archives_and_keeps_ticket_plans(self):
        package = SCRIPT.parents[3]
        relocated = Path(self.tmp.name) / "installed package with spaces"
        shutil.copytree(
            package, relocated, ignore=shutil.ignore_patterns("__pycache__")
        )
        root_archive = self.repo / "plans" / "archive"
        ticket = self.repo / "plans" / "TICKET-1"
        root_archive.mkdir()
        (ticket / "archive").mkdir(parents=True)
        (root_archive / "2026-11-06-finished.md").write_text(
            VALID_PLAN, encoding="utf-8"
        )
        (ticket / "archive" / "2026-11-06-finished.md").write_text(
            VALID_PLAN, encoding="utf-8"
        )
        (ticket / "active.md").write_text(VALID_PLAN, encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(relocated / "skills/plan-new/scripts/plan.py"),
                "select",
                str(self.repo),
            ],
            cwd=relocated,
            capture_output=True,
            text=True,
            timeout=30,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["selected"], "plans/TICKET-1/active.md"
        )
        self.assertEqual(
            json.loads(result.stdout)["candidates"], ["plans/TICKET-1/active.md"]
        )

    def test_archived_plans_remain_valid_and_inspectable(self):
        completed = VALID_PLAN.replace("[ ]", "[x]")
        original = self.write_plan(completed, name="finished.md")
        original_digest = json.loads(self.run_cli("inspect", str(original)).stdout)[
            "digest"
        ]
        archive = self.repo / "plans" / "archive"
        archive.mkdir()
        archived = archive / "2026-11-06-finished.md"
        original.rename(archived)

        validation = self.run_cli("validate", str(archived))
        inspection = self.run_cli("inspect", str(archived))

        self.assertEqual(validation.returncode, 0, validation.stderr)
        self.assertEqual(json.loads(validation.stdout)["diagnostics"], [])
        self.assertEqual(inspection.returncode, 0, inspection.stderr)
        payload = json.loads(inspection.stdout)
        self.assertEqual(payload["digest"], original_digest)
        self.assertEqual([step["done"] for step in payload["steps"]], [True, True])

    def test_select_lists_multiple_candidates(self):
        self.write_plan(name="b plan.md")
        self.write_plan(name="a plan.md")
        ticket = self.repo / "plans" / "TICKET-1"
        ticket.mkdir()
        (ticket / "c plan.md").write_text(VALID_PLAN, encoding="utf-8")
        result = self.run_cli("select", str(self.repo))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertIsNone(payload["selected"])
        self.assertEqual(
            payload["candidates"],
            ["plans/TICKET-1/c plan.md", "plans/a plan.md", "plans/b plan.md"],
        )

    def test_select_without_candidates(self):
        result = self.run_cli("select", str(self.repo))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["candidates"], [])

    def test_anchors_command_checks_only_requested_steps(self):
        path = self.write_plan()
        changed = APP_PY.replace('def greet():', 'def hello():')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")

        all_steps = self.run_cli("anchors", str(path))
        self.assertEqual(all_steps.returncode, 1)
        payload = json.loads(all_steps.stdout)
        self.assertEqual(payload["diagnostics"][0]["code"], "anchor_missing")

        remaining = self.run_cli("anchors", str(path), "--steps", "2")
        self.assertEqual(remaining.returncode, 0)
        self.assertEqual(json.loads(remaining.stdout)["diagnostics"], [])

    def test_anchors_command_rejects_malformed_step_list(self):
        path = self.write_plan()
        result = self.run_cli("anchors", str(path), "--steps", "1,x")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")

    def test_anchors_command_rejects_unknown_step_id(self):
        path = self.write_plan()
        result = self.run_cli("anchors", str(path), "--steps", "9")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")
        self.assertIn("9", payload["error"]["message"])

    def test_anchors_command_rejects_extra_argument(self):
        path = self.write_plan()
        result = self.run_cli("anchors", str(path), "extra")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")

    def test_anchor_unreadable_source_returns_io_error(self):
        if os.getuid() == 0:
            self.skipTest("chmod blocking does not apply when running as root")
        (self.repo / "src" / "secret.py").write_text("x = 1\n", encoding="utf-8")
        os.chmod(self.repo / "src" / "secret.py", 0o000)
        self.addCleanup(os.chmod, self.repo / "src" / "secret.py", 0o644)
        text = VALID_PLAN.replace(
            "   - Call flag from greet, rests on `src/app.py:1` \"def greet():\".",
            "   - Call flag from greet, rests on `src/secret.py:1` \"x = 1\".",
        )
        path = self.write_plan(text)
        result = self.run_cli("anchors", str(path), "--steps", "1")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["diagnostics"][0]["code"], "io_error")

    def test_preflight_runs_stages_in_order(self):
        path = self.write_plan()
        result = self.run_cli("preflight", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [stage["stage"] for stage in payload["stages"]],
            ["openspec", "validate", "anchors"],
        )
        self.assertTrue(all(stage["diagnostics"] == [] for stage in payload["stages"]))
        self.assertEqual(len(payload["digest"]), 64)

    def test_preflight_short_circuits_on_openspec_refusal(self):
        (self.repo / "openspec").mkdir()
        path = self.write_plan(VALID_PLAN.replace("depends on: none", "depends on: 9"))
        result = self.run_cli("preflight", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual([stage["stage"] for stage in payload["stages"]], ["openspec"])
        self.assertEqual(
            payload["stages"][0]["diagnostics"][0]["code"], "openspec_project"
        )

    def test_preflight_short_circuits_on_validation_failure(self):
        path = self.write_plan(VALID_PLAN.replace("depends on: none", "depends on: 9"))
        result = self.run_cli("preflight", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [stage["stage"] for stage in payload["stages"]], ["openspec", "validate"]
        )
        self.assertEqual(
            payload["stages"][1]["diagnostics"][0]["code"], "unknown_dependency"
        )

    def test_preflight_reaches_anchors_after_clean_validation(self):
        path = self.write_plan()
        changed = APP_PY.replace('def greet():', 'def hello():')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")
        result = self.run_cli("preflight", str(path))
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            [stage["stage"] for stage in payload["stages"]],
            ["openspec", "validate", "anchors"],
        )
        self.assertEqual(
            payload["stages"][2]["diagnostics"][0]["code"], "anchor_missing"
        )

    def test_preflight_steps_scopes_open_questions_and_anchors(self):
        text = VALID_PLAN.replace(
            "None.\n\n## Verification", "- Ship it? [step 1]\n\n## Verification"
        )
        path = self.write_plan(text)
        changed = APP_PY.replace('def greet():', 'def hello():')
        (self.repo / "src" / "app.py").write_text(changed, encoding="utf-8")
        scoped = self.run_cli("preflight", str(path), "--steps", "2")
        self.assertEqual(scoped.returncode, 0, scoped.stderr)
        payload = json.loads(scoped.stdout)
        self.assertTrue(all(stage["diagnostics"] == [] for stage in payload["stages"]))

        full = self.run_cli("preflight", str(path))
        self.assertEqual(full.returncode, 1)
        stages = json.loads(full.stdout)["stages"]
        self.assertEqual([stage["stage"] for stage in stages], ["openspec", "validate"])
        codes = {d["code"] for stage in stages for d in stage["diagnostics"]}
        self.assertEqual(codes, {"open_question_unresolved"})

    def test_preflight_rejects_malformed_step_list(self):
        path = self.write_plan()
        result = self.run_cli("preflight", str(path), "--steps", "1,x")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stderr)
        self.assertEqual(payload["error"]["code"], "usage")

    def test_context_anchors_and_unfinished_flag(self):
        text = VALID_PLAN.replace(
            "Behavior lives in `src/app.py`.",
            "Behavior lives in `src/app.py:5` \"def flag():\".",
        ).replace("1. [ ] Add flag call", "1. [x] Add flag call")
        path = self.write_plan(text)
        (self.repo / "src" / "app.py").write_text(
            APP_PY.replace("def greet():", "def hello():"), encoding="utf-8"
        )
        unfinished = self.run_cli("anchors", str(path), "--unfinished")
        self.assertEqual(unfinished.returncode, 0, unfinished.stderr)
        self.assertEqual(json.loads(unfinished.stdout)["steps"], [2])

        dup = self.run_cli("anchors", str(path), "--unfinished", "--unfinished")
        self.assertEqual(dup.returncode, 2)
        self.assertEqual(json.loads(dup.stderr)["error"]["code"], "usage")

        (self.repo / "src" / "app.py").write_text(
            APP_PY.replace("def flag():", "def renamed_flag():"), encoding="utf-8"
        )
        context_broken = self.run_cli("anchors", str(path), "--steps", "2")
        self.assertEqual(context_broken.returncode, 1)
        diagnostics = json.loads(context_broken.stdout)["diagnostics"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["code"], "anchor_missing")
        self.assertIsNone(diagnostics[0]["step"])

    def test_tilde_and_four_backtick_fences_are_masked(self):
        text = VALID_PLAN.replace(
            "Behavior lives in `src/app.py`.",
            "Examples:\n\n~~~markdown\n## Steps\n`/etc/passwd`\n~~~\n\n"
            "````markdown\n```python\n../escape.py\n```\n`/etc/hosts`\n````",
        )
        path = self.write_plan(text)
        parsed = plan.parse_plan(str(path))
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])

    def test_check_anchors_rejects_traversal_symlink_escape_and_nonregular_files(self):
        outside = Path(self.tmp.name) / "outside.py"
        outside.write_text("secret = 1\n", encoding="utf-8")
        (self.repo / "src" / "escape.py").symlink_to(outside)
        fifo = self.repo / "src" / "pipe.py"
        os.mkfifo(fifo)
        for anchor, expected_code in (
            ('`/etc/hosts:1` "localhost"', "absolute_path"),
            ('`../outside.py:1` "secret = 1"', "escaping_path"),
            ('`src/escape.py:1` "secret = 1"', "symlink_escape"),
            ('`src/pipe.py:1` "x"', "io_error"),
        ):
            with self.subTest(anchor=anchor):
                text = VALID_PLAN.replace(
                    '   - Call flag from greet, rests on `src/app.py:1` "def greet():".',
                    f"   - Call flag from greet, rests on {anchor}.",
                )
                parsed = plan.parse_plan(str(self.write_plan(text)))
                diagnostics = plan.check_anchors(parsed, str(self.repo), [1])
                self.assertEqual([d["code"] for d in diagnostics], [expected_code])

    def test_validation_diagnostics_and_utf8_io_errors(self):
        dup_section = VALID_PLAN + "\n## Decisions\n\nAgain.\n"
        self.assertIn(
            "duplicate_section",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(dup_section))), str(self.repo)
                )
            ],
        )
        orphan = VALID_PLAN.replace(
            "## Steps\n\n1. [ ]", "## Steps\n\nOrphan line\n\n1. [ ]"
        )
        self.assertIn(
            "orphan_step_content",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(orphan))), str(self.repo)
                )
            ],
        )
        empty_steps = (
            VALID_PLAN.split("## Steps\n")[0]
            + "## Steps\n\n## Acceptance\n\n- A1. one\n\n## Verification\n\n- ok\n"
        )
        self.assertIn(
            "missing_step_id",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(empty_steps))), str(self.repo)
                )
            ],
        )
        blank_done = VALID_PLAN.replace(
            "   done when: greet calls flag", "   done when:   "
        )
        self.assertIn(
            "missing_step_contract",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(blank_done))), str(self.repo)
                )
            ],
        )
        blank_test = VALID_PLAN.replace(
            "   test: python3 -m unittest tests.test_app -v", "   test:   "
        )
        self.assertIn(
            "missing_step_contract",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(blank_test))), str(self.repo)
                )
            ],
        )
        bad_acc = VALID_PLAN.replace("acceptance: A1", "acceptance: B1")
        self.assertIn(
            "unknown_acceptance_reference",
            [
                d["code"]
                for d in plan.validate_plan(
                    plan.parse_plan(str(self.write_plan(bad_acc))), str(self.repo)
                )
            ],
        )

        upper_q = VALID_PLAN.replace(
            "None.\n\n## Verification", "- Ship it? [STEP 1]\n\n## Verification"
        )
        upper_diags = plan.validate_plan(
            plan.parse_plan(str(self.write_plan(upper_q))), str(self.repo)
        )
        self.assertEqual(
            [(d["code"], d["step"]) for d in upper_diags],
            [("open_question_unresolved", 1)],
        )

        unattached_q = VALID_PLAN.replace(
            "None.\n\n## Verification", "- Unattached question?\n\n## Verification"
        )
        unattached_path = self.write_plan(unattached_q)
        scoped_res = self.run_cli("validate", str(unattached_path), "--steps", "2")
        self.assertEqual(scoped_res.returncode, 1)
        self.assertEqual(
            [
                (d["code"], d["step"])
                for d in json.loads(scoped_res.stdout)["diagnostics"]
            ],
            [("unresolved_open_question", None)],
        )

        bad_plan = self.repo / "plans" / "bad-utf8.md"
        bad_plan.write_bytes(b"\xff\xfe# Bad\n")
        bad_plan_res = self.run_cli("validate", str(bad_plan))
        self.assertEqual(bad_plan_res.returncode, 2)
        self.assertEqual(json.loads(bad_plan_res.stderr)["error"]["code"], "io_error")

        bad_src = self.repo / "src" / "bad.py"
        bad_src.write_bytes(b"\xff\xfe\x00")
        bad_anchor_plan = self.write_plan(
            VALID_PLAN.replace(
                '   - Call flag from greet, rests on `src/app.py:1` "def greet():".',
                '   - Call flag from greet, rests on `src/bad.py:1` "x".',
            )
        )
        bad_anchor_res = self.run_cli("anchors", str(bad_anchor_plan), "--steps", "1")
        self.assertEqual(bad_anchor_res.returncode, 1)
        self.assertEqual(
            json.loads(bad_anchor_res.stdout)["diagnostics"][0]["code"], "io_error"
        )

    def test_waves_groups_disjoint_ready_steps_and_respects_overlaps_and_deps(self):
        (self.repo / "src" / "other.py").write_text(
            "def helper():\n    return 1\n", encoding="utf-8"
        )
        wave_plan = """# Parallel waves

## Context

Code lives in `src/app.py` and `src/other.py`.

## Summary

| File | Change |
| --- | --- |
| `src/app.py` | Step 1 |
| `src/other.py` | Step 2 |
| `src/new_c.py` | Step 3 |

## Steps

1. [ ] Edit app — update app.
   depends on: none
   acceptance: A1
   - Anchor `src/app.py:1` "def greet():".
   done when: app updated
   test: python3 -m unittest tests.test_app -v
2. [ ] Edit other — update other in parallel.
   depends on: none
   acceptance: A1
   - Anchor `src/other.py:1` "def helper():".
   done when: other updated
   test: python3 -m unittest tests.test_other -v
3. [ ] Overlap app — also touches app.py.
   depends on: none
   acceptance: A1
   creates: src/new_c.py
   - Anchor `src/app.py:5` "def flag():".
   done when: flag updated
   test: python3 -m unittest tests.test_flag -v
4. [ ] Finalize — depends on 1 and 2.
   depends on: 1, 2
   acceptance: A1
   creates: src/final.py
   - Finish up.
   done when: final file created
   test: python3 -m unittest tests.test_final -v

## Acceptance

- A1. all steps work

## Decisions

Keep existing defaults.

## Out of scope

Packaging.

## Verification

Run unit tests.
"""
        path = self.write_plan(wave_plan)
        res = self.run_cli("waves", str(path))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["diagnostics"], [])
        waves = payload["waves"]
        self.assertEqual(
            [(w["steps"], w["parallel"]) for w in waves],
            [([1, 2], True), ([3, 4], True)],
        )

    def test_waves_serializes_unowned_steps_and_unblocks_completed_steps(self):
        unowned_and_done_plan = """# Unowned and completed steps

## Context

Code lives in `src/app.py`.

## Summary

| File | Change |
| --- | --- |
| `src/app.py` | Baseline |

## Steps

1. [x] Completed step — already finished.
   depends on: none
   acceptance: A1
   creates: src/done.py
   - Finish earlier work.
   done when: done file exists
   test: python3 -m unittest tests.test_done -v
2. [ ] Unowned ready step — has no owned paths.
   depends on: 1
   acceptance: A1
   - Coordinate configuration.
   done when: config reviewed
   test: none — manual review
3. [ ] Disjoint created step — ready at the same time as step 2.
   depends on: 1
   acceptance: A1
   creates: src/independent.py
   - Create independent file.
   done when: independent file exists
   test: python3 -m unittest tests.test_independent -v

## Acceptance

- A1. all steps work

## Verification

Run unit tests.
"""
        path = self.write_plan(unowned_and_done_plan, name="unowned-done.md")
        res = self.run_cli("waves", str(path))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["diagnostics"], [])
        self.assertEqual(
            [(w["steps"], w["parallel"], w["owned_paths"]) for w in payload["waves"]],
            [
                ([2], False, {"2": []}),
                ([3], False, {"3": ["src/independent.py"]}),
            ],
        )

    def test_waves_separates_shared_unanchored_backticked_paths(self):
        (self.repo / "src" / "shared.py").write_text("VALUE = 1\n", encoding="utf-8")
        shared_plan = """# Shared backticked path

## Context

Shared code lives in `src/shared.py`.

## Summary

| File | Change |
| --- | --- |
| `src/shared.py` | Shared target |

## Steps

1. [ ] Update shared with creation — creates new file too.
   depends on: none
   acceptance: A1
   creates: src/new_one.py
   - Update `src/shared.py` alongside the new file.
   done when: shared and new_one updated
   test: python3 -m unittest tests.test_one -v
2. [ ] Update shared with another creation — touches the same unanchored path.
   depends on: none
   acceptance: A1
   creates: src/new_two.py
   - Update `src/shared.py` alongside the second file.
   done when: shared and new_two updated
   test: python3 -m unittest tests.test_two -v
3. [ ] Update shared with dot prefix — normalized to the same path.
   depends on: none
   acceptance: A1
   creates: src/new_three.py
   - Update `./src/shared.py` with relative prefix.
   done when: shared normalized
   test: python3 -m unittest tests.test_three -v

## Acceptance

- A1. all steps work

## Verification

Run unit tests.
"""
        path = self.write_plan(shared_plan, name="shared-backtick.md")
        res = self.run_cli("waves", str(path))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["diagnostics"], [])
        self.assertEqual(
            [(w["steps"], w["parallel"], w["owned_paths"]) for w in payload["waves"]],
            [
                ([1], False, {"1": ["src/new_one.py", "src/shared.py"]}),
                ([2], False, {"2": ["src/new_two.py", "src/shared.py"]}),
                ([3], False, {"3": ["src/new_three.py", "src/shared.py"]}),
            ],
        )

    def test_waves_returns_empty_waves_and_diagnostics_on_invalid_plan(self):
        invalid_plan = VALID_PLAN.replace("depends on: 1", "depends on: 99")
        path = self.write_plan(invalid_plan, name="invalid-waves.md")
        res = self.run_cli("waves", str(path))
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["waves"], [])
        self.assertTrue(payload["diagnostics"])


VALID_DESIGN = """# Greeting flag

## Problem

Callers cannot toggle greeting output.

## Solution

Expose a flag switch on greet.

## User stories

1. As a caller, I want greet to call flag, so that behavior is toggleable.
2. As a maintainer, I want tidy docstrings, so that code stays readable.

## Decisions

Keep existing defaults.

## Testing

Verify greet through unit tests.

## Out of scope

Packaging.
"""


class DesignPointerTests(PlanTestBase):
    def write_design(self, text=VALID_DESIGN, name="greeting.md"):
        designs_dir = self.repo / "designs"
        designs_dir.mkdir(exist_ok=True)
        path = designs_dir / name
        path.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return path, f"designs/{name}", digest

    def plan_with_pointer(self, pointer_line, acceptance=None):
        text = VALID_PLAN.replace(
            "Behavior lives in `src/app.py`.",
            f"{pointer_line}\n\nBehavior lives in `src/app.py`.",
        )
        if acceptance is None:
            text = text.replace("- A1. greet calls flag", "- A1. greet calls flag (S1)")
            text = text.replace(
                "- A2. docstring is tidy", "- A2. docstring is tidy (S2)"
            )
        else:
            text = text.replace(
                "- A1. greet calls flag\n- A2. docstring is tidy",
                acceptance,
            )
        return text

    def test_pointer_free_plan_keeps_existing_diagnostics(self):
        text = VALID_PLAN.replace(
            "- A1. greet calls flag",
            "- A1. greet calls flag (S9)",
        )
        parsed = plan.parse_plan(str(self.write_plan(text)))
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])

    def test_valid_design_pointer_and_bullet_form_validate_clean(self):
        _, rel_path, digest = self.write_design()
        for prefix in ("", "- ", "* ", "+ "):
            with self.subTest(prefix=prefix):
                text = self.plan_with_pointer(f"{prefix}design: {rel_path} {digest}")
                path = self.write_plan(text)
                parsed = plan.parse_plan(str(path))
                self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])
                preflight = self.run_cli("preflight", str(path))
                self.assertEqual(preflight.returncode, 0, preflight.stderr)

    def test_fenced_design_pointer_is_ignored(self):
        text = VALID_PLAN.replace(
            "Behavior lives in `src/app.py`.",
            "Example:\n\n```markdown\ndesign: designs/missing.md bad\n```\n\nBehavior lives in `src/app.py`.",
        )
        parsed = plan.parse_plan(str(self.write_plan(text)))
        self.assertEqual(plan.validate_plan(parsed, str(self.repo)), [])

    def test_design_drift_reported_by_validate_and_preflight(self):
        design_path, rel_path, digest = self.write_design()
        plan_path = self.write_plan(
            self.plan_with_pointer(f"design: {rel_path} {digest}")
        )
        design_path.write_text(
            VALID_DESIGN + "\n## Open questions\n\nNone.\n", encoding="utf-8"
        )
        parsed = plan.parse_plan(str(plan_path))
        diagnostics = plan.validate_plan(parsed, str(self.repo))
        self.assertEqual(self.codes(diagnostics), ["design_drift"])

        preflight = self.run_cli("preflight", str(plan_path))
        self.assertEqual(preflight.returncode, 1)
        payload = json.loads(preflight.stdout)
        self.assertEqual(
            [stage["stage"] for stage in payload["stages"]], ["openspec", "validate"]
        )
        self.assertEqual(
            [d["code"] for d in payload["stages"][1]["diagnostics"]],
            ["design_drift"],
        )

    def test_malformed_design_pointer_reports_design_malformed_and_skips_story_checks(
        self,
    ):
        _, rel_path, digest = self.write_design()
        cases = (
            f"design: {rel_path} {digest}\ndesign: {rel_path} {digest}",
            f"design: `{rel_path}` {digest}",
            f"design: {rel_path} deadbeef",
            f"design: {rel_path} {'g' * 64}",
            f"design: {rel_path}",
            f"design: {rel_path} {digest} extra",
        )
        for pointer in cases:
            with self.subTest(pointer=pointer):
                text = self.plan_with_pointer(
                    pointer,
                    acceptance="- A1. greet calls flag (S9)\n- A2. docstring is tidy",
                )
                parsed = plan.parse_plan(str(self.write_plan(text)))
                codes = self.codes(plan.validate_plan(parsed, str(self.repo)))
                self.assertIn("design_malformed", codes)
                self.assertNotIn("design_drift", codes)
                self.assertNotIn("unknown_story_reference", codes)
                self.assertNotIn("uncovered_story", codes)

    def test_design_pointer_path_checks_and_absent_design_skip_story_checks(self):
        _, _, digest = self.write_design()
        outside = Path(self.tmp.name) / "outside-design.md"
        outside.write_text(VALID_DESIGN, encoding="utf-8")
        (self.repo / "designs" / "escape.md").symlink_to(outside)

        for bad_path, expected_code in (
            ("/etc/hosts", "absolute_path"),
            ("../outside-design.md", "escaping_path"),
            ("designs/escape.md", "symlink_escape"),
            ("designs/absent.md", "missing_file"),
        ):
            with self.subTest(bad_path=bad_path):
                text = self.plan_with_pointer(
                    f"design: {bad_path} {digest}",
                    acceptance="- A1. greet calls flag (S9)\n- A2. docstring is tidy",
                )
                parsed = plan.parse_plan(str(self.write_plan(text)))
                codes = self.codes(plan.validate_plan(parsed, str(self.repo)))
                self.assertEqual(codes, [expected_code])

    def test_design_pointer_io_errors_skip_drift_and_story_checks(self):
        _, _, digest = self.write_design()
        (self.repo / "designs" / "invalid-utf8.md").write_bytes(b"\xff\xfe")

        for target in ("designs", "designs/invalid-utf8.md"):
            with self.subTest(target=target):
                text = self.plan_with_pointer(
                    f"design: {target} {digest}",
                    acceptance="- A1. greet calls flag (S9)\n- A2. docstring is tidy",
                )
                parsed = plan.parse_plan(str(self.write_plan(text)))
                diagnostics = plan.validate_plan(parsed, str(self.repo))
                self.assertEqual(self.codes(diagnostics), ["io_error"])

    def test_unknown_story_reference_is_reported(self):
        _, rel_path, digest = self.write_design()
        text = self.plan_with_pointer(
            f"design: {rel_path} {digest}",
            acceptance="- A1. greet calls flag over HTTPS2 (S1, S9)\n- A2. docstring is tidy (S2)",
        )
        parsed = plan.parse_plan(str(self.write_plan(text)))
        diagnostics = plan.validate_plan(parsed, str(self.repo))
        self.assertEqual(self.codes(diagnostics), ["unknown_story_reference"])
        self.assertIn("S9", diagnostics[0]["message"])
        self.assertNotIn("S2", diagnostics[0]["message"])

    def test_uncovered_story_is_reported_once_with_all_uncovered_ids(self):
        three_stories = VALID_DESIGN.replace(
            "2. As a maintainer, I want tidy docstrings, so that code stays readable.",
            "2. As a maintainer, I want tidy docstrings, so that code stays readable.\n"
            "3. As an operator, I want clear errors, so that failures diagnose fast.",
        )
        _, rel_path, digest = self.write_design(three_stories)
        text = self.plan_with_pointer(
            f"design: {rel_path} {digest}",
            acceptance="- A1. greet calls flag (S1)\n- A2. docstring is tidy",
        )
        parsed = plan.parse_plan(str(self.write_plan(text)))
        diagnostics = plan.validate_plan(parsed, str(self.repo))
        self.assertEqual(self.codes(diagnostics), ["uncovered_story"])
        self.assertIn("S2", diagnostics[0]["message"])
        self.assertIn("S3", diagnostics[0]["message"])

    def test_ready_command_unblocks_dag_downstream_while_sibling_runs(self):
        dag_plan = """# Diamond DAG

## Context

Work in `src/app.py`.

## Summary

| File | Change |
| --- | --- |
| `src/app.py` | Base change. |

## Steps

1. [ ] Fast branch — edit alpha.
   depends on: none
   acceptance: A1
   creates: src/alpha.py
   - Edit alpha.
   done when: alpha done
   test: none — manual review
2. [ ] Slow branch — edit beta.
   depends on: none
   acceptance: A1
   creates: src/beta.py
   - Edit beta.
   done when: beta done
   test: none — manual review
3. [ ] Downstream of fast — edit gamma.
   depends on: 1
   acceptance: A1
   creates: src/gamma.py
   - Edit gamma.
   done when: gamma done
   test: none — manual review
4. [ ] Shared with slow — also touches beta.
   depends on: 1
   acceptance: A1
   creates: src/beta.py
   - Edit beta again.
   done when: beta2 done
   test: none — manual review

## Acceptance

- A1. all branches complete

## Verification

- python3 -m unittest discover -s tests -v
"""
        plan_path = self.write_plan(dag_plan, name="dag.md")
        res_start = self.run_cli("ready", str(plan_path))
        self.assertEqual(res_start.returncode, 0, res_start.stdout + res_start.stderr)
        data_start = json.loads(res_start.stdout)
        self.assertEqual(data_start["ready_steps"], [1, 2])

        res_mid = self.run_cli("ready", str(plan_path), "--done", "1", "--running", "2")
        self.assertEqual(res_mid.returncode, 0, res_mid.stdout + res_mid.stderr)
        data_mid = json.loads(res_mid.stdout)
        self.assertEqual(data_mid["ready_steps"], [3])

        res_end = self.run_cli("ready", str(plan_path), "--done", "[1, 2, 3]")
        self.assertEqual(res_end.returncode, 0, res_end.stdout + res_end.stderr)
        data_end = json.loads(res_end.stdout)
        self.assertEqual(data_end["ready_steps"], [4])

    def test_ready_command_honors_durable_sets_over_ticks_and_unowned_runs(self):
        plan = """# Durable ready sets

## Context

Work in `src/app.py`.

## Summary

| File | Change |
| --- | --- |
| `src/app.py` | Base change. |

## Steps

1. [x] Ticked step — ticked but not durably done.
   depends on: none
   acceptance: A1
   creates: src/alpha.py
   - Edit alpha.
   done when: alpha done
   test: none — manual review
2. [ ] Unowned step — has no owned paths.
   depends on: none
   acceptance: A1
   - Coordinate configuration.
   done when: config reviewed
   test: none — manual review
3. [ ] Downstream of ticked — edit gamma.
   depends on: 1
   acceptance: A1
   creates: src/gamma.py
   - Edit gamma.
   done when: gamma done
   test: none — manual review
4. [ ] Blocked step — edit beta.
   depends on: none
   acceptance: A1
   creates: src/beta.py
   - Edit beta.
   done when: beta done
   test: none — manual review
5. [ ] Pending step — also edits beta.
   depends on: none
   acceptance: A1
   creates: src/beta.py
   - Edit beta again.
   done when: beta2 done
   test: none — manual review

## Acceptance

- A1. all steps complete

## Verification

- python3 -m unittest discover -s tests -v
"""
        plan_path = self.write_plan(plan, name="durable-ready.md")

        def ready(*flags):
            res = self.run_cli("ready", str(plan_path), *flags)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            return json.loads(res.stdout)["ready_steps"]

        self.assertEqual(ready("--done", "1", "--running", "2"), [])
        self.assertEqual(ready("--done", "2"), [1, 4])
        self.assertEqual(ready("--done", "2", "--exclude", "4"), [1, 5])


if __name__ == "__main__":
    unittest.main()
