#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FLOW_PACKAGE = REPO_ROOT / "plugins/code-flow"
CANONICAL_ROLES = REPO_ROOT / "roles"
FORMS_DIR = FLOW_PACKAGE / "harnesses"
FORMS_PACKAGES = {"antigravity": REPO_ROOT / "plugins/agy-agents"}
FORM_FIELDS = {"claude": "effort", "pi": "thinking"}

_FLOW_SCRIPTS = str(FLOW_PACKAGE / "scripts")
if _FLOW_SCRIPTS not in sys.path:
    sys.path.insert(0, _FLOW_SCRIPTS)

import native_agent_forms  # noqa: E402
from _role_profiles import RoleProfiles  # noqa: E402


def scalar(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def render_frontmatter(fields, body):
    lines = ["---"]
    lines += [f"{key}: {value}" for key, value in fields]
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body.strip("\n") + "\n"


def render_role(profile, harness, config):
    fields = [
        ("name", scalar(profile["name"])),
        ("description", scalar(profile["description"])),
    ]
    if profile["model"] != "runtime-default":
        fields.append(("model", scalar(profile["model"])))
    if profile['effort_policy'] == 'explicit':
        fields.append((FORM_FIELDS[harness], scalar(profile['effort'])))
    if 'tools' in profile:
        fields.append(("tools", ", ".join(profile['tools'])))
    for key, value in config.get("frontmatter_defaults", {}).items():
        fields.append((key, scalar(value)))
    return render_frontmatter(fields, profile["instructions"])


def render_antigravity(profile):
    fields = [
        (key, scalar(value))
        for key, value in native_agent_forms.antigravity_fields(profile)
    ]
    return render_frontmatter(fields, profile["instructions"])


def render_empryo(role, capabilities):
    fields = [
        (key, ", ".join(value) if key == "tools" else scalar(value))
        for key, value in native_agent_forms.empryo_fields(role, capabilities)
    ]
    return render_frontmatter(fields, role["instructions"])


def render_opencode(role):
    fields = [
        (key, scalar(value)) for key, value in native_agent_forms.opencode_fields(role)
    ]
    return render_frontmatter(fields, role["instructions"])


def render_gigacode(profile):
    lines = ["---"]
    for key, value in native_agent_forms.gigacode_fields(profile):
        if isinstance(value, list):
            lines.append(f"{key}:")
            lines.extend(f"  - {item}" for item in value)
        else:
            lines.append(f"{key}: {scalar(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + profile["instructions"].strip("\n") + "\n"


def toml_multiline(text):
    has_disallowed_ctrl = any(ord(ch) < 32 and ch not in ("\n", "\t") for ch in text)
    if not has_disallowed_ctrl and "'''" not in text and not text.endswith("'"):
        return f"'''\n{text}'''"
    escaped = text.replace("\\", "\\\\").replace('"""', '""\\"').replace("\r", "\\r")
    if escaped.endswith('"'):
        escaped = escaped[:-1] + '\\"'
    return f'"""\n{escaped}"""'


def render_codex(profile):
    lines = [
        f'name = {scalar(profile["name"])}',
        f'description = {scalar(profile["description"])}',
        f'model = {scalar(profile["model"])}',
        f'model_reasoning_effort = {scalar(profile["effort"])}',
        f'developer_instructions = {toml_multiline(profile["instructions"])}',
    ]
    return "\n".join(lines) + "\n"


def encoded(rendered):
    return {filename: text.encode() for filename, text in rendered.items()}


def sync_directory(target_dir, label, rendered, check, is_managed):
    stale = []
    if not check:
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename, content in sorted(rendered.items()):
            (target_dir / filename).write_bytes(content)
        print(f"{label}: wrote {len(rendered)} forms")
    else:
        for filename, content in sorted(rendered.items()):
            target = target_dir / filename
            if not target.is_file() or target.read_bytes() != content:
                stale.append(os.path.relpath(target, REPO_ROOT))
    if target_dir.is_dir():
        for target in sorted(target_dir.iterdir()):
            if target.is_file() and is_managed(target) and target.name not in rendered:
                if check:
                    stale.append(os.path.relpath(target, REPO_ROOT))
                else:
                    target.unlink()
                    print(
                        f"removed unmatched form: {os.path.relpath(target, REPO_ROOT)}",
                        file=sys.stderr,
                    )
    return stale


def main():
    parser = argparse.ArgumentParser(
        description="Regenerate agent forms or check them without writing.",
        allow_abbrev=False,
    )
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    try:
        profiles = RoleProfiles(FLOW_PACKAGE, roles_root=CANONICAL_ROLES)
        capabilities = native_agent_forms.role_capabilities(profiles)
        codex_rendered = encoded(
            {
                f"{name}.toml": render_codex(profiles.resolve("codex", name))
                for name in profiles.roles
            }
        )
        targets = [
            (
                FLOW_PACKAGE / "roles",
                "roles",
                {
                    path.name: path.read_bytes()
                    for path in CANONICAL_ROLES.glob("*.toml")
                },
                lambda path: path.suffix == ".toml",
            ),
            (
                FLOW_PACKAGE / "harnesses" / "codex",
                "codex",
                codex_rendered,
                lambda path: path.suffix == ".toml",
            ),
        ]
        for harness in sorted(FORM_FIELDS):
            config = profiles.harnesses[harness]
            rendered = encoded(
                {
                    f"{name}.md": render_role(
                        profiles.resolve(harness, name), harness, config
                    )
                    for name in profiles.roles
                }
            )
            targets.append(
                (
                    FORMS_DIR / harness,
                    harness,
                    rendered,
                    lambda path: path.suffix == ".md",
                )
            )
        for client, renderer in (
            (
                'antigravity',
                lambda name: render_antigravity(profiles.resolve('antigravity', name)),
            ),
            (
                'empryo',
                lambda name: render_empryo(profiles.roles[name], capabilities[name]),
            ),
            (
                'gigacode',
                lambda name: render_gigacode(profiles.resolve('gigacode', name)),
            ),
            ('opencode', lambda name: render_opencode(profiles.roles[name])),
        ):
            rendered = encoded(
                {
                    native_agent_forms.form_filename(name, client): renderer(name)
                    for name in profiles.roles
                }
            )
            targets.append(
                (
                    native_agent_forms.form_dir(
                        FORMS_PACKAGES.get(client, FLOW_PACKAGE), client
                    ),
                    client,
                    rendered,
                    lambda path, client=client: native_agent_forms.is_managed_form(
                        path, client
                    ),
                )
            )
    except (ValueError, OSError) as error:
        print(json.dumps({'error': str(error)}), file=sys.stderr)
        sys.exit(2)
    stale = []
    for target_dir, label, rendered, is_managed in targets:
        stale.extend(sync_directory(target_dir, label, rendered, check, is_managed))
    if stale:
        print("stale agent forms:", *stale, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
