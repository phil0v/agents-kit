#!/usr/bin/env python3
import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_STANDARDS = "standards"
FLOW_TARGET_DIR = "plugins/code-flow/standards"
QUALITY_PACKAGE = "plugins/code-quality"
QUALITY_SKILL_DIR = f"{QUALITY_PACKAGE}/skills/code-reviewer"
QUALITY_REFERENCES_DIR = f"{QUALITY_SKILL_DIR}/references"
QUALITY_SKILL = f"{QUALITY_SKILL_DIR}/SKILL.md"
CANON_LINK = re.compile(r"\]\(<package>/standards/([a-z-]+\.md)>\)")
LEFTOVER_CANON_LINK = re.compile(r"\]\(<package>/standards/")
MARKER = re.compile(r"<!-- (/?)flow(-alt)?:([a-z-]+) -->")
LEFTOVER_MARKER = re.compile(r"<!-- /?flow")
STEP_HEADING = re.compile(r"^(\*\*Step )(\d+)( — )", re.MULTILINE)
PROTOCOL = "`<package>/standards/review-protocol.md`"
SCOPE_STEP = (
    "**Step 1 — Resolve scope**\n\n"
    f"Follow the scope and comparison rules in {PROTOCOL}."
)
FLOW_HEADER = f"Read {PROTOCOL} before this reference. Resolve `<package>` from the dispatch context.\n\n## Routing\n\n"
WORKFLOW_ONLY = {"flow_header": True, "step_offset": 1, "alt": {"scope": SCOPE_STEP}}
HOMES = {
    "agent-config.md": (
        f"{FLOW_TARGET_DIR}/agent-config.md",
        f"{QUALITY_REFERENCES_DIR}/agent-config.md",
    ),
    "code-design.md": (
        f"{FLOW_TARGET_DIR}/code-design.md",
        f"{QUALITY_REFERENCES_DIR}/code-design.md",
    ),
    "code-reviewer.md": (f"{FLOW_TARGET_DIR}/code-reviewer.md", QUALITY_SKILL),
    "code-style.md": (
        f"{FLOW_TARGET_DIR}/code-style.md",
        f"{QUALITY_REFERENCES_DIR}/code-style.md",
    ),
    "frontend.md": (
        f"{FLOW_TARGET_DIR}/frontend.md",
        f"{QUALITY_REFERENCES_DIR}/frontend.md",
    ),
    "golang.md": (
        f"{FLOW_TARGET_DIR}/golang.md",
        f"{QUALITY_REFERENCES_DIR}/golang.md",
    ),
    "jvm.md": (
        f"{FLOW_TARGET_DIR}/jvm.md",
        f"{QUALITY_REFERENCES_DIR}/jvm.md",
    ),
    "python.md": (
        f"{FLOW_TARGET_DIR}/python.md",
        f"{QUALITY_REFERENCES_DIR}/python.md",
    ),
    "review-protocol.md": (
        f"{FLOW_TARGET_DIR}/review-protocol.md",
        f"{QUALITY_REFERENCES_DIR}/review-protocol.md",
    ),
    "symfony.md": (
        f"{FLOW_TARGET_DIR}/symfony.md",
        f"{QUALITY_REFERENCES_DIR}/symfony.md",
    ),
    "test-quality.md": (
        f"{FLOW_TARGET_DIR}/test-quality.md",
        f"{QUALITY_REFERENCES_DIR}/test-quality.md",
    ),
}
SPECS = {
    "agent-config.md": WORKFLOW_ONLY,
    "code-design.md": {},
    "code-reviewer.md": WORKFLOW_ONLY,
    "code-style.md": {},
    "frontend.md": WORKFLOW_ONLY,
    "golang.md": {},
    "jvm.md": {},
    "python.md": {},
    "review-protocol.md": {},
    "symfony.md": WORKFLOW_ONLY,
    "test-quality.md": {},
}
FLOW, STANDALONE = "flow", "standalone"


class SyncError(ValueError):
    pass


class Region:
    def __init__(self, name, alt, start, end, line_start):
        self.name = name
        self.alt = alt
        self.start = start
        self.end = end
        self.content_start = end
        self.content_end = start
        self.block = line_start
        self.children = []


