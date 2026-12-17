import json
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import load_script_module


HOOK = Path(__file__).resolve().parents[1] / "scripts/edit-checks.py"
GATE = Path(__file__).resolve().parents[1] / "scripts/style-gate.py"
EXTENSIONS = (".go", ".php", ".js", ".jsx", ".ts", ".tsx", ".vue", ".py", ".sh")
TOOLS = (
    "gofmt",
    "goimports",
    "golangci-lint",
    "git",
    "php-cs-fixer",
    "prettier",
    "eslint",
    "ruff",
    "shfmt",
    "shellcheck",
)


class EditCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "commands.jsonl"
        self.environment = dict(
            os.environ,
            PATH=str(self.bin),
            CHECK_LOG=str(self.log),
            AGENTS_HOME=str(self.root / ".metrics-home"),
            AGENTS_METRICS_DIR=str(self.root / ".metrics"),
            AGENTS_METRICS_MODULE="",
        )
        for key in ("AGENTS_METRICS", "AGENTS_RUN_ID", "LOCAL_GUARDS_HOOK_FORMAT"):
            self.environment.pop(key, None)

    def load_hook(self):
        return load_script_module(HOOK, "edit_checks")

    def hook(self, patch_text, event="PreToolUse"):
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hook_event_name": event,
                    "tool_input": {"command": patch_text},
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def claude_hook(self, tool_input, event="PreToolUse"):
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hook_event_name": event,
                    "tool_name": "Edit",
                    "tool_input": tool_input,
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def antigravity_hook(
        self, tool_name, args, event="PreToolUse", flags=("--antigravity",)
    ):
        payload = {
            "cwd": str(self.root),
            "hookEventName": event,
            "toolCall": {"id": "toolu_01", "name": tool_name, "args": args},
        }
        return subprocess.run(
            [sys.executable, str(HOOK), *flags],
            input=json.dumps(payload),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def stub(self, name, status=0, cwd=None):
        path = self.bin / name
        path.write_text(
            f"#!{sys.executable}\nimport json,os,sys\n"
            + (f"assert os.getcwd() == {str(cwd)!r}\n" if cwd is not None else "")
            + "with open(os.environ['CHECK_LOG'], 'a') as log:\n"
            " log.write(json.dumps(sys.argv) + '\\n')\n"
            f"print('diagnostic from {name}')\nsys.exit({status})\n"
        )
        path.chmod(0o755)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_invalid_json_addition_is_denied_before_write(self):
        result = self.hook(
            '*** Begin Patch\n*** Add File: hooks.json\n+{"hooks":\n*** End Patch'
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        self.assertFalse((self.root / "hooks.json").exists())

    def test_toml_update_is_checked_against_current_content(self):
        (self.root / "config.toml").write_text('model = "old"\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-model = "old"\n+model = [\n*** End Patch'
        )
        self.assertEqual(
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        self.assertEqual((self.root / "config.toml").read_text(), 'model = "old"\n')

    def test_bare_blank_context_is_accepted(self):
        (self.root / "config.toml").write_text('enabled = true\n\nmodel = "old"\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n enabled = true\n\n-model = "old"\n+model = "new"\n*** End Patch'
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_bare_trailing_newline_context_is_accepted(self):
        (self.root / "config.toml").write_text('model = "old"\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-model = "old"\n+model = "new"\n\n*** End of File\n*** End Patch'
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_prefixed_trailing_newline_context_is_accepted(self):
        (self.root / "config.toml").write_text('model = "old"\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-model = "old"\n+model = "new"\n \n*** End Patch'
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_multiple_files_and_spaces_are_validated(self):
        (self.root / "old name.json").write_text('{}\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: old name.json\n*** Move to: settings new.json\n@@\n-{}\n+{"ok": true}\n*** End of File\n*** Add File: config.toml\n+model = "new"\n*** Delete File: missing.json\n*** End Patch'
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_invalid_moved_config_is_denied(self):
        (self.root / "old.json").write_text('{}\n')
        result = self.hook(
            '*** Begin Patch\n*** Update File: old.json\n*** Move to: hooks.json\n@@\n-{}\n+{bad}\n*** End Patch'
        )
        self.assertEqual(
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )

    def test_exact_context_is_preferred_to_earlier_whitespace_match(self):
        (self.root / "config.toml").write_text(
            'description = """\n  key = "one"\n"""\nkey = "one"\n'
        )
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-key = "one"\n+description = "two"\n*** End Patch'
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Edit checks:", decision["permissionDecisionReason"])
        self.assertIn("Cannot overwrite", decision["permissionDecisionReason"])

    def test_end_of_file_context_matches_tail(self):
        (self.root / "config.toml").write_text(
            'description = """\nkey = "one"\n"""\nkey = "one"\n'
        )
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-key = "one"\n+description = "two"\n*** End of File\n*** End Patch'
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Edit checks:", decision["permissionDecisionReason"])
        self.assertIn("Cannot overwrite", decision["permissionDecisionReason"])

    def test_missing_file_is_explicitly_denied(self):
        result = self.hook(
            '*** Begin Patch\n*** Update File: config.toml\n@@\n-missing = 1\n+missing = 2\n*** End Patch'
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Edit checks:", decision["permissionDecisionReason"])
        self.assertIn("config.toml", decision["permissionDecisionReason"])

    def test_nonstandard_json_constant_is_denied(self):
        result = self.hook(
            '*** Begin Patch\n*** Add File: hooks.json\n+{"bad": NaN}\n*** End Patch'
        )
        self.assertIn(
            "not valid JSON",
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"],
        )

    def test_deleted_file_is_not_linted(self):
        result = self.hook(
            '*** Begin Patch\n*** Delete File: deleted.py\n*** End Patch', "PostToolUse"
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_multiple_python_files_use_ruff_with_exact_paths(self):
        (self.root / ".git").mkdir()
        self.stub("ruff")
        (self.root / "one.py").write_text("x = 1\n")
        (self.root / "two words.py").write_text("x = 2\n")
        result = self.hook(
            '*** Begin Patch\n*** Update File: one.py\n@@\n-x=1\n+x = 1\n*** Add File: two words.py\n+x = 2\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            self.calls(),
            [
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(self.root / "one.py"),
                ],
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(self.root / "two words.py"),
                ],
            ],
        )

    def test_linter_failure_is_reported(self):
        (self.root / ".git").mkdir()
        self.stub("shellcheck", 1)
        (self.root / "script.sh").write_text("echo hello\n")
        result = self.hook(
            '*** Begin Patch\n*** Add File: script.sh\n+echo hello\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("shellcheck exited 1", result.stderr)
        self.assertIn("diagnostic from shellcheck", result.stderr)

    def test_absent_optional_tools_do_not_fail(self):
        (self.root / ".git").mkdir()
        (self.root / "script.py").write_text("x = 1\n")
        result = self.hook(
            '*** Begin Patch\n*** Add File: script.py\n+x = 1\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_unreadable_pyproject_does_not_fail_the_hook(self):
        if os.getuid() == 0:
            self.skipTest("chmod blocking does not apply when running as root")
        (self.root / ".git").mkdir()
        self.stub("ruff")
        pyproject = self.root / "pyproject.toml"
        pyproject.write_text("[tool.ruff]\n")
        pyproject.chmod(0o000)
        self.addCleanup(os.chmod, pyproject, 0o644)
        (self.root / "script.py").write_text("x = 1\n")
        result = self.hook(
            '*** Begin Patch\n*** Add File: script.py\n+x = 1\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.calls(),
            [
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(self.root / "script.py"),
                ]
            ],
        )

    def test_timeout_is_reported_through_hook_entrypoint(self):
        module = self.load_hook()
        (self.root / ".git").mkdir()
        self.stub("shellcheck")
        (self.root / "script.sh").write_text("echo hello\n")
        payload = json.dumps(
            {
                "cwd": str(self.root),
                "hook_event_name": "PostToolUse",
                "tool_input": {
                    "command": '*** Begin Patch\n*** Add File: script.sh\n+echo hello\n*** End Patch'
                },
            }
        )
        errors = io.StringIO()
        proc = Mock(pid=12345, returncode=-9)
        proc.communicate.side_effect = [
            subprocess.TimeoutExpired("shellcheck", 30),
            ("", ""),
        ]
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(sys, "stdin", io.StringIO(payload)),
            patch.object(sys, "stderr", errors),
            patch.object(module.subprocess, "Popen", return_value=proc) as popen,
            patch.object(module.os, "killpg", create=True) as kill_group,
        ):
            with self.assertRaises(SystemExit) as stopped:
                module.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("timed out", errors.getvalue())
        self.assertEqual(
            popen.call_args.kwargs["start_new_session"], os.name == "posix"
        )
        self.assertLessEqual(proc.communicate.call_args_list[0].kwargs["timeout"], 30)
        if os.name == "posix":
            kill_group.assert_called_with(12345, module.signal.SIGKILL)
        else:
            proc.kill.assert_called_once_with()

    def test_go_formatter_and_js_tools_receive_file_paths(self):
        (self.root / ".git").mkdir()
        self.stub("gofmt")
        self.stub("prettier")
        self.stub("eslint")
        (self.root / "main.go").write_text("package main\n")
        (self.root / "main.ts").write_text("const x = 1;\n")
        result = self.hook(
            '*** Begin Patch\n*** Add File: main.go\n+package main\n*** Add File: main.ts\n+const x = 1;\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            self.calls(),
            [
                [str(self.bin / "gofmt"), "-w", str(self.root / "main.go")],
                [str(self.bin / "prettier"), "--write", str(self.root / "main.ts")],
                [str(self.bin / "eslint"), str(self.root / "main.ts")],
            ],
        )

    def test_go_linter_checks_containing_package_from_its_directory(self):
        (self.root / ".git").mkdir()
        (self.root / ".golangci.yaml").write_text("version: 2\n")
        package = self.root / "nested"
        package.mkdir()
        (package / "main.go").write_text("package nested\n")
        (package / "sibling.go").write_text("package nested\n")
        self.stub("gofmt", cwd=self.root)
        self.stub("git", cwd=self.root)
        self.stub("golangci-lint", cwd=package)
        result = self.hook(
            '*** Begin Patch\n*** Update File: nested/main.go\n@@\n-package nested\n+package nested\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.calls(),
            [
                [str(self.bin / "gofmt"), "-w", str(package / "main.go")],
                [str(self.bin / "git"), "rev-parse", "--verify", "-q", "HEAD"],
                [
                    str(self.bin / "golangci-lint"),
                    "run",
                    "--new-from-rev",
                    "HEAD",
                    "./.",
                ],
            ],
        )

    def test_go_linter_skips_repository_without_head(self):
        (self.root / ".git").mkdir()
        (self.root / ".golangci.yml").write_text("version: 2\n")
        (self.root / "main.go").write_text("package main\n")
        self.stub("gofmt")
        self.stub("git", 1)
        self.stub("golangci-lint")
        result = self.hook(
            '*** Begin Patch\n*** Add File: main.go\n+package main\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.calls(),
            [
                [str(self.bin / "gofmt"), "-w", str(self.root / "main.go")],
                [str(self.bin / "git"), "rev-parse", "--verify", "-q", "HEAD"],
            ],
        )

    def test_go_linter_requires_a_config_file(self):
        (self.root / ".git").mkdir()
        (self.root / ".golangci.yml").mkdir()
        (self.root / "main.go").write_text("package main\n")
        self.stub("gofmt")
        self.stub("git")
        self.stub("golangci-lint")
        result = self.hook(
            '*** Begin Patch\n*** Add File: main.go\n+package main\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.calls(), [[str(self.bin / "gofmt"), "-w", str(self.root / "main.go")]]
        )

    def test_total_budget_stops_later_commands(self):
        module = self.load_hook()
        (self.root / ".git").mkdir()
        self.stub("prettier")
        self.stub("eslint")
        (self.root / "main.ts").write_text("const x = 1;\n")
        payload = json.dumps(
            {
                "cwd": str(self.root),
                "hook_event_name": "PostToolUse",
                "tool_input": {
                    "command": '*** Begin Patch\n*** Add File: main.ts\n+const x = 1;\n*** End Patch'
                },
            }
        )
        errors = io.StringIO()
        proc = Mock(pid=12345, returncode=0)
        proc.communicate.return_value = ("", "")
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch.object(sys, "stdin", io.StringIO(payload)),
            patch.object(sys, "stderr", errors),
            patch.object(module.time, "monotonic", side_effect=[0, 0, 91]),
            patch.object(module.subprocess, "Popen", return_value=proc) as popen,
            patch.object(module.os, "killpg", create=True),
        ):
            with self.assertRaises(SystemExit) as stopped:
                module.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("exceeded 90 seconds", errors.getvalue())
        self.assertEqual(popen.call_count, 1)

    def test_claude_edit_denied_when_result_is_invalid_json(self):
        path = self.root / "settings.json"
        path.write_text('{"a": 1}\n')
        result = self.claude_hook(
            {"file_path": str(path), "old_string": '"a": 1', "new_string": '"a": ['}
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(
            (result.returncode, decision["permissionDecision"]), (0, "deny")
        )
        self.assertEqual(path.read_text(), '{"a": 1}\n')

    def test_claude_write_denied_on_invalid_json_content(self):
        result = self.claude_hook(
            {"file_path": str(self.root / "hooks.json"), "content": '{"bad": NaN}'}
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(
            (result.returncode, decision["permissionDecision"]), (0, "deny")
        )
        self.assertIn("not valid JSON", decision["permissionDecisionReason"])

    def test_claude_edit_with_absent_anchor_is_accepted(self):
        path = self.root / "settings.json"
        path.write_text('{"a": 1}\n')
        result = self.claude_hook(
            {"file_path": str(path), "old_string": '"b": 2', "new_string": '"b": ['}
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_anchored_insertion_is_placed_after_anchor(self):
        module = self.load_hook()
        current = "line 1\nline 2\nline 3\n"
        block = ["@@ line 2", "+inserted", "@@"]
        result = module.apply_hunks(current, block)
        self.assertEqual(result, "line 1\nline 2\ninserted\nline 3\n")

    def test_claude_post_edit_lints_the_written_file(self):
        (self.root / ".git").mkdir()
        self.stub("ruff")
        path = self.root / "one.py"
        path.write_text("x = 1\n")
        result = self.claude_hook(
            {"file_path": str(path), "old_string": "x=1", "new_string": "x = 1"},
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            self.calls(),
            [
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(path),
                ]
            ],
        )

    def test_claude_post_linter_failure_is_reported(self):
        (self.root / ".git").mkdir()
        self.stub("shellcheck", 1)
        path = self.root / "script.sh"
        path.write_text("echo hello\n")
        result = self.claude_hook(
            {"file_path": str(path), "old_string": "echo", "new_string": "echo hello"},
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("shellcheck exited 1", result.stderr)
        self.assertIn("diagnostic from shellcheck", result.stderr)

    def test_antigravity_write_file_validates_json_and_toml(self):
        hooks_path = self.root / "hooks.json"
        denied = self.antigravity_hook(
            "write_file", {"Path": str(hooks_path), "Content": '{"bad": NaN}'}
        )
        self.assertEqual((denied.returncode, denied.stderr), (0, ""))
        self.assertEqual(json.loads(denied.stdout)["decision"], "deny")
        self.assertIn("not valid JSON", json.loads(denied.stdout)["reason"])
        self.assertFalse(hooks_path.exists())

        allowed = self.antigravity_hook(
            "write_file", {"Path": str(hooks_path), "Content": '{"ok": true}'}
        )
        self.assertEqual((allowed.returncode, allowed.stderr), (0, ""))
        self.assertEqual(json.loads(allowed.stdout), {"decision": "allow"})

        toml_denied = self.antigravity_hook(
            "write_file",
            {"Path": str(self.root / "config.toml"), "Content": "model = [\n"},
            flags=(),
        )
        self.assertEqual(toml_denied.returncode, 0)
        self.assertEqual(json.loads(toml_denied.stdout)["decision"], "deny")

    def test_antigravity_write_file_append_previews_existing_regular_file(self):
        settings = self.root / "settings.json"
        settings.write_text('{"a": 1}\n')
        denied = self.antigravity_hook(
            "write_file",
            {"Path": str(settings), "Content": ', "b": 2}', "Append": True},
        )
        self.assertEqual(json.loads(denied.stdout)["decision"], "deny")

        settings.write_text('{"a": 1')
        allowed = self.antigravity_hook(
            "write_file", {"Path": str(settings), "Content": '}\n', "Append": True}
        )
        self.assertEqual(json.loads(allowed.stdout), {"decision": "allow"})

        replaced = self.antigravity_hook(
            "write_file",
            {"Path": str(settings), "Content": '{"a": 2}\n', "Append": False},
        )
        self.assertEqual(json.loads(replaced.stdout), {"decision": "allow"})

        missing = self.root / "hooks.json"
        missing_denied = self.antigravity_hook(
            "write_file", {"Path": str(missing), "Content": "{bad}", "Append": True}
        )
        self.assertEqual(json.loads(missing_denied.stdout)["decision"], "deny")
        missing_allowed = self.antigravity_hook(
            "write_file", {"Path": str(missing), "Content": "{}", "Append": True}
        )
        self.assertEqual(json.loads(missing_allowed.stdout), {"decision": "allow"})

    def test_antigravity_edit_file_replaces_every_occurrence_and_skips_missing(self):
        config = self.root / "config.toml"
        config.write_text("a = 1\nb = 1\n")
        denied = self.antigravity_hook(
            "edit_file", {"Path": str(config), "Target": "= 1", "Replacement": "= ["}
        )
        self.assertEqual(json.loads(denied.stdout)["decision"], "deny")
        self.assertEqual(config.read_text(), "a = 1\nb = 1\n")

        allowed = self.antigravity_hook(
            "edit_file", {"Path": str(config), "Target": "= 1", "Replacement": "= 2"}
        )
        self.assertEqual(json.loads(allowed.stdout), {"decision": "allow"})

        absent = self.antigravity_hook(
            "edit_file",
            {"Path": str(config), "Target": "missing", "Replacement": "= ["},
        )
        self.assertEqual(json.loads(absent.stdout), {"decision": "allow"})

        missing = self.antigravity_hook(
            "edit_file",
            {"Path": str(self.root / "hooks.json"), "Target": "x", "Replacement": "["},
        )
        self.assertEqual(json.loads(missing.stdout), {"decision": "allow"})

    def test_antigravity_malformed_payload_emits_antigravity_deny(self):
        result = subprocess.run(
            [sys.executable, str(HOOK), "--antigravity"],
            input="{bad",
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_antigravity_non_object_payload_emits_antigravity_deny(self):
        for raw_payload in ("null", "[]", "123"):
            with self.subTest(payload=raw_payload):
                result = subprocess.run(
                    [sys.executable, str(HOOK), "--antigravity"],
                    input=raw_payload,
                    env=self.environment,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0)
                decision = json.loads(result.stdout)
                self.assertEqual(decision["decision"], "deny")
                self.assertIn("hook payload must be an object", decision["reason"])

    def test_antigravity_relative_path_resolves_against_payload_cwd(self):
        settings = self.root / "settings.json"
        settings.write_text('{"a": 1')
        edit_denied = self.antigravity_hook(
            "edit_file",
            {"Path": "settings.json", "Target": '"a": 1', "Replacement": '"a": ['},
        )
        self.assertEqual(edit_denied.returncode, 0)
        self.assertEqual(json.loads(edit_denied.stdout)["decision"], "deny")

        append_allowed = self.antigravity_hook(
            "write_file", {"Path": "settings.json", "Content": '}\n', "Append": True}
        )
        self.assertEqual(append_allowed.returncode, 0)
        self.assertEqual(json.loads(append_allowed.stdout), {"decision": "allow"})

        write_denied = self.antigravity_hook(
            "write_file", {"Path": "hooks.json", "Content": "{bad}"}
        )
        self.assertEqual(write_denied.returncode, 0)
        self.assertEqual(json.loads(write_denied.stdout)["decision"], "deny")

    def test_antigravity_invalid_tool_call_and_args_emit_deny(self):
        cases = (
            (
                "write_file",
                {
                    "Path": str(self.root / "hooks.json"),
                    "Content": "{}",
                    "Append": "true",
                },
            ),
            ("write_file", {"Path": str(self.root / "hooks.json")}),
            ("write_file", {"Content": "{}"}),
            ("edit_file", {"Path": str(self.root / "hooks.json"), "Target": "a"}),
            ("write_file", ["not", "a", "dict"]),
        )
        for tool_name, args in cases:
            with self.subTest(tool_name=tool_name, args=args):
                result = self.antigravity_hook(tool_name, args)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["decision"], "deny")

        non_dict_tool_call = subprocess.run(
            [sys.executable, str(HOOK), "--antigravity"],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hookEventName": "PreToolUse",
                    "toolCall": "bad",
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(non_dict_tool_call.returncode, 0)
        self.assertEqual(json.loads(non_dict_tool_call.stdout)["decision"], "deny")

    def test_antigravity_post_tool_use_emits_empty_object_and_exits_zero(self):
        (self.root / ".git").mkdir()
        self.stub("ruff")
        py_path = self.root / "one.py"
        py_path.write_text("x = 1\n")
        ok = self.antigravity_hook(
            "edit_file",
            {"Path": str(py_path), "Target": "x=1", "Replacement": "x = 1"},
            "PostToolUse",
        )
        self.assertEqual((ok.returncode, ok.stderr), (0, ""))
        self.assertEqual(json.loads(ok.stdout), {})
        self.assertEqual(
            self.calls(),
            [
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(py_path),
                ]
            ],
        )

        self.stub("shellcheck", 1)
        sh_path = self.root / "script.sh"
        sh_path.write_text("echo hello\n")
        diag = self.antigravity_hook(
            "write_file",
            {"Path": str(sh_path), "Content": "echo hello\n"},
            "PostToolUse",
        )
        self.assertEqual(diag.returncode, 0)
        self.assertEqual(json.loads(diag.stdout), {})
        self.assertIn("shellcheck exited 1", diag.stderr)
        self.assertIn("diagnostic from shellcheck", diag.stderr)

        long_tool = self.bin / "shellcheck"
        long_tool.write_text(
            f"#!{sys.executable}\nimport sys\nprint('x' * 15000)\nsys.exit(1)\n"
        )
        long_tool.chmod(0o755)
        truncated = self.antigravity_hook(
            "write_file",
            {"Path": str(sh_path), "Content": "echo hello\n"},
            "PostToolUse",
        )
        self.assertEqual(truncated.returncode, 0)
        self.assertEqual(json.loads(truncated.stdout), {})
        self.assertEqual(len(truncated.stderr.rstrip("\n")), 12000)

        bad_post = self.antigravity_hook(
            "unknown_tool", {"Path": str(sh_path)}, "PostToolUse"
        )
        self.assertEqual(bad_post.returncode, 0)
        self.assertEqual(json.loads(bad_post.stdout), {})
        self.assertIn("Edit checks:", bad_post.stderr)

    def test_post_tool_use_skips_linters_outside_git_tree(self):
        self.stub("ruff")
        (self.root / "scratch.py").write_text("x = 1\n")
        result = self.hook(
            "*** Begin Patch\n*** Add File: scratch.py\n+x = 1\n*** End Patch",
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertFalse(self.log.exists())

    def test_invalid_settings_outside_git_tree_is_denied_before_write(self):
        result = self.hook(
            '*** Begin Patch\n*** Add File: settings.json\n+{"bad":\n*** End Patch'
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        self.assertFalse((self.root / "settings.json").exists())

    def test_post_tool_use_validates_config_outside_git_tree(self):
        settings = self.root / "settings.json"
        settings.write_text('{"bad":\n')
        result = self.hook(
            '*** Begin Patch\n*** Add File: settings.json\n+{"bad":\n*** End Patch',
            "PostToolUse",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("settings.json", result.stderr)

    def test_non_utf8_binary_non_config_files_are_allowed(self):
        binary = self.root / "fixture.bin"
        binary.write_bytes(b"\xff\xfe\x00\x01binary")
        patch_result = self.hook(
            "*** Begin Patch\n*** Update File: fixture.bin\n@@\n-a\n+b\n*** End Patch"
        )
        self.assertEqual(
            (patch_result.returncode, patch_result.stdout, patch_result.stderr),
            (0, "", ""),
        )
        claude_result = self.claude_hook(
            {"file_path": str(binary), "old_string": "a", "new_string": "b"}
        )
        self.assertEqual(
            (claude_result.returncode, claude_result.stdout, claude_result.stderr),
            (0, "", ""),
        )
        ag_pre = self.antigravity_hook(
            "edit_file", {"Path": str(binary), "Target": "a", "Replacement": "b"}
        )
        self.assertEqual((ag_pre.returncode, ag_pre.stderr), (0, ""))
        self.assertEqual(json.loads(ag_pre.stdout), {"decision": "allow"})
        ag_post = self.antigravity_hook(
            "edit_file",
            {"Path": str(binary), "Target": "a", "Replacement": "b"},
            "PostToolUse",
        )
        self.assertEqual((ag_post.returncode, ag_post.stderr), (0, ""))
        self.assertEqual(json.loads(ag_post.stdout), {})

    def test_relative_and_parent_paths_resolve_for_claude_and_antigravity(self):
        (self.root / ".git").mkdir()
        (self.root / "agents").mkdir()
        (self.root / "nested").mkdir()
        self.stub("ruff")
        worker = self.root / "agents" / "worker.toml"
        worker.write_text('name = "worker"\n')
        claude_pre = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root / "nested"),
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Edit",
                    "tool_input": {
                        "file_path": "../agents/worker.toml",
                        "old_string": 'name = "worker"',
                        "new_string": 'name = [',
                    },
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        decision = json.loads(claude_pre.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Edit checks:", decision["permissionDecisionReason"])

        script = self.root / "nested" / "mod.py"
        script.write_text("x = 1\n")
        claude_post = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hook_event_name": "PostToolUse",
                    "tool_name": "Edit",
                    "tool_input": {
                        "file_path": "nested/../nested/mod.py",
                        "old_string": "x=1",
                        "new_string": "x = 1",
                    },
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(claude_post.returncode, 0)
        self.assertEqual(
            self.calls(),
            [
                [
                    str(self.bin / "ruff"),
                    "check",
                    "--output-format",
                    "concise",
                    str(script),
                ]
            ],
        )

        ag_pre = subprocess.run(
            [sys.executable, str(HOOK), "--antigravity"],
            input=json.dumps(
                {
                    "cwd": str(self.root / "nested"),
                    "hookEventName": "PreToolUse",
                    "toolCall": {
                        "id": "toolu_01",
                        "name": "write_file",
                        "args": {
                            "Path": "../agents/worker.toml",
                            "Content": "name = [\n",
                        },
                    },
                }
            ),
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(ag_pre.returncode, 0)
        self.assertEqual(json.loads(ag_pre.stdout)["decision"], "deny")

    def test_null_tool_input_is_denied_without_traceback(self):
        pre = self.claude_hook(None)
        self.assertEqual((pre.returncode, pre.stderr), (0, ""))
        decision = json.loads(pre.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn(
            "tool_input must be an object", decision["permissionDecisionReason"]
        )

        post = self.claude_hook(None, "PostToolUse")
        self.assertEqual(post.returncode, 2)
        self.assertIn("Edit checks: tool_input must be an object", post.stderr)

    def test_local_guards_hook_format_env_selects_antigravity_output(self):
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hookEventName": "PreToolUse",
                    "toolCall": {
                        "id": "toolu_01",
                        "name": "write_file",
                        "args": {"Path": "hooks.json", "Content": "{bad"},
                    },
                }
            ),
            env=dict(self.environment, LOCAL_GUARDS_HOOK_FORMAT="antigravity"),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

        forced_on_claude_shape = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {
                    "cwd": str(self.root),
                    "hook_event_name": "PreToolUse",
                    "tool_input": {"command": "*** Begin Patch\n*** End Patch"},
                }
            ),
            env=dict(self.environment, LOCAL_GUARDS_HOOK_FORMAT="antigravity"),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(
            (forced_on_claude_shape.returncode, forced_on_claude_shape.stderr), (0, "")
        )
        self.assertEqual(json.loads(forced_on_claude_shape.stdout)["decision"], "deny")

    def test_agents_toml_config_is_validated_and_claude_edit_supports_replace_all(self):
        agents = self.root / "agents"
        agents.mkdir()
        role = agents / "worker.toml"
        role.write_text('name = "worker"\n')
        invalid_role = self.claude_hook(
            {
                "file_path": str(role),
                "old_string": 'name = "worker"',
                "new_string": "name = [",
            }
        )
        self.assertEqual(
            json.loads(invalid_role.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        valid_role = self.claude_hook(
            {
                "file_path": str(role),
                "old_string": 'name = "worker"',
                "new_string": 'name = "worker-2"',
            }
        )
        self.assertEqual(
            (valid_role.returncode, valid_role.stdout, valid_role.stderr), (0, "", "")
        )

        settings = self.root / "settings.json"
        settings.write_text('{"a": "token", "b": "token"}\n')
        single = self.claude_hook(
            {
                "file_path": str(settings),
                "old_string": '"token"',
                "new_string": '"ok"',
                "replace_all": False,
            }
        )
        self.assertEqual((single.returncode, single.stdout, single.stderr), (0, "", ""))
        single_bad = self.claude_hook(
            {
                "file_path": str(settings),
                "old_string": '"token"',
                "new_string": '[',
                "replace_all": False,
            }
        )
        self.assertEqual(
            json.loads(single_bad.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        settings.write_text('{"a": "x", "b": "x"}\n')
        all_bad = self.claude_hook(
            {
                "file_path": str(settings),
                "old_string": '"b": "x"',
                "new_string": '"b": [',
                "replace_all": True,
            }
        )
        self.assertEqual(
            json.loads(all_bad.stdout)["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
        settings.write_text('{"a": 1, "b": 1}\n')
        replace_all_bad = self.claude_hook(
            {
                "file_path": str(settings),
                "old_string": ": 1",
                "new_string": ": [",
                "replace_all": True,
            }
        )
        self.assertEqual(
            json.loads(replace_all_bad.stdout)["hookSpecificOutput"][
                "permissionDecision"
            ],
            "deny",
        )

    def test_post_tool_use_discovers_node_modules_and_vendor_bin_executables(self):
        (self.root / ".git").mkdir()
        node_bin = self.root / "node_modules" / ".bin"
        vendor_bin = self.root / "vendor" / "bin"
        node_bin.mkdir(parents=True)
        vendor_bin.mkdir(parents=True)
        eslint = node_bin / "eslint"
        eslint.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "with open(os.environ['CHECK_LOG'], 'a') as log:\n"
            "    log.write(json.dumps(sys.argv) + '\\n')\n"
        )
        eslint.chmod(0o755)
        fixer = vendor_bin / "php-cs-fixer"
        fixer.write_text(eslint.read_text())
        fixer.chmod(0o755)
        non_exec = node_bin / "prettier"
        non_exec.write_text("#!/bin/sh\nexit 0\n")
        non_exec.chmod(0o644)

        ts_file = self.root / "app.ts"
        php_file = self.root / "app.php"
        ts_file.write_text("export {};\n")
        php_file.write_text("<?php\n")
        result = self.hook(
            "*** Begin Patch\n*** Add File: app.ts\n+export {};\n*** Add File: app.php\n+<?php\n*** End Patch",
            "PostToolUse",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.calls(),
            [
                [str(eslint), str(ts_file)],
                [str(fixer), "fix", "--quiet", str(php_file)],
            ],
        )


class SharedTableTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / ".git").mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in TOOLS:
            tool = self.bin / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)

    def test_shared_commands_match_the_gate_directly(self):
        gate = load_script_module(GATE, "code_flow_style_gate_direct")
        shared = load_script_module(HOOK, "edit_checks")
        self.assertEqual(shared.SUPPORTED_EXTENSIONS, frozenset(gate.TABLE))
        with patch.dict(os.environ, {"PATH": str(self.bin)}):
            for extension in EXTENSIONS:
                path = self.root / f"file{extension}"
                path.write_text("x\n")
                self.assertEqual(
                    list(shared.commands(path, self.root)),
                    list(gate.commands(path, self.root)),
                )

    def test_unrelated_extension_skips_command_discovery_without_style_gate(self):
        module = load_script_module(HOOK, "edit_checks_fast_path")
        readme = self.root / "notes.md"
        readme.write_text("# heading\n", encoding="utf-8")
        called = []

        def fail_if_called(_path, _root):
            called.append(True)
            return []

        module.commands = fail_if_called
        diagnostics = module.check_files({readme: readme.read_text(encoding="utf-8")})
        self.assertEqual(diagnostics, [])
        self.assertEqual(called, [])

        (self.root / ".style-gate.json").write_text('{"tools":{}}', encoding="utf-8")
        diagnostics = module.check_files({readme: readme.read_text(encoding="utf-8")})
        self.assertEqual(diagnostics, [])
        self.assertEqual(called, [True])

    def test_clean_post_tool_run_seeds_style_gate_cache(self):
        counter = self.root / "ruff-seed.log"
        ruff = self.bin / "ruff"
        ruff.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{counter}"\nexit 0\n')
        ruff.chmod(0o755)
        target = self.root / "mod.py"
        target.write_text("x = 1\n", encoding="utf-8")
        cache_dir = self.root / "gate-cache"

        payload = {
            "hookEventName": "PostToolUse",
            "cwd": str(self.root),
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": str(target),
                    "Content": "x = 1\n",
                    "Overwrite": True,
                },
            },
        }
        env = dict(
            os.environ,
            PATH=str(self.bin),
            AGENTS_STYLE_GATE_CACHE_DIR=str(cache_dir),
            AGENTS_METRICS="off",
        )
        proc = subprocess.run(
            [sys.executable, str(HOOK), "--antigravity"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first_count = len(counter.read_text(encoding="utf-8").splitlines())
        self.assertEqual(first_count, 1)
        self.assertTrue(list(cache_dir.glob("*.json")))

        gate_proc = subprocess.run(
            [
                sys.executable,
                str(GATE),
                "--repo",
                str(self.root),
                "--cache-dir",
                str(cache_dir),
                "mod.py",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(gate_proc.returncode, 0, gate_proc.stderr)
        self.assertEqual(
            len(counter.read_text(encoding="utf-8").splitlines()), first_count
        )
