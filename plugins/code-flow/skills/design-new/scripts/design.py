#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

PACKAGE_ROOT = Path(__file__).resolve().parents[3]


def _load_package_helper(module_name, filename):
    spec = importlib.util.spec_from_file_location(
        module_name, PACKAGE_ROOT / "scripts" / filename
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_repository = _load_package_helper("code_flow_repository_helper", "repository.py")
git_toplevel = _repository.git_toplevel
is_openspec_repo = _repository.is_openspec_repo
_markdown_fences = _load_package_helper(
    "code_flow_markdown_fences", "markdown_fences.py"
)


OPENSPEC_REFUSAL = (
    "repository contains an openspec directory; the native OpenSpec workflow owns "
    f"planning there — use it or {PACKAGE_ROOT / 'skills' / 'spec-flow' / 'SKILL.md'}"
)


REQUIRED_SECTIONS = (
    "Problem",
    "Solution",
    "User stories",
    "Decisions",
    "Testing",
    "Out of scope",
)

SECTION_ORDER = (
    "Problem",
    "Solution",
    "User stories",
    "Decisions",
    "Testing",
    "Out of scope",
    "Open questions",
)

SECTION_HEADING = re.compile(r"^##\s+(.+?)\s*$")
STORY_LINE = re.compile(
    r"^\s*(\d+)\.\s+As\s+an?\s+(.+?),\s+I\s+want\s+(.+?),\s+so\s+that\s+(.+?)\s*$"
)
NUMBERED_LINE = re.compile(r"^\s*(\d+)\.\s+(.*)$")
BACKTICK_TOKEN = re.compile(r"`([^`\n]+)`")
ANCHOR = re.compile(r"`([^`\n]+):(\d+)`\s*(?:\"([^\"]+)\"|'([^']+)')")


@dataclass
class Diagnostic:
    code: str
    message: str
    story: Optional[int] = None
    path: Optional[str] = None


def _mask_fences(lines):
    visible = dict(_markdown_fences.unfenced_lines(lines))
    return [visible.get(number) for number in range(1, len(lines) + 1)]


def _invalid_story_item(number, line):
    numbered = NUMBERED_LINE.match(line)
    return {
        "id": int(numbered.group(1)) if numbered else None,
        "line": number,
        "raw": line.strip(),
        "valid": False,
    }


def _parse_story_item(number, line):
    match = STORY_LINE.match(line)
    if not match:
        return _invalid_story_item(number, line)
    story_id = int(match.group(1))
    actor = match.group(2).strip()
    feature = match.group(3).strip()
    benefit = match.group(4).strip()
    if story_id < 1 or not actor or not feature or not benefit:
        return _invalid_story_item(number, line)
    return {
        "id": story_id,
        "actor": actor,
        "feature": feature,
        "benefit": benefit,
        "line": number,
        "valid": True,
    }


def _parse_story_items(section_lines):
    return [
        _parse_story_item(number, line)
        for number, line in section_lines
        if line.strip()
    ]


def parse_design(path):
    with open(path, "r", encoding="utf-8-sig") as handle:
        text = handle.read()
    lines = _mask_fences(text.splitlines())
    title = None
    preamble = []
    sections = {}
    duplicates = []
    current = None
    for number, line in enumerate(lines, start=1):
        if line is None:
            continue
        heading = SECTION_HEADING.match(line)
        if heading:
            current = heading.group(1)
            if current in sections:
                duplicates.append(current)
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append((number, line))
            continue
        if title is None and line.startswith("# "):
            title = line[2:].strip()
            continue
        preamble.append((number, line))
    story_items = _parse_story_items(sections.get("User stories", []))
    return {
        "path": str(path),
        "title": title,
        "raw": text,
        "preamble": preamble,
        "sections": sections,
        "duplicate_sections": duplicates,
        "stories": sorted({item["id"] for item in story_items if item["valid"]}),
        "story_items": story_items,
    }


def design_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _dedup(diagnostics):
    seen = set()
    unique = []
    for diagnostic in diagnostics:
        key = (diagnostic.code, diagnostic.message, diagnostic.story, diagnostic.path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(diagnostic)
    return unique


def _check_stories(design, diagnostics):
    if "User stories" not in design["sections"]:
        return
    items = design["story_items"]
    if not items:
        diagnostics.append(
            Diagnostic("missing_story_id", "## User stories contains no stories")
        )
        return
    for item in items:
        if not item["valid"]:
            diagnostics.append(
                Diagnostic(
                    "story_format",
                    f"line {item['line']}: story must match `N. As an? <actor>, I want <feature>, so that <benefit>` with ID >= 1",
                    story=item["id"],
                )
            )
    ids = [item["id"] for item in items if item["id"] is not None and item["id"] >= 1]
    id_set = set(ids)
    missing = set(range(1, max(ids) + 1)) - id_set if ids else set()
    for number in sorted(missing):
        diagnostics.append(
            Diagnostic(
                "missing_story_id",
                f"story {number} is missing from the numbering",
                story=number,
            )
        )
    seen = set()
    for story_id in ids:
        if story_id in seen:
            diagnostics.append(
                Diagnostic(
                    "duplicate_story_id",
                    f"story {story_id} is declared more than once",
                    story=story_id,
                )
            )
        seen.add(story_id)


def _check_line_tokens(number, line, diagnostics):
    anchor_spans = []
    for match in ANCHOR.finditer(line):
        anchor_spans.append((match.start(), match.end()))
        diagnostics.append(
            Diagnostic(
                "anchor_in_design",
                f"line {number}: plan-form anchor `{match.group(1)}:{match.group(2)}` is not allowed in a design",
                path=match.group(1),
            )
        )
    for match in BACKTICK_TOKEN.finditer(line):
        if any(start <= match.start() < end for start, end in anchor_spans):
            continue
        token = match.group(1)
        if "/" in token and not any(c.isspace() for c in token):
            diagnostics.append(
                Diagnostic(
                    "path_in_design",
                    f"line {number}: `{token}` looks like a path; designs must stay path-free outside fenced snippets",
                    path=token,
                )
            )


def validate_design(design):
    diagnostics = []
    for name in REQUIRED_SECTIONS:
        if name not in design["sections"]:
            diagnostics.append(
                Diagnostic("missing_section", f"## {name} section is missing")
            )
    for name in design["duplicate_sections"]:
        diagnostics.append(
            Diagnostic("duplicate_section", f"## {name} section appears more than once")
        )
    present_order = [name for name in design["sections"] if name in SECTION_ORDER]
    expected_order = [name for name in SECTION_ORDER if name in design["sections"]]
    if present_order != expected_order:
        diagnostics.append(
            Diagnostic(
                "section_order",
                "sections must appear in the canonical order: "
                + ", ".join(SECTION_ORDER),
            )
        )
    _check_stories(design, diagnostics)
    for number, line in design.get("preamble", []):
        _check_line_tokens(number, line, diagnostics)
    for lines in design["sections"].values():
        for number, line in lines:
            _check_line_tokens(number, line, diagnostics)
    return [asdict(d) for d in _dedup(diagnostics)]


def _openspec_diagnostics(repository):
    if not is_openspec_repo(repository):
        return []
    openspec_path = os.path.join(os.path.realpath(repository), "openspec")
    return [
        asdict(Diagnostic("openspec_project", OPENSPEC_REFUSAL, path=openspec_path))
    ]


def _emit(payload):
    print(json.dumps(payload, indent=2))


def _fail(code, message):
    print(json.dumps({"error": {"code": code, "message": message}}), file=sys.stderr)
    return 2


def _load(design_path):
    try:
        return parse_design(design_path), design_sha256(design_path), None
    except OSError as exc:
        return None, None, _fail("io_error", f"cannot read {design_path}: {exc}")
    except UnicodeDecodeError as exc:
        return None, None, _fail("io_error", f"cannot decode {design_path}: {exc}")


def cmd_validate(design_path):
    parsed, sha256, exit_code = _load(design_path)
    if exit_code is not None:
        return exit_code
    repository = git_toplevel(os.path.dirname(os.path.abspath(design_path)))
    diagnostics = _openspec_diagnostics(repository)
    diagnostics.extend(validate_design(parsed))
    _emit({"design": design_path, "sha256": sha256, "diagnostics": diagnostics})
    return 0 if not diagnostics else 1


def cmd_digest(design_path):
    try:
        sha256 = design_sha256(design_path)
    except OSError as exc:
        return _fail("io_error", f"cannot read {design_path}: {exc}")
    repository = git_toplevel(os.path.dirname(os.path.abspath(design_path)))
    openspec = _openspec_diagnostics(repository)
    if openspec:
        _emit({"design": design_path, "diagnostics": openspec})
        return 1
    _emit({"design": design_path, "sha256": sha256})
    return 0


def main(argv):
    if not argv:
        return _fail("usage", "a command is required: validate, digest")
    command, rest = argv[0], argv[1:]
    if command == "validate" and len(rest) == 1:
        return cmd_validate(rest[0])
    if command == "digest" and len(rest) == 1:
        return cmd_digest(rest[0])
    return _fail("usage", f"unknown usage: design.py {' '.join(argv)}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
