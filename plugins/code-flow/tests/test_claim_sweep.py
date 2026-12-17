import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "spec-new"
    / "scripts"
    / "claim-sweep.py"
)
SERVICE_PHP = """<?php
final class Service
{
    public function __construct()
    {
        $this->a = new Foo();
        $this->b = new Foo();
    }
}
"""
OTHER_PHP = """<?php
final class Other
{
    public function make() { return new Foo(); }
}
"""
CONTROLLER_PHP = """<?php
final class C
{
    #[Route]
    public function index() {}
}
"""
ATTR_PHP = "<?php\nfinal class Attr\n{\n}\n"
DESIGN_MD = """# Sample

Factories of `new Foo(`: `src/Service.php:6`, `src/Service.php:7`, `src/Other.php:4`.

The controller uses `#[Route]` (`src/Controller.php:4`) and `vendor/pkg/Attr.php:2` "final class Attr".

A range `src/Service.php:4-7` covers the constructor.
"""
CLEAN_SUMMARY = {"confirmed": 8, "unconfirmed": 0}
TASKS_MD = (
    "## 1. Work\n\n"
    "- [x] 1.1 Wire `src/New.php:12` into `src/Service.php`.\n"
    "- [ ] 1.2 Create `src/New.php`.\n"
    "- [ ] 1.3 See `<timestamp>` and `docs/<name>.md`.\n"
)
CREATE_THEN_USE_TASKS_MD = (
    "## 1. Work\n\n"
    "- [ ] 1.1 Create `src/New.php`.\n"
    "- [x] 1.2 Wire `src/New.php` into `src/Service.php`.\n"
)
SPEC_MD = (
    "# cap\n\n"
    "#### Scenario: anchored\n"
    "- **WHEN** x\n"
    "- **THEN** `src/Service.php` holds\n\n"
    "#### Scenario: bare\n"
    "- **WHEN** x\n"
    "- **THEN** the system works\n"
)


