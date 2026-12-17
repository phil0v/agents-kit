#!/usr/bin/env python3
import argparse
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple, Optional


def _load_package_helper(module_name, filename):
    here = Path(__file__).resolve().parent
    package_root = here.parents[2]
    spec = importlib.util.spec_from_file_location(
        module_name, package_root / "scripts" / filename
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_repository = _load_package_helper("code_flow_repository_helper", "repository.py")
iter_text_lines = _repository.iter_text_lines

EXIT_CONFIRMED = 0
EXIT_UNCONFIRMED = 1
EXIT_USAGE = 2
ARTIFACTS = ("proposal.md", "design.md", "tasks.md")
SNIPPET_LIMIT = 120
ANCHOR = re.compile(r"`([^`\n]+?):(\d+)(?:-(\d+))?`\s*(?:\"([^\"]*)\"|'([^']*)')?")
INVENTORY = re.compile(r"`new ([A-Za-z_][A-Za-z0-9_]*)\(")
ATTRIBUTE = "#["
BACKTICK = re.compile(r"`([^`\n]+)`")
TASK_LINE = re.compile(r"^\s*[-*+]\s+\[[ xX]\]\s*(.*)$")
TASK_ID = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+")
LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")
URI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
FILE_EXTENSION = re.compile(r"\.([A-Za-z][A-Za-z0-9]*)$")
PATH_EXTENSIONS = frozenset(
    (
        "bash c cc cfg cjs conf cpp cs css csv dist env go gradle h hcl hpp html"
        " ini java js json jsx kt lock lua md mjs neon php pl properties proto"
        " ps1 py rb rs rst scss sh sql svelte swift tf toml ts tsx twig txt vue"
        " xml yaml yml zsh"
    ).split()
)
INTRODUCING_VERB = re.compile(
    r"\b(?:creat(?:e|es|ed|ing)|add(?:s|ed|ing)?|new|introduc(?:e|es|ed|ing)"
    r"|generat(?:e|es|ed|ing))\b(?:\s+[^\s`]+){0,3}\s+$",
    re.IGNORECASE,
)
NEW_MARKER = re.compile(r"^\s*\(new\)", re.IGNORECASE)
SCENARIO = re.compile(r"^####\s+Scenario:\s*(.*?)\s*$")
HEADING = re.compile(r"^#{1,4}\s")
THEN_BULLET = re.compile(r"^\s*[-*+]\s+\**\s*THEN\b")
PATH_NOT_FOUND = "anchor path not found"
LINE_OUT_OF_RANGE = "line out of range"
SNIPPET_MISMATCH = "snippet not on cited line"
ATTRIBUTE_WITHOUT_ANCHOR = "attribute claim without confirming anchor"
TASK_ORDER = "task {earlier} references {path} before task {later} introduces it"
FIXTURE_WITHOUT_ANCHOR = "scenario {name} has no assertion anchor in THEN"


class Anchor(NamedTuple):
    path: str
    start: int
    end: int
    snippet: str
    artifact: str
    line: int
    resolved_path: Optional[str]
    error: Optional[str]

    @property
    def key(self):
        return (self.resolved_path, self.start)

    @property
    def label(self):
        if self.start == self.end:
            return f"{self.path}:{self.start}"
        return f"{self.path}:{self.start}-{self.end}"


class TaskReference(NamedTuple):
    line: int
    task_id: str
    path: str
    text: str


class InventoryToken:
    def __init__(self, name, artifact, line, snippet):
        self.name = name
        self.artifact = artifact
        self.line = line
        self.snippet = snippet
        self.anchors = set()
        self.labels = {}


def parse_arguments(argv):
    parser = argparse.ArgumentParser(
        prog="claim-sweep.py",
        description=(
            "Check the factual claims of one OpenSpec change against source. "
            "Families: anchor (cited file:line and snippet), attribute (lines with #[) "
            "and inventory (new Class( counts) always run; task-order always runs "
            "and flags a tasks.md task that names a path missing from the repository "
            "before the task that creates it (a create, add, new, introduce or "
            "generate verb before the path, or a (new) marker after it); fixture runs "
            "only with --check-fixtures. "
            "Exit 0 when every claim is confirmed, 1 when a claim is unconfirmed, "
            "2 on a usage error. The JSON report is printed on stdout."
        ),
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="repository of record: anchor paths resolve against it first, and its "
        "text files outside openspec/ are counted for inventory claims",
    )
    parser.add_argument(
        "--change",
        required=True,
        help="change directory holding proposal.md, design.md, tasks.md and specs/",
    )
    parser.add_argument(
        "--report",
        help="also write the JSON report to this path; the path must stay outside "
        "--repo, --change and every --root",
    )
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        metavar="PATH",
        help="extra anchor root, repeatable, for example a vendor directory; "
        "anchors resolve against each root after --repo, and the root's text files "
        "are counted for inventory claims",
    )
    parser.add_argument(
        "--check-fixtures",
        action="store_true",
        help="also run the fixture family: every #### Scenario: block in specs/ "
        "must have a THEN bullet with a backticked token or anchor; off by default",
    )
    return parser.parse_args(argv)