def parse(text, source):
    root = Region(None, False, 0, len(text), False)
    root.content_start, root.content_end = 0, len(text)
    stack = [root]
    for match in MARKER.finditer(text):
        closing, alt, name = match.groups()
        if not closing:
            line_start = match.start() == 0 or text[match.start() - 1] == "\n"
            stack.append(
                Region(name, bool(alt), match.start(), match.end(), line_start)
            )
            continue
        if len(stack) == 1:
            raise SyncError(f"{source}: {match.group(0)} has no opening marker")
        region = stack.pop()
        expected = f"flow{('-alt' if region.alt else '')}:{region.name}"
        if region.name != name or region.alt != bool(alt):
            raise SyncError(f"{source}: {match.group(0)} closes {expected}")
        line_end = match.end() == len(text) or text[match.end()] == "\n"
        if region.block and text[region.end : region.end + 1] == "\n" and line_end:
            region.content_start = min(region.end + 1, match.start())
            region.content_end = max(region.content_start, match.start() - 1)
            region.end = min(match.end() + 1, len(text))
        else:
            region.block = False
            region.content_start, region.content_end, region.end = (
                region.end,
                match.start(),
                match.end(),
            )
        stack[-1].children.append(region)
    if len(stack) > 1:
        orphan = stack[-1]
        raise SyncError(
            f"{source}: flow{('-alt' if orphan.alt else '')}:{orphan.name} region is not closed"
        )
    return root


def check_pairs(region, source, seen=None):
    local_plain = set()
    seen = set() if seen is None else seen
    for child in region.children:
        marker = f"flow{('-alt' if child.alt else '')}:{child.name}"
        if marker in seen:
            raise SyncError(f"{source}: duplicate {marker} region")
        seen.add(marker)
        if not child.alt:
            local_plain.add(child.name)
        elif child.name not in local_plain:
            raise SyncError(
                f"{source}: flow-alt:{child.name} has no flow:{child.name} region"
            )
        check_pairs(child, source, seen)
    return local_plain


def emit(region, text, variant, alts, source):
    out = []
    pos = region.content_start
    pairs = {child.name for child in region.children if child.alt}
    if region.name is None:
        plain = {child.name for child in region.children if not child.alt}
        for identifier in alts:
            if identifier not in plain:
                raise SyncError(
                    f"{source}: expected exactly one flow:{identifier} region, found 0"
                )
    for child in region.children:
        out.append(text[pos : child.start])
        pos = child.end
        content = ""
        if not child.alt:
            if variant == FLOW and child.name in alts:
                content = alts[child.name]
            elif variant == FLOW and child.name in pairs:
                pair = next(
                    p for p in region.children if p.alt and p.name == child.name
                )
                content = emit(pair, text, variant, alts, source)
            elif variant == STANDALONE:
                content = emit(child, text, variant, alts, source)
        out.append(f"{content}\n" if content and child.block else content)
    out.append(text[pos : region.content_end])
    return "".join(out)


def render(name, spec, repo_root):
    source = repo_root / CANONICAL_STANDARDS / name
    canon = source.read_text(encoding="utf-8")
    alts = spec.get("alt", {})
    plain = check_pairs(parse(canon, name), name)
    for identifier in alts:
        if identifier not in plain:
            raise SyncError(
                f"{name}: expected exactly one flow:{identifier} region, found 0"
            )
    offset = spec.get("step_offset", 0)
    shifted = offset_steps(canon, offset)
    workflow = squeeze(emit(parse(shifted, name), shifted, FLOW, alts, name))
    standalone = squeeze(emit(parse(canon, name), canon, STANDALONE, alts, name))
    for variant, rendered in (("flow", workflow), ("standalone", standalone)):
        leftover = LEFTOVER_MARKER.search(rendered)
        if leftover is not None:
            raise SyncError(
                f"{name}: unresolved marker {leftover.group(0)} in the {variant} render"
            )
    if spec.get("flow_header"):
        workflow = FLOW_HEADER + workflow
    flow_target, quality_target = HOMES[name]
    return {
        flow_target: lay(flow_target, workflow, name),
        quality_target: lay(quality_target, standalone, name),
    }