class ClaimSweepTests(unittest.TestCase):
    def claim(self, claims, **fields):
        matches = [
            entry for entry in claims if all(entry[k] == v for k, v in fields.items())
        ]
        self.assertEqual(
            len(matches),
            1,
            f"expected exactly one claim with {fields}, found {len(matches)}: {claims}",
        )
        return matches[0]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.change = self.repo / "openspec" / "changes" / "sample"
        self.write("src/Service.php", SERVICE_PHP)
        self.write("src/Other.php", OTHER_PHP)
        self.write("src/Controller.php", CONTROLLER_PHP)
        self.write("vendor/pkg/Attr.php", ATTR_PHP)
        self.write("openspec/changes/sample/design.md", DESIGN_MD)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, timeout=20)
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True, timeout=20)

    def write(self, relpath, text):
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def design(self, text):
        self.write("openspec/changes/sample/design.md", text)

    def sweep(self, *extra, report=None):
        args = [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(self.repo),
            "--change",
            str(self.change),
            *extra,
        ]
        if report is not None:
            args.extend(["--report", str(report)])
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL
        )
        document = json.loads(result.stdout) if result.stdout.strip() else None
        return result, document

    def unconfirmed(self, document):
        return [
            entry for entry in document["claims"] if entry["status"] == "unconfirmed"
        ]

    def test_clean_change_exits_zero_and_writes_matching_report(self):
        report_path = self.base / "out" / "report.json"
        report_path.parent.mkdir()
        result, document = self.sweep(report=report_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(document["summary"], CLEAN_SUMMARY)
        written = json.loads(report_path.read_text())
        self.assertEqual(written, document)
        self.assertEqual(
            document["argv"],
            [
                "--repo",
                str(self.repo),
                "--change",
                str(self.change),
                "--report",
                str(report_path),
            ],
        )
        self.assertEqual(document["repo"], str(self.repo))
        self.assertEqual(document["change"], str(self.change))
        self.assertEqual(
            self.claim(document["claims"], family="attribute")["status"], "confirmed"
        )
        inventory = self.claim(document["claims"], family="inventory")
        self.assertEqual(inventory["status"], "confirmed")
        self.assertEqual(inventory["detail"], "")
        self.assertEqual(
            inventory["anchor"], "src/Other.php:4, src/Service.php:6, src/Service.php:7"
        )
        self.assertEqual(inventory["artifact"], "design.md")
        self.assertEqual(inventory["line"], 3)

    def test_unconfirmed_anchor_names_its_error(self):
        cases = (
            (
                "`src/Other.php:4`",
                "`src/Other.php:40`",
                "src/Other.php:40",
                "line out of range",
            ),
            (
                "`src/Service.php:4-7`",
                "`src/Service.php:4-70`",
                "src/Service.php:4-70",
                "line out of range",
            ),
            (
                "`src/Other.php:4`",
                "`src/Missing.php:4`",
                "src/Missing.php:4",
                "anchor path not found",
            ),
            (
                "\"final class Attr\"",
                "\"absent words\"",
                "vendor/pkg/Attr.php:2",
                "snippet not on cited line",
            ),
        )
        for old, new, anchor, detail in cases:
            with self.subTest(anchor=anchor):
                self.design(DESIGN_MD.replace(old, new))
                result, document = self.sweep()
                self.assertEqual(result.returncode, 1, result.stderr)
                found = self.claim(
                    self.unconfirmed(document), family="anchor", anchor=anchor
                )
                self.assertEqual(found["detail"], detail)
                self.assertEqual(found["artifact"], "design.md")
                self.assertEqual(
                    document["summary"]["unconfirmed"], len(self.unconfirmed(document))
                )

    def test_inventory_mismatch_lists_the_unnamed_occurrence(self):
        self.design(DESIGN_MD.replace(", `src/Other.php:4`", ""))
        result, document = self.sweep()
        self.assertEqual(result.returncode, 1, result.stderr)
        inventory = self.claim(self.unconfirmed(document), family="inventory")
        self.assertEqual(
            inventory["detail"],
            "inventory mismatch: new Foo( — 2 anchor(s), 3 occurrence(s); unnamed: src/Other.php:4",
        )
        self.assertEqual(inventory["anchor"], "src/Service.php:6, src/Service.php:7")

    def test_inventory_anchor_on_a_non_occurrence_line_names_it(self):
        self.design(DESIGN_MD.replace("`src/Service.php:6`", "`src/Service.php:5`"))
        result, document = self.sweep()
        self.assertEqual(result.returncode, 1, result.stderr)
        inventory = self.claim(self.unconfirmed(document), family="inventory")
        self.assertEqual(
            inventory["detail"],
            "inventory mismatch: new Foo( — 3 anchor(s), 3 occurrence(s); "
            "unnamed: src/Service.php:6; "
            "anchor not an occurrence: src/Service.php:5",
        )
        self.assertEqual(inventory["anchor"], "src/Other.php:4, src/Service.php:7")

    def test_inventory_token_without_anchor_does_not_fire(self):
        self.design("A helper `new Bar(` is never instantiated directly.\n" + DESIGN_MD)
        result, document = self.sweep()
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [
            entry["anchor"]
            for entry in document["claims"]
            if entry["family"] == "inventory"
        ]
        self.assertEqual(
            names, ["src/Other.php:4, src/Service.php:6, src/Service.php:7"]
        )

    def test_attribute_line_without_anchor_is_unconfirmed(self):
        self.design(
            DESIGN_MD.replace(" (`src/Controller.php:4`)", "").replace(
                ' and `vendor/pkg/Attr.php:2` "final class Attr"', ""
            )
        )
        result, document = self.sweep()
        self.assertEqual(result.returncode, 1, result.stderr)
        found = self.claim(self.unconfirmed(document), family="attribute")
        self.assertEqual(found["detail"], "attribute claim without confirming anchor")
        self.assertEqual(found["line"], 5)
        self.assertEqual(found["anchor"], "")
        self.assertEqual(found["artifact"], "design.md")

    def test_extra_root_resolves_anchors_outside_the_repository(self):
        vendor = self.base / "vendor"
        (vendor / "pkg").mkdir(parents=True)
        (vendor / "pkg" / "Attr.php").write_text(ATTR_PHP)
        self.design(DESIGN_MD.replace("vendor/pkg/Attr.php:2", "pkg/Attr.php:2"))
        result, document = self.sweep()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.claim(self.unconfirmed(document), anchor="pkg/Attr.php:2")["detail"],
            "anchor path not found",
        )
        result, document = self.sweep("--root", str(vendor))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.claim(document["claims"], anchor="pkg/Attr.php:2")["status"],
            "confirmed",
        )

    def tasks(self, text):
        self.write("openspec/changes/sample/tasks.md", text)

    def spec(self, text=SPEC_MD):
        self.write("openspec/changes/sample/specs/cap/spec.md", text)

    def task_order_claims(self, document):
        return [
            entry for entry in document["claims"] if entry["family"] == "task-order"
        ]

    def test_task_order_flags_use_before_the_introducing_task(self):
        cases = (
            ("verb", TASKS_MD),
            (
                "new marker",
                TASKS_MD.replace(
                    "Create `src/New.php`.",
                    "Register `src/New.php` (new) as a service.",
                ),
            ),
        )
        for name, text in cases:
            with self.subTest(name=name):
                self.tasks(text)
                result, document = self.sweep()
                self.assertEqual(result.returncode, 1, result.stderr)
                found = self.claim(
                    self.task_order_claims(document), status="unconfirmed"
                )
                self.assertEqual(
                    found["detail"],
                    "task 1.1 references src/New.php before task 1.2 introduces it",
                )
                self.assertEqual(found["anchor"], "src/New.php")
                self.assertEqual(found["artifact"], "tasks.md")
                self.assertEqual(found["line"], 3)

    def test_task_order_clean_without_a_use_before_introduction(self):
        cases = (
            ("create then use", CREATE_THEN_USE_TASKS_MD),
            (
                "no introducing task",
                "- [ ] 1.1 Wire `src/Ghost.php`.\n- [ ] 1.2 Update `src/Ghost.php`.\n",
            ),
            (
                "non-path tokens",
                "- [ ] 1.1 Pass `--force` and `enabled` to `true`.\n"
                "- [ ] 1.2 Add `--force` and `enabled` and `true` to `src/Service.php`.\n",
            ),
            (
                "dotted identifier",
                "- [ ] 1.1 Serialize the payload with `json.dumps`.\n"
                "- [ ] 1.2 Add `json.dumps` to `src/Service.php`.\n",
            ),
            (
                "url token",
                "- [ ] 1.1 Point `https://example.com/hook.json` at `src/Service.php`.\n"
                "- [ ] 1.2 Add `https://example.com/hook.json` to config.\n",
            ),
        )
        for name, text in cases:
            with self.subTest(name=name):
                self.tasks(text)
                result, document = self.sweep()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.task_order_claims(document), [])

    def test_host_port_and_time_tokens_are_not_anchors(self):
        self.design(
            DESIGN_MD + "\nRun `localhost:8080` on `postgres:16` at `12:30`, "
            "connect to `db.example.com:5432` and `api.internal.svc:8443`, "
            "cache in `redis://cache:6379` behind `http://localhost:8080`.\n"
        )
        result, document = self.sweep()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(document["summary"], CLEAN_SUMMARY)

    def test_existing_file_with_unlisted_extension_is_an_anchor(self):
        self.write("NOTES.adoc", "one\n")
        self.design(DESIGN_MD + "\nSee `NOTES.adoc:9`.\n")
        result, document = self.sweep()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.claim(document["claims"], anchor="NOTES.adoc:9")["detail"],
            "line out of range",
        )

    def test_inventory_ignores_other_openspec_changes(self):
        self.write(
            "openspec/changes/other/design.md",
            "Each call of `new Foo(` builds one instance: new Foo();\n",
        )
        self.write(
            "openspec/changes/archive/old/proposal.md", "Replace new Foo() calls.\n"
        )
        result, document = self.sweep()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.claim(document["claims"], family="inventory")["status"], "confirmed"
        )

    def test_report_fingerprints_each_artifact(self):
        self.tasks(TASKS_MD)
        self.spec()
        result, document = self.sweep()
        expected = {
            relpath: hashlib.sha256((self.change / relpath).read_bytes()).hexdigest()
            for relpath in ("design.md", "tasks.md", "specs/cap/spec.md")
        }
        self.assertEqual(document["artifact_sha256"], expected)

    def test_fixture_without_then_anchor_is_unconfirmed_with_flag(self):
        self.spec()
        result, document = self.sweep("--check-fixtures")
        self.assertEqual(result.returncode, 1, result.stderr)
        found = self.claim(self.unconfirmed(document), family="fixture")
        self.assertEqual(
            found["detail"], "scenario bare has no assertion anchor in THEN"
        )
        self.assertEqual(found["anchor"], "bare")
        self.assertEqual(found["artifact"], os.path.join("specs", "cap", "spec.md"))
        self.assertEqual(found["line"], 7)
        self.assertEqual(
            self.claim(document["claims"], family="fixture", anchor="anchored")[
                "status"
            ],
            "confirmed",
        )

    def test_fixture_family_does_not_fire_by_default(self):
        self.spec()
        result, document = self.sweep()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(document["summary"], CLEAN_SUMMARY)
        self.assertEqual(
            [entry for entry in document["claims"] if entry["family"] == "fixture"],
            [],
        )

    def test_report_carries_task_order_and_fixture_families(self):
        self.tasks(TASKS_MD)
        self.spec()
        report_path = self.base / "report.json"
        result, document = self.sweep("--check-fixtures", report=report_path)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            sorted({entry["family"] for entry in document["claims"]}),
            ["anchor", "attribute", "fixture", "inventory", "task-order"],
        )
        written = json.loads(report_path.read_text())
        self.assertEqual(written, document)
        self.assertEqual(
            document["summary"]["unconfirmed"], len(self.unconfirmed(document))
        )

    def test_report_path_inside_a_sweep_tree_is_rejected(self):
        vendor = self.base / "vendor"
        vendor.mkdir()
        cases = (
            ((), self.repo / ".claim-sweep.json"),
            ((), self.change / "claim-sweep.json"),
            (("--root", str(vendor)), vendor / "report.json"),
        )
        for extra, report in cases:
            with self.subTest(report=str(report)):
                result, document = self.sweep(*extra, report=report)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIsNone(document)
                self.assertIn("inside", result.stderr)
                self.assertIn(str(report), result.stderr)
                self.assertFalse(report.exists())

    def test_usage_error_exits_two(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo",
                str(self.base / "nope"),
                "--change",
                str(self.change),
            ],
            capture_output=True,
            text=True,
            timeout=40,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a directory", result.stderr)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo)],
            capture_output=True,
            text=True,
            timeout=40,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--change", result.stderr)


if __name__ == "__main__":
    unittest.main()
