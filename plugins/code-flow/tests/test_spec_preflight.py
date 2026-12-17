import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import load_script_module


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "spec-flow"
    / "scripts"
    / "spec-preflight.py"
)


class SpecPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.base_env = os.environ.copy()
        self.openspec_called = Path(self.tmp.name) / "openspec-called"

    def run_script(self, args=(), cwd=None, env=None, input=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd or self.repo,
            capture_output=True,
            text=True,
            env=env or self.base_env,
            input=input,
            timeout=40,
        )

    def create_checkout(self, name, branch="current"):
        checkout = Path(self.tmp.name) / name
        self.git(self.tmp.name, "init", "-q", "-b", branch, str(checkout))
        return checkout

    def git(self, checkout, *args):
        subprocess.run(["git", *args], cwd=checkout, check=True, timeout=10)

    def snapshot(self, *checkouts):
        return {
            path: path.read_bytes()
            for checkout in checkouts
            for path in checkout.rglob("*")
            if path.is_file()
        }

    def unexpected_openspec_env(self):
        stub = Path(self.tmp.name) / "openspec"
        stub.write_text(
            f"#!{sys.executable}\nfrom pathlib import Path\n"
            f"Path({str(self.openspec_called)!r}).touch()\nraise SystemExit(99)\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return self.base_env | {
            "PATH": self.tmp.name + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        }

    def write_change(self, name, openspec_yaml=None, tasks=None, design=None):
        change_dir = self.repo / "openspec" / "changes" / name
        change_dir.mkdir(parents=True, exist_ok=True)
        if openspec_yaml is not None:
            (change_dir / ".openspec.yaml").write_text(openspec_yaml, encoding="utf-8")
        if tasks is not None:
            (change_dir / "tasks.md").write_text(tasks, encoding="utf-8")
        if design is not None:
            (change_dir / "design.md").write_text(design, encoding="utf-8")

    def install_cli(
        self, name, validate, instructions, validate_exit=0, instructions_exit=0
    ):
        stub = Path(self.tmp.name) / "openspec"
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            "import sys\n"
            "if sys.argv[1] == 'validate':\n"
            f"    assert sys.argv[2:] == ['{name}', '--type', 'change', '--strict', '--no-interactive', '--json'], sys.argv\n"
            f"    out = {validate!r}\n"
            f"    code = {validate_exit}\n"
            "else:\n"
            f"    assert sys.argv[1:] == ['instructions', 'apply', '--change', '{name}', '--json'], sys.argv\n"
            f"    out = {instructions!r}\n"
            f"    code = {instructions_exit}\n"
            "if isinstance(out, str):\n"
            "    sys.stdout.write(out)\n"
            "else:\n"
            "    print(json.dumps(out))\n"
            "sys.exit(code)\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        env = self.base_env.copy()
        env["PATH"] = str(stub.parent) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        return env

    def ok_cli_env(self, name, total=2, complete=1, issues=None):
        validate = {
            "items": [
                {"id": name, "type": "change", "valid": True, "issues": issues or []}
            ]
        }
        instructions = {
            "changeName": name,
            "progress": {
                "total": total,
                "complete": complete,
                "remaining": total - complete,
            },
        }
        return self.install_cli(name, validate, instructions)

    def install_concurrent_cli(
        self,
        name,
        validate,
        instructions,
        *,
        validate_exit=0,
        instructions_exit=0,
        timeout_seconds=2.0,
    ):
        sync_dir = Path(self.tmp.name) / "sync"
        sync_dir.mkdir(exist_ok=True)
        stub = Path(self.tmp.name) / "openspec"
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            "import sys\n"
            "import time\n"
            "from pathlib import Path\n"
            f"sync_dir = Path({str(sync_dir)!r})\n"
            f"deadline = time.monotonic() + {timeout_seconds!r}\n"
            "def wait_for(marker):\n"
            "    target = sync_dir / marker\n"
            "    while not target.exists():\n"
            "        if time.monotonic() >= deadline:\n"
            "            sys.stderr.write(f'timed out waiting for {marker}\\n')\n"
            "            sys.exit(98)\n"
            "        time.sleep(0.01)\n"
            "if sys.argv[1] == 'validate':\n"
            f"    assert sys.argv[2:] == ['{name}', '--type', 'change', '--strict', '--no-interactive', '--json'], sys.argv\n"
            "    (sync_dir / 'validate.started').touch()\n"
            "    wait_for('instructions.started')\n"
            "    wait_for('instructions.done')\n"
            f"    out = {validate!r}\n"
            f"    code = {validate_exit}\n"
            "else:\n"
            f"    assert sys.argv[1:] == ['instructions', 'apply', '--change', '{name}', '--json'], sys.argv\n"
            "    (sync_dir / 'instructions.started').touch()\n"
            "    wait_for('validate.started')\n"
            f"    out = {instructions!r}\n"
            f"    code = {instructions_exit}\n"
            "if isinstance(out, str):\n"
            "    sys.stdout.write(out)\n"
            "else:\n"
            "    print(json.dumps(out))\n"
            "if sys.argv[1] != 'validate':\n"
            "    sys.stdout.flush()\n"
            "    (sync_dir / 'instructions.done').touch()\n"
            "sys.exit(code)\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        env = self.base_env.copy()
        env["PATH"] = str(stub.parent) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        return env

    def stderr_ends_with(self, result, stop_line):
        self.assertTrue(
            result.stderr.rstrip().endswith(f"stop: {stop_line}"), result.stderr
        )

    def test_batch_flag_combinations(self):
        cases = [
            (["alpha"], False, False, False),
            (["alpha"], False, True, False),
            (["alpha"], True, False, False),
            (["alpha"], True, True, True),
            (["beta", "alpha"], False, False, False),
            (["beta", "alpha"], False, True, False),
        ]
        for changes, no_commit, archive, archive_skipped in cases:
            with self.subTest(changes=changes, no_commit=no_commit, archive=archive):
                request = {
                    "changes": changes,
                    "no_commit": no_commit,
                    "archive": archive,
                }
                result = self.run_script(
                    ("--batch-arguments",), cwd=self.tmp.name, input=json.dumps(request)
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertEqual(
                    json.loads(result.stdout),
                    request | {"archive_skipped": archive_skipped},
                )

    def test_batch_rejects_multiple_no_commit_changes(self):
        for archive in (False, True):
            with self.subTest(archive=archive):
                request = {
                    "changes": ["beta", "alpha"],
                    "no_commit": True,
                    "archive": archive,
                }
                result = self.run_script(
                    ("--batch-arguments",), input=json.dumps(request)
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stderr, "")
                self.assertEqual(
                    json.loads(result.stdout)["error"], "unsupported_batch_no_commit"
                )
                self.assertEqual(result.stdout.count("unsupported_batch_no_commit"), 1)

    def test_batch_rejects_malformed_arguments(self):
        cases = [
            "",
            "{",
            "null",
            "[]",
            "true",
            "1",
            '"alpha"',
            '{}',
            '{"no_commit":false,"archive":false}',
            '{"changes":[],"no_commit":false,"archive":false}',
            '{"changes":"alpha","no_commit":false,"archive":false}',
            '{"changes":[""],"no_commit":false,"archive":false}',
            '{"changes":["  "],"no_commit":false,"archive":false}',
            '{"changes":[1],"no_commit":false,"archive":false}',
            '{"changes":["alpha",null],"no_commit":false,"archive":false}',
            '{"changes":["alpha"],"archive":false}',
            '{"changes":["alpha"],"no_commit":false}',
            '{"changes":["alpha"],"no_commit":0,"archive":false}',
            '{"changes":["alpha"],"no_commit":1,"archive":false}',
            '{"changes":["alpha"],"no_commit":"false","archive":false}',
            '{"changes":["alpha"],"no_commit":null,"archive":false}',
            '{"changes":["alpha"],"no_commit":false,"archive":0}',
            '{"changes":["alpha"],"no_commit":false,"archive":1}',
            '{"changes":["alpha"],"no_commit":false,"archive":"true"}',
            '{"changes":["alpha"],"no_commit":false,"archive":null}',
            '{"changes":["alpha"],"no_commit":false,"archive":false,"other":true}',
        ]
        for request in cases:
            with self.subTest(request=request):
                result = self.run_script(("--batch-arguments",), input=request)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, "")
                self.assertEqual(
                    json.loads(result.stdout)["error"], "invalid_batch_arguments"
                )

    def test_batch_mode_rejects_other_cli_arguments(self):
        cases = [
            ("--batch-arguments", "alpha"),
            ("--batch-arguments", "--archive-verdict"),
            ("--batch-arguments", "--no-commit"),
            ("--batch-arguments", "--archive"),
            ("--batch-arguments", "--bogus"),
            ("--batch-arguments", "--batch-arguments"),
            ("--batch-arguments", "--project-input", "{}", "alpha"),
            ("--batch-arguments", "--require-current-branch"),
        ]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_script(
                    args,
                    input='{"changes":["alpha"],"no_commit":false,"archive":false}',
                )
                self.assertEqual(result.returncode, 2)
                self.assertEqual(
                    json.loads(result.stdout)["error"], "invalid_batch_arguments"
                )

    def test_batch_validation_leaves_files_and_openspec_untouched(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        self.write_change("beta", tasks="- [ ] two\n")
        env = self.unexpected_openspec_env()
        before = self.snapshot(self.repo)
        cases = [
            ('{"changes":["alpha"],"no_commit":false,"archive":true}', 0),
            ('{"changes":["alpha"],"no_commit":true,"archive":true}', 0),
            ('{"changes":["alpha","beta"],"no_commit":false,"archive":true}', 0),
            ('{"changes":["alpha","beta"],"no_commit":true,"archive":true}', 1),
            ('{"changes":[],"no_commit":false,"archive":false}', 2),
        ]
        for request, exit_status in cases:
            with self.subTest(request=request):
                result = self.run_script(("--batch-arguments",), input=request, env=env)
                self.assertEqual(result.returncode, exit_status, result.stderr)
                self.assertFalse(self.openspec_called.exists())
                self.assertEqual(self.snapshot(self.repo), before)

    def test_batch_preserves_tasks_paths_with_spaces(self):
        request = {
            "changes": ["/project with spaces/openspec/changes/alpha/tasks.md", "beta"],
            "no_commit": False,
            "archive": False,
        }
        result = self.run_script(("--batch-arguments",), input=json.dumps(request))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), request | {"archive_skipped": False}
        )

    def test_usage_error_on_two_arguments(self):
        result = self.run_script(("alpha", "beta"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_usage_error_on_unknown_flag(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        result = self.run_script(("--bogus", "alpha"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_invalid_project_input_is_a_usage_error(self):
        for value in (
            "{",
            "null",
            "[]",
            '{"other":true}',
            '{"draft":1}',
            '{"draft":NaN}',
            '{"draft":false,"draft":true}',
            '{"repos":[]}',
            '{"repos":{"app":{}}}',
            '{"repos":{"app":{"path":"."},"app":{"path":"."}}}',
            '{"repos":{"app":{"path":".","path":".."}}}',
            '{"repos":{"app":{"path":".","unknown":false}}}',
            '{"repos":{"app":{"path":".","branch":null}}}',
            '{"repos":{"app":{"path":".","branch":"invalid\\nline"}}}',
            '{"repos":{"app":{"path":""}}}',
            '{"repos":{"app":{"path":"a\\u0000b"}}}',
            '{"repos":{"bad/alias":{"path":"."}}}',
        ):
            with self.subTest(value=value):
                result = self.run_script(("alpha", "--project-input", value))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("--project-input:", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_project_input_option_requires_value_and_explicit_change(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.unexpected_openspec_env()
        for args in (
            ("--project-input",),
            ("--project-input", "{}"),
            ("alpha", "--project-input", "--archive-verdict"),
            ("alpha", "--project-input", "{}", "--project-input", "{}"),
            ("alpha", "--require-current-branch"),
            (
                "alpha",
                "--project-input",
                "{}",
                "--require-current-branch",
                "--require-current-branch",
            ),
        ):
            with self.subTest(args=args):
                result = self.run_script(args, env=env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
        self.assertFalse(self.openspec_called.exists())

    def test_project_draft_stops_before_openspec(self):
        self.write_change(
            "alpha", openspec_yaml="x-draft: false\n", tasks="- [ ] one\n"
        )
        env = self.unexpected_openspec_env()
        before = self.snapshot(self.repo)
        result = self.run_script(
            (
                "alpha",
                "--project-input",
                '{"draft":true,"repos":{"absent":{"path":"../missing"}}}',
                "--archive-verdict",
            ),
            env=env,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["archive: stop"])
        self.assertIn("change: alpha — draft in project input", result.stderr)
        self.stderr_ends_with(result, "use a change that is not a project draft")
        self.assertFalse(self.openspec_called.exists())
        self.assertEqual(self.snapshot(self.repo), before)

    def test_project_input_does_not_override_openspec_draft(self):
        self.write_change("alpha", openspec_yaml="x-draft: true\n", tasks="- [ ] one\n")
        env = self.unexpected_openspec_env()
        result = self.run_script(
            ("alpha", "--project-input", '{"draft":false}'), env=env
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("remove x-draft", result.stderr)
        self.assertFalse(self.openspec_called.exists())

    def test_project_input_does_not_read_meta_yaml(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        (self.repo / "openspec" / "changes" / "alpha" / "meta.yaml").write_text(
            "draft: true\nrepos: {invalid: {path: no-such-checkout}}\n",
            encoding="utf-8",
        )
        result = self.run_script(
            ("alpha", "--project-input", "{}"), env=self.ok_cli_env("alpha")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("validate: ok", result.stdout)
        self.assertIn("tasks: 1/2 done", result.stdout)

    def test_branch_reports_sorted_even_when_matching_and_is_advisory(self):
        self.write_change("alpha", tasks="- [x] one\n")
        deploy = self.create_checkout("deploy checkout", "release/v1")
        self.create_checkout("app", "develop")
        project = json.dumps(
            {
                "repos": {
                    "deploy": {"path": str(deploy), "branch": "release/v1"},
                    "app": {"path": "../app", "branch": "task/alpha"},
                }
            }
        )
        env = self.ok_cli_env("alpha", total=1, complete=1) | {
            "GIT_DIR": str(self.repo / ".git"),
            "GIT_WORK_TREE": str(self.repo),
        }
        result = self.run_script(
            ("--archive-verdict", "alpha", "--project-input", project), env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "change: alpha — openspec/changes/alpha/tasks.md",
                "branch: app — current develop, required task/alpha",
                "branch: deploy — current release/v1, required release/v1",
                "validate: ok",
                "tasks: 1/1 done",
                "archive: clean",
            ],
        )

    def test_strict_branch_checks_stop_on_mismatch_or_detached_without_mutation(self):
        self.write_change("alpha", tasks="- [x] one\n")
        app = self.create_checkout("app", "develop")
        self.git(
            app,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-q",
            "--no-gpg-sign",
            "--allow-empty",
            "-m",
            "Fixture",
        )
        (app / "checks.txt").write_text("staged\n", encoding="utf-8")
        self.git(app, "add", "checks.txt")
        (app / "checks.txt").write_text("unstaged\n", encoding="utf-8")
        env = self.unexpected_openspec_env()
        for current in ("develop", "detached"):
            with self.subTest(current=current):
                if current == "detached":
                    self.git(app, "checkout", "-q", "--detach", "HEAD")
                before = self.snapshot(self.repo, app)
                result = self.run_script(
                    (
                        "--require-current-branch",
                        "--archive-verdict",
                        "--project-input",
                        '{"repos":{"app":{"path":"../app","branch":"task/alpha"}}}',
                        "alpha",
                    ),
                    env=env,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(
                    f"branch: app — current {current}, required task/alpha",
                    result.stdout,
                )
                self.assertEqual(result.stdout.splitlines()[-1], "archive: stop")
                self.stderr_ends_with(result, "prepare the required branches and rerun")
                self.assertFalse(self.openspec_called.exists())
                self.assertEqual(self.snapshot(self.repo, app), before)

    def test_matching_strict_branch_and_relative_tasks_path_do_not_mutate_checkouts(
        self,
    ):
        self.write_change("alpha", tasks="- [ ] one\n")
        nested = self.repo / "openspec" / "changes" / "alpha"
        app = self.create_checkout("app", "task/alpha")
        env = self.ok_cli_env("alpha")
        before = self.snapshot(self.repo, app)
        result = self.run_script(
            (
                "tasks.md",
                "--project-input",
                '{"repos":{"app":{"path":"../app","branch":"task/alpha"}}}',
                "--require-current-branch",
            ),
            cwd=nested,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "branch: app — current task/alpha, required task/alpha", result.stdout
        )
        self.assertEqual(self.snapshot(self.repo, app), before)

    def test_declared_repo_path_must_be_a_checkout_root(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        checkout = self.create_checkout("app")
        (checkout / "nested").mkdir()
        (Path(self.tmp.name) / "not-git").mkdir()
        env = self.unexpected_openspec_env()
        for path in (
            "../not-git",
            "../missing",
            "../app/nested",
            "../app/.git",
            "\ud800",
            "openspec/changes/alpha/tasks.md",
        ):
            with self.subTest(path=path):
                project = json.dumps({"repos": {"app": {"path": path}}})
                result = self.run_script(("alpha", "--project-input", project), env=env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(
                    "repo app: path must point to a Git checkout root", result.stderr
                )
        self.assertFalse(self.openspec_called.exists())

    def test_no_open_change_exits_none(self):
        result = self.run_script(())
        self.assertEqual(result.returncode, 4)
        self.assertIn(
            "no open change under openspec/changes/ — name one", result.stderr
        )

    def test_draft_only_discovery_exits_none(self):
        self.write_change("alpha", openspec_yaml="x-draft: true\n", tasks="- [ ] one\n")
        result = self.run_script(())
        self.assertEqual(result.returncode, 4)

    def test_several_open_changes_exit_several(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        self.write_change("beta", tasks="- [ ] one\n")
        result = self.run_script(())
        self.assertEqual(result.returncode, 3)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "alpha\topenspec/changes/alpha/tasks.md",
                "beta\topenspec/changes/beta/tasks.md",
            ],
        )

    def test_sole_change_runs_with_ok_cli(self):
        self.write_change("alpha", tasks="- [ ] one\n- [x] two\n")
        env = self.ok_cli_env("alpha")
        result = self.run_script((), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "change: alpha — openspec/changes/alpha/tasks.md",
                "validate: ok",
                "tasks: 1/2 done",
            ],
        )

    def test_change_resolved_by_name_and_by_tasks_path(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.ok_cli_env("alpha")
        by_name = self.run_script(("alpha",), env=env)
        by_path = self.run_script(("openspec/changes/alpha/tasks.md",), env=env)
        self.assertEqual(by_name.returncode, 0)
        self.assertEqual(by_path.returncode, 0)
        self.assertIn("change: alpha — openspec/changes/alpha/tasks.md", by_name.stdout)
        self.assertIn("change: alpha — openspec/changes/alpha/tasks.md", by_path.stdout)

    def test_change_resolved_from_nested_directory(self):
        nested = self.repo / "openspec" / "changes" / "alpha"
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.ok_cli_env("alpha")
        result = self.run_script(("alpha",), cwd=nested, env=env)
        self.assertEqual(result.returncode, 0)

    def test_named_draft_is_rejected(self):
        self.write_change("alpha", openspec_yaml="x-draft: true\n", tasks="- [ ] one\n")
        result = self.run_script(("alpha",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: alpha — draft, remove x-draft from openspec/changes/alpha/.openspec.yaml to apply it",
            result.stderr,
        )
        self.stderr_ends_with(
            result,
            "name an open change under openspec/changes/, or nothing to list them",
        )

    def test_draft_with_yes_value_is_rejected(self):
        self.write_change("alpha", openspec_yaml="x-draft: YES\n", tasks="- [ ] one\n")
        result = self.run_script(("alpha",))
        self.assertEqual(result.returncode, 1)
        self.assertIn("change: alpha — draft", result.stderr)

    def test_draft_variants_are_rejected_and_skipped_in_discovery(self):
        for value in ("True", "YES"):
            with self.subTest(value=value):
                self.write_change(
                    "alpha", openspec_yaml=f"x-draft: {value}\n", tasks="- [ ] one\n"
                )
                named = self.run_script(("alpha",))
                self.assertEqual(named.returncode, 1)
                self.assertIn("change: alpha — draft", named.stderr)
                discovered = self.run_script(())
                self.assertEqual(discovered.returncode, 4)

    def test_archived_change_is_rejected_by_name(self):
        archive = self.repo / "openspec" / "changes" / "archive" / "2024-01-01-alpha"
        archive.mkdir(parents=True)
        (archive / "tasks.md").write_text("- [ ] one\n", encoding="utf-8")
        result = self.run_script(("alpha",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: alpha — archived, under openspec/changes/archive/", result.stderr
        )

    def test_archived_change_is_rejected_by_path(self):
        archive = self.repo / "openspec" / "changes" / "archive" / "2024-01-01-alpha"
        archive.mkdir(parents=True)
        (archive / "tasks.md").write_text("- [ ] one\n", encoding="utf-8")
        result = self.run_script(
            ("openspec/changes/archive/2024-01-01-alpha/tasks.md",)
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: alpha — archived, under openspec/changes/archive/", result.stderr
        )

    def test_unknown_change_is_rejected(self):
        result = self.run_script(("ghost",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: ghost — no directory under openspec/changes/", result.stderr
        )

    def test_change_directory_without_tasks_md_is_rejected(self):
        (self.repo / "openspec" / "changes" / "alpha").mkdir(parents=True)
        result = self.run_script(("alpha",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: alpha — no tasks.md under openspec/changes/alpha/", result.stderr
        )
        self.stderr_ends_with(
            result,
            "name an open change under openspec/changes/, or nothing to list them",
        )

    def test_non_tasks_path_is_rejected(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        result = self.run_script(("openspec/changes/alpha/proposal.md",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: openspec/changes/alpha/proposal.md — not a tasks.md under openspec/changes/",
            result.stderr,
        )

    def test_symlinked_change_outside_is_rejected_by_name(self):
        outside = self.repo / "outside"
        outside.mkdir()
        (outside / "tasks.md").write_text("- [ ] one\n", encoding="utf-8")
        (self.repo / "openspec" / "changes").mkdir(parents=True)
        (self.repo / "openspec" / "changes" / "alpha-link").symlink_to(outside)
        result = self.run_script(("alpha-link",))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "change: alpha-link — symlinked outside openspec/changes/", result.stderr
        )

    def test_symlinked_change_outside_is_skipped_by_discovery(self):
        outside = self.repo / "outside"
        outside.mkdir()
        (outside / "tasks.md").write_text("- [ ] one\n", encoding="utf-8")
        (self.repo / "openspec" / "changes").mkdir(parents=True)
        (self.repo / "openspec" / "changes" / "alpha-link").symlink_to(outside)
        result = self.run_script(())
        self.assertEqual(result.returncode, 4)

    def test_missing_openspec_cli_stops_with_broken_cli(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.base_env.copy()
        env["PATH"] = "/usr/bin" + os.pathsep + "/bin"
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("validate: openspec not found on PATH", result.stderr)
        self.stderr_ends_with(
            result,
            "the openspec CLI is missing or broken — fix its install, not the change",
        )

    def test_validate_failure_stops_with_fix_artifacts(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": False,
                    "issues": [
                        {
                            "level": "ERROR",
                            "path": "specs/alpha/spec.md",
                            "message": "no deltas",
                        },
                        {"level": "WARN", "path": "proposal.md", "message": "short"},
                    ],
                }
            ]
        }
        env = self.install_cli(
            "alpha", validate, {"progress": {"total": 2, "complete": 0}}
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("validate: [ERROR] specs/alpha/spec.md: no deltas", result.stderr)
        self.assertIn("validate: [WARN] proposal.md: short", result.stderr)
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_validate_warnings_are_kept_on_success(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.ok_cli_env(
            "alpha",
            issues=[{"level": "WARN", "path": "proposal.md", "message": "short"}],
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertIn("validate: [WARN] proposal.md: short", result.stdout)
        self.assertIn("validate: ok", result.stdout)

    def test_refused_delta_stops_with_base_specs_message(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": True,
                    "issues": [
                        {
                            "level": "ERROR",
                            "path": "specs/alpha/spec.md",
                            "message": "Archive would refuse this delta: requirement gone",
                        }
                    ],
                }
            ]
        }
        env = self.install_cli(
            "alpha", validate, {"progress": {"total": 1, "complete": 0}}
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "validate: [ERROR] specs/alpha/spec.md: Archive would refuse this delta: requirement gone",
            result.stderr,
        )
        self.stderr_ends_with(
            result, "the base specs no longer take this delta — fix them and rerun"
        )

    def test_unrecognized_error_issue_stops_the_run(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": True,
                    "issues": [
                        {
                            "level": "ERROR",
                            "path": "specs/alpha/spec.md",
                            "message": "Archive rejected delta: requirement gone",
                        }
                    ],
                }
            ]
        }
        env = self.install_cli(
            "alpha", validate, {"progress": {"total": 1, "complete": 0}}
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "validate: [ERROR] specs/alpha/spec.md: Archive rejected delta: requirement gone",
            result.stderr,
        )
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_validate_nonzero_exit_without_issues(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [{"id": "alpha", "type": "change", "valid": True, "issues": []}]
        }
        env = self.install_cli(
            "alpha",
            validate,
            {"progress": {"total": 1, "complete": 0}},
            validate_exit=1,
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("validate: exit 1", result.stderr)

    def test_cli_error_envelope_is_reported(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        envelope = {
            "status": [
                {
                    "severity": "error",
                    "code": "change_error",
                    "message": "Change 'alpha' not found.",
                }
            ]
        }
        env = self.install_cli(
            "alpha", envelope, {"progress": {"total": 1, "complete": 0}}
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("validate: Change 'alpha' not found.", result.stderr)
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_unreadable_validate_output_stops_with_broken_cli(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        env = self.install_cli(
            "alpha", "not json at all", {"progress": {"total": 1, "complete": 0}}
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("validate: unreadable output", result.stderr)
        self.assertIn("not json at all", result.stderr)
        self.stderr_ends_with(
            result,
            "the openspec CLI is missing or broken — fix its install, not the change",
        )

    def test_non_string_issue_messages_stop_with_broken_cli(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        for level in ("ERROR", "WARN"):
            for message in (None, 7, [], {}, True, 1.5):
                with self.subTest(level=level, message=message):
                    env = self.ok_cli_env(
                        "alpha",
                        issues=[
                            {
                                "level": level,
                                "path": "specs/alpha/spec.md",
                                "message": message,
                            }
                        ],
                    )
                    result = self.run_script(("--archive-verdict", "alpha"), env=env)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(
                        result.stdout.splitlines(),
                        [
                            "change: alpha — openspec/changes/alpha/tasks.md",
                            "archive: stop",
                        ],
                    )
                    self.assertTrue(
                        result.stderr.startswith("validate: unreadable output\n"),
                        result.stderr,
                    )
                    self.stderr_ends_with(
                        result,
                        "the openspec CLI is missing or broken — fix its install, not the change",
                    )

    def test_zero_tasks_stops_with_fix_artifacts(self):
        self.write_change("alpha", tasks="no checkboxes here\n")
        env = self.ok_cli_env("alpha", total=0, complete=0)
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("tasks: alpha — no checkbox task in tasks.md", result.stderr)
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_instructions_failure_stops_with_broken_cli(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [{"id": "alpha", "type": "change", "valid": True, "issues": []}]
        }
        env = self.install_cli(
            "alpha",
            validate,
            {"progress": {"total": 1, "complete": 0}},
            instructions_exit=1,
        )
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("tasks: exit 1", result.stderr)

    def test_missing_referenced_paths_are_listed(self):
        self.write_change(
            "alpha",
            tasks="- [ ] update `src/lib/core.py`\n- [ ] remove the `old/thing.py`\n",
            design="## Deferred\n\n- edit `gone/module.py`\n",
        )
        env = self.ok_cli_env("alpha")
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertIn("missing: src/lib/core.py", result.stdout)
        self.assertNotIn("old/thing.py", result.stdout)
        self.assertNotIn("gone/module.py", result.stdout)

    def test_existing_referenced_paths_are_not_listed(self):
        (self.repo / "src" / "lib").mkdir(parents=True)
        (self.repo / "src" / "lib" / "core.py").write_text("", encoding="utf-8")
        self.write_change("alpha", tasks="- [ ] update `src/lib/core.py`\n")
        env = self.ok_cli_env("alpha")
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("missing:", result.stdout)

    def test_qualified_paths_use_only_the_declared_checkout(self):
        app = self.create_checkout("app")
        (app / "src").mkdir()
        (app / "src" / "app.py").touch()
        planning_src = self.repo / "code.io" / "src"
        planning_src.mkdir(parents=True)
        (planning_src / "only-in-planning.py").touch()
        (app / "src" / "escape.py").symlink_to(planning_src / "only-in-planning.py")
        self.write_change(
            "alpha",
            tasks="- [x] update `code.io/src/app.py` and `code.io/src/only-in-planning.py`\n",
            design="Location: `code.io/src/escape.py`, `code.io/Makefile` and `../app/src/app.py`\n"
            "Imports: `other.io/module.py`, shorthand: `src/Makefile`\n"
            "Remove `code.io/retired.py`; rename `code.io/old.py` to `code.io/src/app.py`\n",
        )
        env = self.ok_cli_env("alpha", total=1, complete=1)
        result = self.run_script(
            (
                "--archive-verdict",
                "alpha",
                "--project-input",
                '{"repos":{"code.io":{"path":"../app"}}}',
            ),
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [
                line
                for line in result.stdout.splitlines()
                if line.startswith("missing:")
            ],
            [
                "missing: code.io/Makefile",
                "missing: code.io/src/escape.py",
                "missing: code.io/src/only-in-planning.py",
            ],
        )
        self.assertEqual(result.stdout.splitlines()[-1], "archive: ask — missing paths")

    def test_unqualified_paths_use_planning_root_then_only_a_sole_checkout(self):
        app = self.create_checkout("app")
        self.create_checkout("other")
        (app / "src").mkdir()
        (app / "src" / "fallback.py").touch()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "planning.py").touch()
        self.write_change(
            "alpha", tasks="- [ ] update `src/planning.py` and `src/fallback.py`\n"
        )
        env = self.ok_cli_env("alpha")
        for repos, missing in (
            ({"app": {"path": "../app"}}, []),
            ({"app": {"path": "../app"}, "backend": {"path": "../app"}}, []),
            (
                {"app": {"path": "../app"}, "other": {"path": "../other"}},
                ["missing: src/fallback.py"],
            ),
        ):
            with self.subTest(repos=repos):
                result = self.run_script(
                    ("alpha", "--project-input", json.dumps({"repos": repos})), env=env
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    [
                        line
                        for line in result.stdout.splitlines()
                        if line.startswith("missing:")
                    ],
                    missing,
                )

    def test_project_input_ignores_planning_symlink_outside_checkout_for_unqualified_path(
        self,
    ):
        self.create_checkout("app")
        other = self.create_checkout("other")
        (other / "code.py").touch()
        (self.repo / "src").symlink_to(other, target_is_directory=True)
        self.write_change(
            "alpha",
            tasks="- [ ] update `src/code.py`, `../other/code.py`, and `./../other/code.py`\n",
        )
        env = self.ok_cli_env("alpha")
        for args, missing in (
            (("alpha",), []),
            (("alpha", "--project-input", "{}"), ["missing: src/code.py"]),
            (
                ("alpha", "--project-input", '{"repos":{"app":{"path":"../app"}}}'),
                ["missing: src/code.py"],
            ),
        ):
            with self.subTest(args=args):
                result = self.run_script(args, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    [
                        line
                        for line in result.stdout.splitlines()
                        if line.startswith("missing:")
                    ],
                    missing,
                )

    def test_skipped_references_are_not_listed_as_missing(self):
        cases = [
            ("rename source", "- [ ] rename `old/a.py` to `new/b.py`\n", ["old/a.py"]),
            ("import path", "- [ ] vendor `gopkg.in/yaml.v2`\n", ["gopkg.in/yaml.v2"]),
            (
                "joined removal",
                "- [ ] remove `old/c.py`, and `old/d.py`\n",
                ["old/c.py", "old/d.py"],
            ),
        ]
        for label, tasks, skipped in cases:
            with self.subTest(label=label):
                self.write_change("alpha", tasks=tasks)
                env = self.ok_cli_env("alpha")
                result = self.run_script(("alpha",), env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                for path in skipped:
                    self.assertNotIn(f"missing: {path}", result.stdout)

    def test_joined_removal_still_reports_genuinely_missing_paths(self):
        self.write_change(
            "alpha",
            tasks="- [ ] remove `old/c.py`, and `old/d.py` then update `src/lib/core.py`\n",
        )
        env = self.ok_cli_env("alpha")
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertIn("missing: src/lib/core.py", result.stdout)
        self.assertNotIn("missing: old/c.py", result.stdout)
        self.assertNotIn("missing: old/d.py", result.stdout)

    def test_archive_verdict_clean(self):
        self.write_change("alpha", tasks="- [x] one\n- [x] two\n")
        env = self.ok_cli_env("alpha", total=2, complete=2)
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.splitlines()[-1], "archive: clean")

    def test_archive_verdict_option_can_be_repeated(self):
        self.write_change("alpha", tasks="- [x] one\n")
        env = self.ok_cli_env("alpha", total=1, complete=1)
        result = self.run_script(
            ("--archive-verdict", "alpha", "--archive-verdict"), env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines().count("archive: clean"), 1)

    def test_archive_verdict_ask_reasons(self):
        self.write_change("alpha", tasks="- [ ] one\n- [x] two\n")
        env = self.ok_cli_env(
            "alpha",
            total=2,
            complete=1,
            issues=[{"level": "WARN", "path": "proposal.md", "message": "short"}],
        )
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "archive: ask — 1/2 tasks done, validate warnings",
        )

    def test_archive_verdict_stop_on_failure(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": False,
                    "issues": [{"level": "ERROR", "path": "file", "message": "broken"}],
                }
            ]
        }
        env = self.install_cli(
            "alpha", validate, {"progress": {"total": 1, "complete": 0}}
        )
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("archive: stop", result.stdout)
        self.assertIn("stop: fix the change's artifacts and rerun", result.stderr)

    def test_openspec_checks_run_concurrently_and_preserve_stdout_order(self):
        self.write_change("alpha", tasks="- [ ] one\n- [x] two\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": True,
                    "issues": [
                        {"level": "WARN", "path": "proposal.md", "message": "short"}
                    ],
                }
            ]
        }
        instructions = {"changeName": "alpha", "progress": {"total": 2, "complete": 1}}
        env = self.install_concurrent_cli("alpha", validate, instructions)
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "change: alpha — openspec/changes/alpha/tasks.md",
                "validate: [WARN] proposal.md: short",
                "validate: ok",
                "tasks: 1/2 done",
                "archive: ask — 1/2 tasks done, validate warnings",
            ],
        )

    def test_validate_error_precedes_progress_failure_when_progress_finishes_first(
        self,
    ):
        self.write_change("alpha", tasks="no checkboxes here\n")
        validate = {
            "items": [
                {
                    "id": "alpha",
                    "type": "change",
                    "valid": False,
                    "issues": [
                        {
                            "level": "ERROR",
                            "path": "specs/alpha/spec.md",
                            "message": "no deltas",
                        }
                    ],
                }
            ]
        }
        instructions = {"changeName": "alpha", "progress": {"total": 0, "complete": 0}}
        env = self.install_concurrent_cli(
            "alpha", validate, instructions, validate_exit=1, instructions_exit=1
        )
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            ["change: alpha — openspec/changes/alpha/tasks.md", "archive: stop"],
        )
        self.assertTrue(
            result.stderr.startswith(
                "validate: [ERROR] specs/alpha/spec.md: no deltas\n"
            ),
            result.stderr,
        )
        self.assertNotIn("tasks:", result.stderr)
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_validate_warnings_print_before_progress_failure(self):
        self.write_change("alpha", tasks="no checkboxes here\n")
        env = self.ok_cli_env(
            "alpha",
            total=0,
            complete=0,
            issues=[{"level": "WARN", "path": "proposal.md", "message": "short"}],
        )
        result = self.run_script(("--archive-verdict", "alpha"), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "change: alpha — openspec/changes/alpha/tasks.md",
                "validate: [WARN] proposal.md: short",
                "validate: ok",
                "archive: stop",
            ],
        )
        self.assertIn("tasks: alpha — no checkbox task in tasks.md", result.stderr)
        self.stderr_ends_with(result, "fix the change's artifacts and rerun")

    def test_check_validate_and_check_progress_direct_signatures(self):
        module = load_script_module(SCRIPT, "spec_preflight_under_test")
        self.write_change("alpha", tasks="- [ ] one\n- [x] two\n")
        env = self.ok_cli_env(
            "alpha",
            total=2,
            complete=1,
            issues=[{"level": "WARN", "path": "proposal.md", "message": "short"}],
        )
        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            contextlib.redirect_stdout(stdout),
        ):
            validate_lines = module.check_validate(str(self.repo), "alpha")
            progress = module.check_progress(str(self.repo), "alpha")
        self.assertEqual(validate_lines, ["validate: [WARN] proposal.md: short"])
        self.assertEqual(progress, (1, 2))
        self.assertEqual(
            stdout.getvalue().splitlines(),
            [
                "validate: [WARN] proposal.md: short",
                "validate: ok",
                "tasks: 1/2 done",
            ],
        )

    def test_openspec_timeout_and_os_error_report_broken_cli(self):
        module = load_script_module(SCRIPT, "spec_preflight_errors")
        for error, fragment in (
            (
                subprocess.TimeoutExpired(["openspec"], 30),
                "validate: openspec timed out",
            ),
            (
                PermissionError(13, "Permission denied"),
                "validate: openspec could not run: Permission denied",
            ),
        ):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(module.subprocess, "run", side_effect=error):
                    with self.assertRaises(module.Failure) as raised:
                        module.run_openspec(
                            str(self.repo), "validate", "validate", "alpha"
                        )
                self.assertEqual(raised.exception.message, fragment)
                self.assertEqual(raised.exception.stop, module.BROKEN_CLI)

    def test_unreadable_and_non_utf8_openspec_yaml_and_tasks_md_fail(self):
        change_dir = self.repo / "openspec" / "changes" / "alpha"
        change_dir.mkdir(parents=True)
        (change_dir / "tasks.md").write_text("- [ ] one\n", encoding="utf-8")
        yaml_path = change_dir / ".openspec.yaml"
        yaml_path.write_bytes(b"\xff\xfe")
        env = self.unexpected_openspec_env()
        result = self.run_script(("alpha",), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("change: cannot read .openspec.yaml", result.stderr)

        yaml_path.write_text("x-draft: false\n", encoding="utf-8")
        tasks_path = change_dir / "tasks.md"
        tasks_path.write_bytes(b"\xff\xfe")
        result = self.run_script(("alpha",), env=self.ok_cli_env("alpha"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("change: alpha — cannot read tasks.md", result.stderr)

        if os.geteuid() != 0:
            tasks_path.write_text("- [ ] one\n", encoding="utf-8")
            tasks_path.chmod(0o000)
            self.addCleanup(
                lambda: tasks_path.chmod(0o644) if tasks_path.exists() else None
            )
            result = self.run_script(("alpha",), env=self.ok_cli_env("alpha"))
            self.assertEqual(result.returncode, 1)
            self.assertIn("change: alpha — cannot read tasks.md", result.stderr)

    def test_symlinked_root_resolves_tasks_path_and_blocks_external_symlink(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        root_link = Path(self.tmp.name) / "repo-link"
        root_link.symlink_to(self.repo, target_is_directory=True)
        env = self.ok_cli_env("alpha")
        result = self.run_script(
            ("openspec/changes/alpha/tasks.md",), cwd=root_link, env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("change: alpha — openspec/changes/alpha/tasks.md", result.stdout)

        outside = Path(self.tmp.name) / "outside_tasks.md"
        outside.write_text("- [ ] outside\n", encoding="utf-8")
        self.write_change("beta", tasks="- [ ] placeholder\n")
        beta_tasks = self.repo / "openspec" / "changes" / "beta" / "tasks.md"
        beta_tasks.unlink()
        beta_tasks.symlink_to(outside)
        escaped = self.run_script(
            ("openspec/changes/beta/tasks.md",),
            cwd=root_link,
            env=self.unexpected_openspec_env(),
        )
        self.assertEqual(escaped.returncode, 1)
        self.assertIn("not a tasks.md under openspec/changes/", escaped.stderr)

    def test_rejects_dot_dotdot_and_archive_change_names(self):
        self.write_change("alpha", tasks="- [ ] one\n")
        (self.repo / "openspec" / "changes" / "archive" / "2024-01-01-old").mkdir(
            parents=True
        )
        env = self.unexpected_openspec_env()
        for name, fragment in (
            (".", "change: . — invalid change name"),
            ("..", "change: .. — invalid change name"),
            ("archive", "change: archive is not an active change"),
        ):
            with self.subTest(name=name):
                result = self.run_script((name,), env=env)
                self.assertEqual(result.returncode, 1)
                self.assertIn(fragment, result.stderr)

    def test_init_state_and_check_parallel_safety(self):
        self.write_change(
            "alpha",
            tasks="- [ ] 1.1 Update `src/a.py`\n- [x] 1.2 Done item\n",
        )
        self.write_change(
            "beta",
            tasks="- [ ] 2.1 Update `src/b.py`\n",
        )
        self.write_change(
            "gamma",
            tasks="- [ ] 3.1 Conflict `src/a.py`\n",
        )
        for name, cap in (("alpha", "cap-a"), ("beta", "cap-b"), ("gamma", "cap-c")):
            spec_dir = self.repo / "openspec" / "changes" / name / "specs" / cap
            spec_dir.mkdir(parents=True, exist_ok=True)
            (spec_dir / "spec.md").write_text(
                "## ADDED Requirements\n", encoding="utf-8"
            )

        (self.repo / "src").mkdir(exist_ok=True)
        (self.repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
        env = self.ok_cli_env("alpha", total=2, complete=1)
        state_path = Path(self.tmp.name) / "spec-state.json"
        res = self.run_script(("alpha", "--init-state", str(state_path)), env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"state_file: {state_path}", res.stdout)
        state_data = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(state_data["tasks"]["1.1"]["status"], "pending")
        self.assertEqual(state_data["tasks"]["1.2"]["status"], "done")

        safe = subprocess.run(
            [sys.executable, str(SCRIPT), "--check-parallel-safety"],
            cwd=self.repo,
            input=json.dumps({"changes": ["alpha", "beta"]}),
            capture_output=True,
            text=True,
        )
        self.assertEqual(safe.returncode, 0, safe.stdout + safe.stderr)
        self.assertTrue(json.loads(safe.stdout)["parallel_safe"])

        conflict = subprocess.run(
            [sys.executable, str(SCRIPT), "--check-parallel-safety"],
            cwd=self.repo,
            input=json.dumps({"changes": ["alpha", "gamma"]}),
            capture_output=True,
            text=True,
        )
        self.assertEqual(conflict.returncode, 1, conflict.stdout + conflict.stderr)
        conflict_data = json.loads(conflict.stdout)
        self.assertFalse(conflict_data["parallel_safe"])
        self.assertEqual(conflict_data["conflicts"][0]["type"], "shared_target_file")

    def test_init_spec_state_timeout_raises_failure(self):
        module = load_script_module(SCRIPT, "spec_preflight_init_timeout")
        self.write_change("alpha", tasks="- [ ] 1.1 One\n")
        state_path = str(Path(self.tmp.name) / "spec-state.json")
        with mock.patch.object(
            module.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["python3"], 30),
        ) as mocked_run:
            with self.assertRaises(module.Failure) as raised:
                module._init_spec_state_for_change(str(self.repo), "alpha", state_path)
        self.assertEqual(mocked_run.call_args.kwargs.get("timeout"), 30)
        self.assertIn("timed out", raised.exception.message)

    def test_check_parallel_safety_rejects_non_string_changes(self):
        for payload in (
            {"changes": [123]},
            {"changes": [True]},
            {"changes": [None]},
            {"changes": [""]},
            {"changes": ["   "]},
            {"changes": []},
        ):
            with self.subTest(payload=payload):
                result = self.run_script(
                    ["--check-parallel-safety"],
                    input=json.dumps(payload),
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                body = json.loads(result.stdout)
                self.assertEqual(body["error"], "invalid_parallel_safety_arguments")


if __name__ == "__main__":
    unittest.main()