def squeeze(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def offset_steps(text, offset):
    return STEP_HEADING.sub(
        lambda match: f"{match[1]}{int(match[2]) + offset}{match[3]}", text
    )


def lay(relative, text, source):
    def rewrite(match):
        name = match.group(1)
        if name not in HOMES:
            raise SyncError(
                f"{source}: unknown standard {name} in a <package>/standards/ link"
            )
        target = (
            HOMES[name][0] if relative.startswith(FLOW_TARGET_DIR) else HOMES[name][1]
        )
        return f"]({posixpath.relpath(target, posixpath.dirname(relative))})"

    rewritten = CANON_LINK.sub(rewrite, text)
    if LEFTOVER_CANON_LINK.search(rewritten) is not None:
        raise SyncError(f"{source}: malformed <package>/standards/ link")
    return rewritten


RULE_ID_RE = re.compile(r"\b((?:DESIGN|TEST|STYLE|PY|GO|JVM)(?:-[A-Z]+)+-\d+)\b")


def _build_rules_index(rendered, target_dir):
    index = {}
    prefix = f"{target_dir}/"
    for relative, content in sorted(rendered.items()):
        if not relative.startswith(prefix) or not relative.endswith(".md"):
            continue
        std_name = posixpath.basename(relative)
        sections = []
        current_heading = "Overview"
        current_lines = []

        def flush():
            body = "\n".join(current_lines).strip()
            if body:
                sections.append(
                    {
                        "heading": current_heading,
                        "rule_ids": sorted(set(RULE_ID_RE.findall(body))),
                        "bytes": len(body.encode("utf-8")),
                    }
                )

        for line in content.splitlines():
            if line.startswith("## "):
                flush()
                current_heading = line[3:].strip()
                current_lines = []
            else:
                current_lines.append(line)
        flush()
        index[std_name] = sections
    return json.dumps(index, indent=2, ensure_ascii=True, sort_keys=True) + "\n"


def render_all(repo_root=REPO_ROOT):
    canon_dir = repo_root / CANONICAL_STANDARDS
    if not canon_dir.is_dir():
        raise SyncError(f"canon directory not found: {canon_dir}")
    spec_names = set(SPECS)
    home_names = set(HOMES)
    if home_names != spec_names:
        diff = sorted(home_names ^ spec_names)
        raise SyncError(f"HOMES and SPECS mismatch: {', '.join(diff)}")
    canon_names = {path.name for path in canon_dir.glob("*.md")}
    unmapped = sorted(canon_names - spec_names)
    if unmapped:
        raise SyncError(f"unmapped canonical standard: {', '.join(unmapped)}")
    missing = sorted(spec_names - canon_names)
    if missing:
        raise SyncError(f"missing canonical standard: {', '.join(missing)}")
    rendered = {}
    for name, spec in sorted(SPECS.items()):
        rendered.update(render(name, spec, repo_root))
    rendered[f"{FLOW_TARGET_DIR}/rules-index.json"] = _build_rules_index(
        rendered, FLOW_TARGET_DIR
    )
    rendered[f"{QUALITY_REFERENCES_DIR}/rules-index.json"] = _build_rules_index(
        rendered, QUALITY_REFERENCES_DIR
    )
    return rendered


def is_managed_path(directory):
    if directory in (FLOW_TARGET_DIR, QUALITY_REFERENCES_DIR):
        return lambda path: path.suffix == ".md" or path.name == "rules-index.json"
    if directory == QUALITY_SKILL_DIR:
        return lambda path: path.name == "SKILL.md"
    raise SyncError(f"unmanaged target directory: {directory}")


def sync_group(target_dir, label, rendered, check, is_managed):
    stale = []
    if not check:
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename, content in sorted(rendered.items()):
            (target_dir / filename).write_text(content, encoding="utf-8")
        print(f"{label}: wrote {len(rendered)} files")
    else:
        for filename, content in sorted(rendered.items()):
            target = target_dir / filename
            if not target.is_file() or target.read_text(encoding="utf-8") != content:
                stale.append(os.path.relpath(target, REPO_ROOT))
    if target_dir.is_dir():
        for target in sorted(target_dir.iterdir()):
            if target.is_file() and is_managed(target) and target.name not in rendered:
                if check:
                    stale.append(os.path.relpath(target, REPO_ROOT))
                else:
                    target.unlink()
                    print(
                        f"removed unmatched file: {os.path.relpath(target, REPO_ROOT)}",
                        file=sys.stderr,
                    )
    return stale


def main():
    parser = argparse.ArgumentParser(
        description="Regenerate review standards in both plugins or check them without writing",
        allow_abbrev=False,
    )
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    try:
        rendered = render_all()
        groups = {}
        for relative, content in rendered.items():
            directory, filename = posixpath.split(relative)
            groups.setdefault(directory, {})[filename] = content
        targets = [
            (
                REPO_ROOT / directory,
                "flow standards" if directory == FLOW_TARGET_DIR else directory,
                files,
                is_managed_path(directory),
            )
            for directory, files in sorted(groups.items())
        ]
    except (ValueError, OSError) as error:
        print(json.dumps({'error': str(error)}), file=sys.stderr)
        sys.exit(2)
    stale = []
    for target_dir, label, files, is_managed in targets:
        stale.extend(sync_group(target_dir, label, files, check, is_managed))
    if stale:
        print("stale standards:", *sorted(stale), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
