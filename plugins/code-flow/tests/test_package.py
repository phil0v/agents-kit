import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROLES, ROOT, load_role


RESOURCE = re.compile(r"<package>/([A-Za-z0-9_./-]+)")


def frontmatter(path):
    text = path.read_text()
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError(f"unterminated frontmatter: {path}")
    data = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip()
    return data


class PackageTests(unittest.TestCase):
    def test_portable_manifest_uses_fixed_skill_discovery(self):
        self.assertFalse((ROOT / "plugin.json").exists())
        codex = json.loads((ROOT / ".codex-plugin/plugin.json").read_text())
        self.assertNotIn("$schema", codex)
        self.assertEqual(codex["hooks"], "./hooks/codex.json")
        interface = codex.get("extensions", {}).get("com.openai", {}).get("interface")
        self.assertIsInstance(interface, dict)
        self.assertTrue(
            all(
                interface.get(key)
                for key in ("displayName", "shortDescription", "longDescription")
            )
        )

    def test_claude_plugin_registers_every_canonical_role(self):
        manifest = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        forms = {
            "./harnesses/claude/" + path.stem + ".md" for path in ROLES.glob("*.toml")
        }
        self.assertEqual(set(manifest["agents"]), forms)
        self.assertEqual(len(manifest["agents"]), len(forms))

    def test_only_requested_workflows_are_exposed(self):
        skills = {
            path.parent.name: path for path in (ROOT / "skills").glob("*/SKILL.md")
        }
        self.assertEqual(
            set(skills),
            {
                "wrap-up",
                "spec-flow",
                "spec-new",
                "spec-review",
                "spec-batch",
                "spec-list",
                "design-new",
                "plan-new",
                "plan-do",
                "plan-revise",
                "project-rules",
                "architecture-survey",
            },
        )
        for name, path in skills.items():
            with self.subTest(skill=name):
                data = frontmatter(path)
                self.assertEqual(data.get("name"), name)
                self.assertTrue(data.get("description"))
                self.assertTrue(data.get("argument-hint"))
                self.assertLessEqual(len(data["description"].encode()), 1024)

    def test_agent_resources_keep_supported_models_and_efforts(self):
        expected = {
            "worker": ("gpt-6.2-sol", "medium"),
            "reviewer": ("gpt-6.2-sol", "high"),
            "design-reviewer": ("gpt-6.2-sol", "high"),
            "plan-reviewer": ("gpt-6.2-sol", "high"),
            "spec-reviewer": ("gpt-6.2-sol", "high"),
            "style-reviewer": ("gpt-5.6-luna", "medium"),
            "tool-runner": ("gpt-5.6-luna", "low"),
        }
        agents = {path.stem: load_role(path) for path in ROLES.glob("*.toml")}
        self.assertEqual(set(agents), set(expected))
        mapping = json.loads((ROOT / "harnesses/mapping.json").read_text())
        codex_roles = mapping["codex"]["roles"]
        self.assertEqual(set(codex_roles), set(expected))
        for name, (model, effort) in expected.items():
            with self.subTest(role=name):
                role = agents[name]
                self.assertEqual(role["name"], name)
                self.assertTrue(role["instructions"])
                self.assertTrue(role["tools"])
                self.assertEqual(
                    set(role),
                    {"name", "description", "tools", "instructions"},
                )
                self.assertEqual(
                    (codex_roles[name]["model"], codex_roles[name]["effort"]),
                    (model, effort),
                )
                codex_form = load_role(ROOT / "harnesses/codex" / f"{name}.toml")
                self.assertEqual(
                    (codex_form["model"], codex_form["model_reasoning_effort"]),
                    (model, effort),
                )
                self.assertEqual(
                    codex_form["developer_instructions"], role["instructions"]
                )

    def test_resources_resolve_from_a_relocated_skill_path(self):
        with tempfile.TemporaryDirectory() as directory:
            relocated = Path(directory) / "installed plugin with spaces"
            shutil.copytree(
                ROOT, relocated, ignore=shutil.ignore_patterns("__pycache__")
            )
            skill = relocated / "skills/wrap-up/SKILL.md"
            self.assert_package_resources(skill, relocated)

    def test_resources_resolve_from_global_links_to_a_separate_package(self):
        with tempfile.TemporaryDirectory() as directory:
            installation = Path(directory) / "global skills with spaces"
            relocated = Path(directory) / "plugin cache with spaces" / "code-flow"
            shutil.copytree(
                ROOT, relocated, ignore=shutil.ignore_patterns("__pycache__")
            )
            installation.mkdir()
            for source in (relocated / "skills").iterdir():
                (installation / source.name).symlink_to(
                    source, target_is_directory=True
                )
            skill = installation / "plan-do" / "SKILL.md"
            self.assertTrue(skill.parent.is_symlink())
            self.assert_package_resources(skill, relocated)

    def assert_package_resources(self, skill, expected_package):
        package = skill.resolve(strict=True).parents[2]
        self.assertEqual(package, expected_package.resolve())
        files = (
            list(package.glob("skills/**/*.md"))
            + list(package.glob("references/**/*.md"))
            + list(package.glob("standards/*.md"))
            + list(package.glob("roles/*.toml"))
            + list(package.glob("harnesses/codex/*.toml"))
        )
        references = [
            (path, relative)
            for path in files
            for relative in RESOURCE.findall(path.read_text())
        ]
        self.assertTrue(references)
        for source, relative in references:
            with self.subTest(source=source.relative_to(package), resource=relative):
                resource = (package / relative).resolve(strict=True)
                self.assertTrue(resource.is_relative_to(package))
        for relative in (
            "scripts/role-profile.py",
            "skills/plan-new/scripts/plan.py",
            "skills/plan-new/scripts/run_state.py",
            "skills/project-rules/scripts/rules.py",
            "skills/spec-flow/scripts/spec-preflight.py",
            "skills/spec-new/scripts/claim-sweep.py",
            "skills/spec-list/scripts/spec-list.py",
        ):
            with self.subTest(script=relative):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import runpy, sys; runpy.run_path(sys.argv[1], run_name='packaging_probe')",
                        str(package / relative),
                    ],
                    cwd=skill.parent.parent,
                    text=True,
                    capture_output=True,
                    timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_relocated_resolver_returns_package_profiles_from_an_unrelated_directory(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            relocated = Path(directory) / "installed plugin with spaces"
            shutil.copytree(
                ROOT, relocated, ignore=shutil.ignore_patterns("__pycache__")
            )
            skills = Path(directory) / "global skill links"
            skills.mkdir()
            (skills / "plan-do").symlink_to(
                relocated / "skills/plan-do", target_is_directory=True
            )
            package = (skills / "plan-do/SKILL.md").resolve(strict=True).parents[2]
            canonical = load_role(ROLES / "reviewer.toml")
            for harness, model, effort in (
                ("codex", "gpt-6.2-sol", "high"),
                ("claude", "opus", "high"),
                ("pi", "openai/gpt-6.2-sol", "high"),
            ):
                with self.subTest(harness=harness):
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(package / "scripts/role-profile.py"),
                            "--harness",
                            harness,
                            "--role",
                            "reviewer",
                        ],
                        cwd=directory,
                        text=True,
                        capture_output=True,
                        timeout=20,
                        env=dict(os.environ, AGENTS_METRICS="off"),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    profile = json.loads(result.stdout)
                    self.assertEqual(profile["model"], model)
                    self.assertEqual(profile["effort"], effort)
                    self.assertEqual(profile["effort_policy"], "explicit")
                    self.assertEqual(
                        profile["instructions"],
                        canonical["instructions"],
                    )

    def test_relocated_resolver_blocks_missing_canonical_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            relocated = Path(directory) / "incomplete plugin with spaces"
            shutil.copytree(
                ROOT, relocated, ignore=shutil.ignore_patterns("roles", "__pycache__")
            )
            skill = relocated / "skills/plan-do/SKILL.md"
            package = skill.resolve(strict=True).parents[2]
            result = subprocess.run(
                [
                    sys.executable,
                    str(package / "scripts/role-profile.py"),
                    "--harness",
                    "codex",
                    "--role",
                    "reviewer",
                ],
                cwd=directory,
                text=True,
                capture_output=True,
                timeout=20,
                env=dict(os.environ, AGENTS_METRICS="off"),
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(
                json.loads(result.stdout), {"error": "no canonical roles found"}
            )


if __name__ == "__main__":
    unittest.main()