def exit_usage_error(message):
    print(f"claim-sweep: {message}", file=sys.stderr)
    sys.exit(EXIT_USAGE)


def report_containment_error(report, bases):
    report_real = os.path.realpath(report)
    for label, base in bases:
        base_real = os.path.realpath(base)
        try:
            inside = os.path.commonpath([report_real, base_real]) == base_real
        except ValueError:
            inside = False
        if inside:
            return (
                f"--report {report}: the path is inside {label} {base}; write the "
                "report outside the repository of record, for example to a "
                "temporary directory"
            )
    return None


def truncate(text):
    text = text.strip()
    return text if len(text) <= SNIPPET_LIMIT else text[: SNIPPET_LIMIT - 1] + "…"


def spec_files(change):
    specs = change / "specs"
    if specs.is_dir():
        return sorted(path for path in specs.rglob("*.md") if path.is_file())
    return []


def artifact_files(change):
    files = [change / name for name in ARTIFACTS]
    files.extend(spec_files(change))
    return [path for path in files if path.is_file()]


def read_lines(path):
    try:
        metadata = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        return None
    with open(path, "rb") as source:
        content = source.read()
    if b"\0" in content:
        return None
    return content.decode("utf-8", errors="replace").splitlines()


def looks_like_path(token):
    if URI_SCHEME.match(token):
        return False
    if "/" in token:
        return True
    extension = FILE_EXTENSION.search(token)
    return extension is not None and extension.group(1).lower() in PATH_EXTENSIONS


def resolve_anchor_path(path, repo, roots):
    if os.path.isabs(path) or ".." in path.split("/") or path.startswith("~"):
        return None
    for base in (repo, *roots):
        candidate = os.path.join(base, path)
        if os.path.isfile(candidate):
            return os.path.realpath(candidate)
    return None


def check_anchor(match, artifact, line_number, repo, roots, cache):
    path, start_text, end_text, double, single = match.groups()
    start = int(start_text)
    end = int(end_text) if end_text is not None else start
    snippet = next((group for group in (double, single) if group is not None), "")
    resolved_path = resolve_anchor_path(path, repo, roots)
    error = None
    if resolved_path is None:
        error = PATH_NOT_FOUND
    else:
        if resolved_path not in cache:
            cache[resolved_path] = read_lines(resolved_path)
        lines = cache[resolved_path]
        if lines is None or start < 1 or end < start or end > len(lines):
            error = LINE_OUT_OF_RANGE
        elif snippet and snippet not in "\n".join(lines[start - 1 : end]):
            error = SNIPPET_MISMATCH
    return Anchor(
        path, start, end, snippet, artifact, line_number, resolved_path, error
    )


def anchor_claim(anchor, line_text):
    return {
        "family": "anchor",
        "artifact": anchor.artifact,
        "line": anchor.line,
        "snippet": truncate(line_text),
        "anchor": anchor.label,
        "status": "unconfirmed" if anchor.error else "confirmed",
        "detail": anchor.error or "",
    }


def attribute_claim(artifact, line_number, line_text, confirmed):
    return {
        "family": "attribute",
        "artifact": artifact,
        "line": line_number,
        "snippet": truncate(line_text),
        "anchor": "",
        "status": "confirmed" if confirmed else "unconfirmed",
        "detail": "" if confirmed else ATTRIBUTE_WITHOUT_ANCHOR,
    }


def backticked_paths(text):
    for match in BACKTICK.finditer(text):
        token = LINE_SUFFIX.sub("", match.group(1).strip()).rstrip("/")
        if token and not re.search(r"[\s<>]", token) and looks_like_path(token):
            yield token, match


def task_references(text):
    found = []
    for token, _ in backticked_paths(text):
        if token not in found:
            found.append(token)
    return found


def introduced_paths(text):
    return {
        token
        for token, match in backticked_paths(text)
        if INTRODUCING_VERB.search(text[: match.start()])
        or NEW_MARKER.match(text[match.end() :])
    }


def task_order_claim(reference, introducer):
    return {
        "family": "task-order",
        "artifact": "tasks.md",
        "line": reference.line,
        "snippet": truncate(reference.text),
        "anchor": reference.path,
        "status": "unconfirmed",
        "detail": TASK_ORDER.format(
            earlier=reference.task_id, path=reference.path, later=introducer.task_id
        ),
    }


