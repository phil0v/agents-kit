import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions" / "local-guards.ts"


def find_strip_types_node():
    candidates = []
    which_node = shutil.which("node")
    if which_node:
        candidates.append(which_node)
    local_node = Path("/usr/local/bin/node")
    if local_node.is_file() and str(local_node) not in candidates:
        candidates.append(str(local_node))
    for candidate in candidates:
        probe = subprocess.run(
            [candidate, "--experimental-strip-types", "--input-type=module", "-e", ""],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if probe.returncode == 0:
            return candidate
    return None


NODE = find_strip_types_node()


@unittest.skipUnless(NODE is not None, "node --experimental-strip-types is required")
class PiExtensionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.environment = dict(
            os.environ,
            AGENTS_HOME=str(self.root / "agents-home"),
            AGENTS_METRICS="off",
            AGENTS_METRICS_MODULE="",
            GIT_AUTHOR_NAME="Test",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test",
            GIT_COMMITTER_EMAIL="test@example.com",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.environment.pop("AGENTS_RUN_ID", None)
        self.environment.pop("LOCAL_GUARDS_HOOK_FORMAT", None)

    def run_node(self, script, env=None, extension_path=EXTENSION):
        return subprocess.run(
            [NODE, "--experimental-strip-types", "--input-type=module", "-e", script],
            cwd=self.work,
            env=self.environment if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_register_guards_allows_reads_and_blocks_push_even_with_antigravity_env(
        self,
    ):
        env = dict(self.environment, LOCAL_GUARDS_HOOK_FORMAT="antigravity")
        script = f"""
import register from {json.dumps(EXTENSION.as_uri())};
let handler;
register({{ on(name, fn) {{ if (name === "tool_call") handler = fn; }} }});
const ctx = {{ cwd: {json.dumps(str(self.work))} }};
const nonBash = await handler({{ toolName: "read", input: {{ path: "x" }} }}, ctx);
const readGit = await handler({{ toolName: "bash", input: {{ command: "git status" }} }}, ctx);
const pushGit = await handler({{ toolName: "bash", input: {{ command: "git push origin main" }} }}, ctx);
console.log(JSON.stringify({{ nonBash: nonBash ?? null, readGit: readGit ?? null, pushGit }}));
"""
        result = self.run_node(script, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertIsNone(output["nonBash"])
        self.assertIsNone(output["readGit"])
        self.assertTrue(output["pushGit"]["block"])
        self.assertIn("local-guards", output["pushGit"]["reason"])

    def test_register_guards_runs_backup_ref_for_rewrites(self):
        for args in (
            ("init", "-q", "-b", "main"),
            ("add", "file"),
            ("commit", "-q", "-m", "Initial"),
            ("branch", "feature"),
        ):
            if args[0] == "add":
                (self.work / "file").write_text("initial\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(self.work), *args],
                env=self.environment,
                check=True,
                capture_output=True,
            )
        script = f"""
import register from {json.dumps(EXTENSION.as_uri())};
let handler;
register({{ on(name, fn) {{ if (name === "tool_call") handler = fn; }} }});
const ctx = {{ cwd: {json.dumps(str(self.work))} }};
const allowed = await handler({{ toolName: "bash", input: {{ command: "git merge feature" }} }}, ctx);
const denied = await handler({{ toolName: "bash", input: {{ command: "git -C /missing/pi-repo merge feature" }} }}, ctx);
console.log(JSON.stringify({{ allowed: allowed ?? null, denied }}));
"""
        result = self.run_node(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertIsNone(output["allowed"])
        self.assertTrue(output["denied"]["block"])
        refs = subprocess.check_output(
            [
                "git",
                "-C",
                str(self.work),
                "for-each-ref",
                "--format=%(refname)",
                "refs/backup",
            ],
            env=self.environment,
            text=True,
        ).splitlines()
        self.assertEqual(len(refs), 1)

    def test_epipe_timeout_and_malformed_stdout_fail_closed(self):
        plugin = self.root / "mock-plugin"
        (plugin / "extensions").mkdir(parents=True)
        (plugin / "scripts").mkdir(parents=True)
        copied = plugin / "extensions" / "local-guards.ts"
        shutil.copy2(EXTENSION, copied)

        (plugin / "scripts" / "policy-guard-early.py").write_text(
            "import json, sys\n"
            "print(json.dumps({'decision': 'deny', 'reason': 'early'}))\n"
            "sys.exit(0)\n"
        )
        (plugin / "scripts" / "policy-guard-slow.py").write_text(
            "import time\ntime.sleep(5)\n"
        )
        epipe_and_timeout = f"""
import {{ runGuard }} from {json.dumps(copied.as_uri())};
const bigPayload = {{ command: "x".repeat(1500000) }};
const early = await runGuard("policy-guard-early.py", bigPayload, {json.dumps(str(self.work))}, 5000);
const timedOut = await runGuard("policy-guard-slow.py", {{ command: "noop" }}, {json.dumps(str(self.work))}, 50);
console.log(JSON.stringify({{ early, timedOut }}));
"""
        result = self.run_node(epipe_and_timeout, extension_path=copied)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["early"]["code"], 0)
        self.assertIn("early", data["early"]["stdout"])
        self.assertTrue(data["timedOut"]["timedOut"])
        self.assertEqual(data["timedOut"]["code"], 1)

        for stdout_body, expected_word in (
            ("not-json\n", "malformed"),
            ("{}\n", "malformed"),
            ('{"decision":"unknown"}\n', "malformed"),
            (
                '{"hookSpecificOutput":{"permissionDecision":"deny","permissionDecisionReason":"claude"}}\n',
                "malformed",
            ),
            ("", "empty"),
        ):
            with self.subTest(stdout_body=stdout_body):
                (plugin / "scripts" / "policy-guard.py").write_text(
                    f"import sys\nsys.stdout.write({stdout_body!r})\n"
                )
                malformed = f"""
import register from {json.dumps(copied.as_uri())};
let handler;
register({{ on(name, fn) {{ if (name === "tool_call") handler = fn; }} }});
const res = await handler({{ toolName: "bash", input: {{ command: "git status" }} }}, {{ cwd: {json.dumps(str(self.work))} }});
console.log(JSON.stringify(res ?? null));
"""
                checked = self.run_node(malformed, extension_path=copied)
                self.assertEqual(checked.returncode, 0, checked.stderr)
                decision = json.loads(checked.stdout)
                self.assertTrue(decision["block"])
                self.assertIn(expected_word, decision["reason"])

    def test_pi_fallback_paths_emit_valid_decision_json(self):
        tools = self.root / "minimal-tools"
        tools.mkdir()
        (tools / "git").symlink_to(shutil.which("git"))
        (tools / "python3").symlink_to(sys.executable)
        minimal_env = dict(self.environment, PATH=str(tools))
        script_path = ROOT / "scripts" / "policy-guard.py"

        for command in ("git push origin main", "git merge feature"):
            denied = subprocess.run(
                [sys.executable, str(script_path), "--pi"],
                cwd=self.work,
                env=minimal_env,
                input=json.dumps(
                    {
                        "cwd": str(self.work),
                        "toolName": "bash",
                        "input": {"command": command},
                    }
                ),
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(denied.returncode, 0, denied.stderr)
            self.assertEqual(json.loads(denied.stdout)["decision"], "deny")

        allowed = subprocess.run(
            [sys.executable, str(script_path), "--pi"],
            cwd=self.work,
            env=minimal_env,
            input=json.dumps(
                {
                    "cwd": str(self.work),
                    "toolName": "bash",
                    "input": {"command": "ls -la"},
                }
            ),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(json.loads(allowed.stdout), {"decision": "allow"})

        invalid = subprocess.run(
            [sys.executable, str(script_path), "--pi"],
            cwd=self.work,
            env=self.environment,
            input="{bad json",
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(invalid.returncode, 0, invalid.stderr)
        self.assertEqual(json.loads(invalid.stdout)["decision"], "deny")

    def test_register_guards_blocks_secret_write_and_destructive_rm(self):
        fake_key = "AKIA" + "IOSFODNN7EXAMPLE"
        script = f"""
import register from {json.dumps(EXTENSION.as_uri())};
let handler;
register({{ on(name, fn) {{ if (name === "tool_call") handler = fn; }} }});
const ctx = {{ cwd: {json.dumps(str(self.work))} }};
const rmRoot = await handler({{ toolName: "bash", input: {{ command: "rm -rf /" }} }}, ctx);
const rmSafe = await handler({{ toolName: "bash", input: {{ command: "rm -rf ./dist" }} }}, ctx);
const secretWrite = await handler({{ toolName: "write", input: {{ path: "cfg.env", content: "KEY={fake_key}" }} }}, ctx);
const safeWrite = await handler({{ toolName: "write", input: {{ path: "README.md", content: "hello" }} }}, ctx);
console.log(JSON.stringify({{ rmRoot, rmSafe: rmSafe ?? null, secretWrite, safeWrite: safeWrite ?? null }}));
"""
        result = self.run_node(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["rmRoot"]["block"])
        self.assertIsNone(output["rmSafe"])
        self.assertTrue(output["secretWrite"]["block"])
        self.assertNotIn(fake_key, output["secretWrite"]["reason"])
        self.assertIsNone(output["safeWrite"])
