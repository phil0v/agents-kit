import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
RECORDER = (
    Path(__file__).resolve().parents[2] / "usage-metrics" / "scripts" / "metrics.py"
)
EVENT_FIELDS = {"ts", "run", "plugin", "event", "status", "seconds", "outcome"}


class HookMetricsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.plugin = self.root / "plugin"
        shutil.copytree(ROOT / "scripts", self.plugin / "scripts")
        self.work = self.root / "work"
        self.work.mkdir()
        self.home = self.root / "agents-home"
        self.home.mkdir()
        self.metrics_dir = self.root / "metrics"
        self.module = self.root / "module"
        self.module.mkdir()
        self.environment = dict(
            os.environ,
            AGENTS_HOME=str(self.home),
            AGENTS_METRICS_DIR=str(self.metrics_dir),
            AGENTS_METRICS_MODULE="",
            GIT_AUTHOR_NAME="Test",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test",
            GIT_COMMITTER_EMAIL="test@example.com",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.environment.pop("AGENTS_METRICS", None)
        self.environment.pop("AGENTS_RUN_ID", None)
        self.environment.pop("LOCAL_GUARDS_HOOK_FORMAT", None)

    def run_policy_hook(self, command, scripts=None, raw_input=None, **overrides):
        payload = (
            raw_input
            if raw_input is not None
            else json.dumps(
                {
                    "cwd": str(self.work),
                    "hook_event_name": "PreToolUse",
                    "tool_input": {"command": command},
                }
            )
        )
        return subprocess.run(
            [
                sys.executable,
                str((scripts or self.plugin / "scripts") / "policy-guard.py"),
            ],
            input=payload,
            env=dict(self.environment, **overrides),
            text=True,
            capture_output=True,
            timeout=10,
        )

    def stub_recorder(self, name):
        log = self.module / f"{name}.log"
        stub = self.module / f"{name}.py"
        stub.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "if __name__ == '__main__':\n"
            f"    with open({str(log)!r}, 'a') as log_file:\n"
            "        log_file.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "def record(*arguments, **options):\n"
            f"    with open({str(log)!r}, 'a') as log_file:\n"
            "        log_file.write(json.dumps({'args': list(arguments), 'kwargs': options}) + '\\n')\n"
        )
        return str(stub)

    def install_cache_layout(self):
        scripts = self.root / "cache" / "phil0v" / "local-guards" / "0.4.0" / "scripts"
        shutil.copytree(ROOT / "scripts", scripts)
        return scripts

    def install_cache_recorder(self, version, source=RECORDER):
        target = (
            self.root
            / "cache"
            / "phil0v"
            / "usage-metrics"
            / version
            / "scripts"
            / "metrics.py"
        )
        target.parent.mkdir(parents=True)
        shutil.copy(source, target)
        return target

    def install_clone_layout(self):
        clone = self.root / "clone"
        scripts = clone / "plugins" / "local-guards" / "scripts"
        shutil.copytree(ROOT / "scripts", scripts)
        return scripts

    def install_home_recorder(self):
        target = self.home / "plugins" / "usage-metrics" / "scripts" / "metrics.py"
        target.parent.mkdir(parents=True)
        shutil.copy(RECORDER, target)

    def stub_calls(self, name):
        log = self.module / f"{name}.log"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def metrics_files(self, directory=None):
        target = directory or self.metrics_dir
        if not target.is_dir():
            return []
        return sorted(target.glob("usage-*.jsonl"))

    def metrics_text(self, directory=None):
        return "".join(path.read_text() for path in self.metrics_files(directory))

    def events(self, directory=None):
        lines = self.metrics_text(directory).splitlines()
        return [json.loads(line) for line in lines]

    def deny_decision(self, result):
        return json.loads(result.stdout)["hookSpecificOutput"]

    def init_repository(self):
        for arguments in (
            ("init", "-q", "-b", "main"),
            ("add", "file"),
            ("commit", "-q", "-m", "Initial"),
            ("branch", "feature"),
        ):
            if arguments[0] == "add":
                (self.work / "file").write_text("initial\n")
            subprocess.run(
                ["git", "-C", str(self.work), *arguments],
                env=self.environment,
                check=True,
                capture_output=True,
            )

    def assert_recorder_event(self, call, event, status, outcome):
        args = call["args"]
        kwargs = call["kwargs"]
        self.assertEqual(args[:3], ["local-guards", event, status])
        self.assertIsInstance(args[3], float)
        self.assertGreaterEqual(args[3], 0.0)
        self.assertEqual(kwargs, {"outcome": outcome})

    def run_cache_checks(self, scripts):
        denied = self.run_policy_hook("git push origin main", scripts=scripts)
        self.assertEqual((denied.returncode, denied.stderr), (0, ""))
        self.assertEqual(self.deny_decision(denied)["permissionDecision"], "deny")

    @unittest.skipUnless(
        RECORDER.is_file(), "usage-metrics package is not installed alongside"
    )
    def test_cache_layout_resolves_versioned_sibling_recorder(self):
        self.install_cache_recorder("0.2.0")
        self.run_cache_checks(self.install_cache_layout())
        events = self.events()
        self.assertEqual([event["event"] for event in events], ["policy-guard"])
        for event in events:
            self.assert_jsonl_event(event, "policy-guard", "ok", "deny")
        self.assertNotIn(str(self.root), self.metrics_text())

    def test_cache_layout_prefers_the_highest_numeric_version(self):
        versions = ("0.2.0", "0.10.0", "0.9.0", "preview")
        for version in versions:
            self.install_cache_recorder(version, self.stub_recorder(version))
        self.run_cache_checks(self.install_cache_layout())
        self.assertEqual(
            [version for version in versions if self.stub_calls(version)], ["0.10.0"]
        )
        calls = self.stub_calls("0.10.0")
        self.assertEqual(len(calls), 1)
        self.assert_recorder_event(calls[0], "policy-guard", "ok", "deny")
        self.assertEqual(self.events(), [])

    @unittest.skipUnless(
        RECORDER.is_file(), "usage-metrics package is not installed alongside"
    )
    def test_clone_layout_prefers_the_unversioned_sibling(self):
        clone = self.root / "clone"
        self.install_clone_layout()
        sibling = clone / "plugins" / "usage-metrics" / "scripts" / "metrics.py"
        sibling.parent.mkdir(parents=True)
        shutil.copy(RECORDER, sibling)
        cached = clone / "usage-metrics" / "9.9.9" / "scripts" / "metrics.py"
        cached.parent.mkdir(parents=True)
        shutil.copy(self.stub_recorder("cached"), cached)
        self.run_cache_checks(clone / "plugins" / "local-guards" / "scripts")
        events = self.events()
        self.assertEqual([event["event"] for event in events], ["policy-guard"])
        for event in events:
            self.assert_jsonl_event(event, "policy-guard", "ok", "deny")
        self.assertEqual(self.stub_calls("cached"), [])

    def assert_jsonl_event(self, event, name, status, outcome):
        self.assertEqual(set(event), EVENT_FIELDS)
        self.assertEqual(
            (event["plugin"], event["event"], event["status"], event["outcome"]),
            ("local-guards", name, status, outcome),
        )
        self.assertRegex(event["ts"], r"^\d{4}-\d{2}-\d{2}T")
        self.assertRegex(event["run"], r"^[0-9a-f]{32}$")
        self.assertIsInstance(event["seconds"], float)
        self.assertGreaterEqual(event["seconds"], 0.0)

    def assert_no_recording_side_effects(self):
        self.assertEqual(self.events(), [])
        self.assertFalse(self.metrics_dir.exists())
        self.assertEqual(self.stub_calls("stub"), [])

    def test_policy_guard_deny_outcome_records_one_ok_event(self):
        for label, command in (
            ("push", "git push origin main"),
            ("missing_repo", "git -C /missing/hook-metrics-repository merge feature"),
        ):
            with self.subTest(case=label):
                result = self.run_policy_hook(
                    command,
                    AGENTS_METRICS_MODULE=self.stub_recorder(label),
                )
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(
                    self.deny_decision(result)["permissionDecision"], "deny"
                )
                calls = self.stub_calls(label)
                self.assertEqual(len(calls), 1)
                self.assert_recorder_event(calls[0], "policy-guard", "ok", "deny")

    def test_policy_guard_completed_backup_and_allow_record_ok_events(self):
        self.init_repository()
        for label, command in (
            ("backup", "git merge feature"),
            ("allow", "git status"),
        ):
            with self.subTest(case=label):
                result = self.run_policy_hook(
                    command,
                    AGENTS_METRICS_MODULE=self.stub_recorder(label),
                )
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr), (0, "", "")
                )
                calls = self.stub_calls(label)
                self.assertEqual(len(calls), 1)
                self.assert_recorder_event(calls[0], "policy-guard", "ok", "allow")

    def test_malformed_payload_or_policy_records_fail_event(self):
        invalid_json = self.run_policy_hook(
            None,
            raw_input="{not valid json",
            AGENTS_METRICS_MODULE=self.stub_recorder("badjson"),
        )
        self.assertEqual((invalid_json.returncode, invalid_json.stderr), (0, ""))
        self.assertEqual(self.deny_decision(invalid_json)["permissionDecision"], "deny")
        calls = self.stub_calls("badjson")
        self.assertEqual(len(calls), 1)
        self.assert_recorder_event(calls[0], "policy-guard", "fail", "deny")

        (self.work / ".agents-guards.toml").write_text("bad = [toml\n")
        invalid_toml = self.run_policy_hook(
            "git status",
            AGENTS_METRICS_MODULE=self.stub_recorder("badtoml"),
        )
        self.assertEqual((invalid_toml.returncode, invalid_toml.stderr), (0, ""))
        self.assertEqual(self.deny_decision(invalid_toml)["permissionDecision"], "deny")
        toml_calls = self.stub_calls("badtoml")
        self.assertEqual(len(toml_calls), 1)
        self.assert_recorder_event(toml_calls[0], "policy-guard", "fail", "deny")

    @unittest.skipUnless(
        RECORDER.is_file(), "usage-metrics package is not installed alongside"
    )
    def test_adjacent_sibling_recorder_is_resolved(self):
        sibling_home = self.root / "sibling-home"
        sibling_home.mkdir()
        sibling_metrics = self.root / "sibling-metrics"
        result = self.run_policy_hook(
            "git push origin main",
            scripts=ROOT / "scripts",
            AGENTS_HOME=str(sibling_home),
            AGENTS_METRICS_DIR=str(sibling_metrics),
            AGENTS_METRICS_MODULE="",
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(self.deny_decision(result)["permissionDecision"], "deny")
        log = self.metrics_text(sibling_metrics).splitlines()
        events = [json.loads(line) for line in log]
        self.assertEqual(len(events), 1)
        self.assert_jsonl_event(events[0], "policy-guard", "ok", "deny")
        self.assertNotIn(str(self.root), log[0])

    @unittest.skipUnless(
        RECORDER.is_file(), "usage-metrics package is not installed alongside"
    )
    def test_hook_events_append_to_usage_log(self):
        self.install_home_recorder()
        result = self.run_policy_hook(
            "git -C /missing/hook-metrics-repository merge feature"
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(self.deny_decision(result)["permissionDecision"], "deny")
        events = self.events()
        self.assertEqual(len(events), 1)
        self.assert_jsonl_event(events[0], "policy-guard", "ok", "deny")
        line = self.metrics_text()
        self.assertNotIn(str(self.root), line)
        self.assertNotIn("/missing", line)

    @unittest.skipUnless(
        RECORDER.is_file(), "usage-metrics package is not installed alongside"
    )
    def test_metrics_off_skips_recording_entirely(self):
        self.install_home_recorder()
        stub = self.stub_recorder("stub")
        denied = self.run_policy_hook(
            "git push origin main",
            AGENTS_METRICS="off",
            AGENTS_METRICS_MODULE=stub,
        )
        self.assertEqual((denied.returncode, denied.stderr), (0, ""))
        self.assertEqual(self.deny_decision(denied)["permissionDecision"], "deny")
        self.assert_no_recording_side_effects()

    def test_unresolved_recorder_leaves_policy_guard_byte_identical(self):
        for module in ("/nonexistent/hook-metrics/metrics.py", ""):
            for command in (
                "git push origin main",
                "git -C /missing/hook-metrics-repository merge feature",
            ):
                with self.subTest(module=module, command=command):
                    result = self.run_policy_hook(command, AGENTS_METRICS_MODULE=module)
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                    decision = self.deny_decision(result)
                    self.assertEqual(decision["permissionDecision"], "deny")
                    self.assertEqual(result.stdout.count("\n"), 1)
        result = self.run_policy_hook("git status", AGENTS_METRICS_MODULE="")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assert_no_recording_side_effects()

    def _import_policy_metrics(self, scripts_dir):
        saved_path = list(sys.path)
        saved_modules = {
            name: mod
            for name, mod in sys.modules.items()
            if name == "_policy" or name.startswith("_policy.")
        }

        def restore():
            for name in list(sys.modules):
                if name == "_policy" or name.startswith("_policy."):
                    sys.modules.pop(name, None)
            sys.modules.update(saved_modules)
            sys.path[:] = saved_path

        self.addCleanup(restore)
        for name in list(saved_modules):
            sys.modules.pop(name, None)
        sys.path.insert(0, str(scripts_dir))
        import _policy.metrics as policy_metrics

        return policy_metrics

    def test_negative_monotonic_delta_clamps_elapsed_seconds_to_zero(self):
        policy_metrics = self._import_policy_metrics(self.plugin / "scripts")
        stub = self.stub_recorder("skew")
        with mock.patch.dict(
            os.environ,
            {**self.environment, "AGENTS_METRICS_MODULE": stub},
            clear=True,
        ):
            policy_metrics.record_metric(
                "ok", time.monotonic() + 100.0, outcome="allow"
            )
        calls = self.stub_calls("skew")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["args"], ["local-guards", "policy-guard", "ok", 0.0])
        self.assertEqual(calls[0]["kwargs"], {"outcome": "allow"})

    def test_metrics_recorder_handles_shallow_scripts_dir(self):
        policy_metrics = self._import_policy_metrics(self.plugin / "scripts")
        with mock.patch.dict(
            os.environ,
            {**self.environment, "AGENTS_METRICS_MODULE": ""},
            clear=True,
        ):
            for shallow in ("/", "/scripts", "/a/scripts"):
                with self.subTest(scripts_dir=shallow):
                    self.assertIsNone(
                        policy_metrics.metrics_recorder(scripts_dir=shallow)
                    )