def task_order_claims(repo, lines):
    references = []
    introducers = {}
    for number, text in enumerate(lines or [], start=1):
        match = TASK_LINE.match(text)
        if match is None:
            continue
        body = match.group(1)
        id_match = TASK_ID.match(body)
        task_id = id_match.group(1) if id_match else f"line {number}"
        task = [
            TaskReference(number, task_id, path, text) for path in task_references(body)
        ]
        references.extend(task)
        introduced = introduced_paths(body)
        for reference in task:
            if reference.path in introduced:
                introducers.setdefault(reference.path, reference)
    return [
        task_order_claim(reference, introducers[reference.path])
        for reference in references
        if reference.path in introducers
        and reference.line < introducers[reference.path].line
        and resolve_anchor_path(reference.path, repo, ()) is None
    ]


def scenario_blocks(lines):
    current = None
    block = []
    for number, text in enumerate(lines or [], start=1):
        match = SCENARIO.match(text)
        if match is not None:
            if current is not None:
                yield (*current, block)
            current = (number, match.group(1), text)
            block = []
        elif current is None:
            continue
        elif HEADING.match(text):
            yield (*current, block)
            current = None
        else:
            block.append(text)
    if current is not None:
        yield (*current, block)


def fixture_claim(artifact, number, name, header, anchored):
    return {
        "family": "fixture",
        "artifact": artifact,
        "line": number,
        "snippet": truncate(header),
        "anchor": name,
        "status": "confirmed" if anchored else "unconfirmed",
        "detail": "" if anchored else FIXTURE_WITHOUT_ANCHOR.format(name=name),
    }


def fixture_claims(change):
    claims = []
    for path in spec_files(change):
        artifact = os.path.relpath(str(path), str(change))
        for number, name, header, block in scenario_blocks(read_lines(path)):
            anchored = any(
                BACKTICK.search(text) for text in block if THEN_BULLET.match(text)
            )
            claims.append(fixture_claim(artifact, number, name, header, anchored))
    return claims


def artifact_lines(change):
    for path in artifact_files(change):
        lines = read_lines(path)
        artifact = os.path.relpath(str(path), str(change))
        for number, text in enumerate(lines or [], start=1):
            yield artifact, number, text


def sweep_artifacts(repo, change, roots):
    claims = []
    tokens = {}
    cache = {}
    for artifact, number, text in artifact_lines(change):
        anchors = [
            check_anchor(match, artifact, number, repo, roots, cache)
            for match in ANCHOR.finditer(text)
            if looks_like_path(match.group(1))
            or resolve_anchor_path(match.group(1), repo, roots) is not None
        ]
        claims.extend(anchor_claim(anchor, text) for anchor in anchors)
        confirmed = [anchor for anchor in anchors if anchor.error is None]
        for match in INVENTORY.finditer(text):
            name = match.group(1)
            token = tokens.get(name)
            if token is None:
                token = tokens[name] = InventoryToken(
                    name, artifact, number, truncate(text)
                )
            token.anchors.update(anchor.key for anchor in confirmed)
            token.labels.update({anchor.key: anchor.label for anchor in confirmed})
        if ATTRIBUTE in text:
            claims.append(attribute_claim(artifact, number, text, bool(confirmed)))
    return claims, list(tokens.values())


def location_label(resolved_path, base, repo):
    repo_root = os.path.realpath(repo)
    inside = os.path.commonpath([resolved_path, repo_root]) == repo_root
    relative = os.path.relpath(resolved_path, repo_root if inside else base)
    return relative.replace(os.sep, "/")


def text_locations(base, repo, seen, excluded):
    for relpath, lines in iter_text_lines(str(base)):
        resolved_path = os.path.realpath(os.path.join(str(base), relpath))
        if resolved_path in seen or resolved_path.startswith(excluded):
            continue
        seen.add(resolved_path)
        yield resolved_path, location_label(resolved_path, base, repo), lines


def _git_grep_occurrences(base, repo, needle, pattern, excluded):
    if not (base / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(base), "grep", "-n", "-I", "-F", "--untracked", needle],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode not in (0, 1):
        return None
    occurrences = {}
    if proc.returncode == 0 and proc.stdout:
        for raw_line in os.fsdecode(proc.stdout).splitlines():
            parts = raw_line.split(":", 2)
            if len(parts) < 3:
                continue
            relpath, line_str, text = parts
            resolved_path = os.path.realpath(os.path.join(str(base), relpath))
            if resolved_path.startswith(excluded):
                continue
            if pattern.search(text):
                number = int(line_str)
                occurrences[(resolved_path, number)] = (
                    f"{location_label(resolved_path, base, repo)}:{number}"
                )
    return occurrences


def occurrence_index(repo, roots, change):
    seen = set()
    excluded = tuple(
        os.path.realpath(str(path)) + os.sep for path in (change, repo / "openspec")
    )
    files = list(text_locations(repo, repo, seen, excluded))
    for root in roots:
        files.extend(text_locations(root, repo, seen, excluded))
    return files


def count_occurrences(files, name, repo=None, roots=(), change=None):
    pattern = re.compile(r"\bnew " + re.escape(name) + r"\(")
    if repo is not None and not roots and (repo / ".git").exists():
        excluded = tuple(
            os.path.realpath(str(path)) + os.sep for path in (change, repo / "openspec")
        )
        fast = _git_grep_occurrences(repo, repo, f"new {name}(", pattern, excluded)
        if fast is not None:
            return fast
    if files is None:
        files = occurrence_index(repo, roots, change)
    occurrences = {}
    for resolved_path, label, lines in files:
        for number, text in enumerate(lines, start=1):
            if pattern.search(text):
                occurrences[(resolved_path, number)] = f"{label}:{number}"
    return occurrences


def inventory_claim(token, occurrences):
    named = {label for key, label in occurrences.items() if key in token.anchors}
    unnamed = [
        label
        for key, label in sorted(occurrences.items(), key=lambda item: item[1])
        if key not in token.anchors
    ]
    stray = sorted(token.labels[key] for key in token.anchors - set(occurrences))
    equal = len(unnamed) == 0 and not stray and len(token.anchors) == len(occurrences)
    detail = ""
    if not equal:
        parts = [
            f"inventory mismatch: new {token.name}( — "
            f"{len(token.anchors)} anchor(s), {len(occurrences)} occurrence(s)"
        ]
        if unnamed:
            parts.append(f"; unnamed: {', '.join(unnamed)}")
        if stray:
            parts.append(f"; anchor not an occurrence: {', '.join(stray)}")
        detail = "".join(parts)
    return {
        "family": "inventory",
        "artifact": token.artifact,
        "line": token.line,
        "snippet": token.snippet,
        "anchor": ", ".join(sorted(named)),
        "status": "confirmed" if equal else "unconfirmed",
        "detail": detail,
    }


def artifact_fingerprints(change):
    return {
        path.relative_to(change).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in artifact_files(change)
    }


def build_report(argv, repo, change, claims):
    unconfirmed = sum(1 for claim in claims if claim["status"] == "unconfirmed")
    return {
        "argv": list(argv),
        "repo": os.fspath(repo),
        "change": os.fspath(change),
        "artifact_sha256": artifact_fingerprints(change),
        "claims": claims,
        "summary": {
            "confirmed": len(claims) - unconfirmed,
            "unconfirmed": unconfirmed,
        },
    }


def write_report(path, report):
    try:
        with open(path, "w", encoding="utf-8") as target:
            json.dump(report, target, indent=2, ensure_ascii=False)
            target.write("\n")
    except OSError as error:
        exit_usage_error(f"--report {path}: {error.strerror}")


def run(argv):
    options = parse_arguments(argv)
    repo = Path(os.path.abspath(options.repo))
    change = Path(os.path.abspath(options.change))
    roots = [Path(os.path.abspath(root)) for root in options.root]
    for label, path in [
        ("--repo", repo),
        ("--change", change),
        *(("--root", root) for root in roots),
    ]:
        if not path.is_dir():
            exit_usage_error(f"{label} {path}: not a directory")
    if options.report:
        error = report_containment_error(
            options.report,
            (
                ("--repo", repo),
                ("--change", change),
                *(("--root", root) for root in roots),
            ),
        )
        if error is not None:
            exit_usage_error(error)
    claims, tokens = sweep_artifacts(repo, change, roots)
    claims.extend(task_order_claims(repo, read_lines(change / "tasks.md")))
    if options.check_fixtures:
        claims.extend(fixture_claims(change))
    if tokens:
        use_fast_grep = not roots and (repo / ".git").exists()
        files = None if use_fast_grep else occurrence_index(repo, roots, change)
        for token in tokens:
            if not token.anchors:
                continue
            claims.append(
                inventory_claim(
                    token,
                    count_occurrences(
                        files, token.name, repo=repo, roots=roots, change=change
                    ),
                )
            )
    report = build_report(argv, repo, change, claims)
    if options.report:
        write_report(options.report, report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return EXIT_UNCONFIRMED if report["summary"]["unconfirmed"] else EXIT_CONFIRMED


def main():
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
