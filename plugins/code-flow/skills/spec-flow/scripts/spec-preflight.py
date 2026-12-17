#!/usr/bin/env python3
import importlib.util
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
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
git_toplevel = _repository.git_toplevel

_openspec_metadata = _load_package_helper(
    "code_flow_openspec_metadata", "openspec_metadata.py"
)
is_draft = _openspec_metadata.is_draft


CHANGES = os.path.join("openspec", "changes")
METADATA_FILE = ".openspec.yaml"
PATH_COMPONENT = r"[A-Za-z0-9_.-]+"
PATH_TOKEN = re.compile(rf"`({PATH_COMPONENT}(?:/{PATH_COMPONENT})+)`")
REPO_ALIAS = re.compile(PATH_COMPONENT)
IMPORT_PATH = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2}/")
SIBLING_PATH = re.compile(r"^(?:\./)*\.\./")
REMOVAL_VERB = re.compile(
    r"\b(?:remove|removes|delete|deletes)\s+(?:the\s+)?(?:file\s+)?$", re.I
)
RENAME_VERB = re.compile(
    r"\b(?:rename|renames|move|moves)\s+(?:the\s+)?(?:file\s+)?$", re.I
)
RENAME_TARGET = re.compile(r"\s+(?:to|->)\s")
REMOVAL_JOINER = re.compile(r"(?:,\s+(?:and\s+|or\s+)?|\s+(?:and|or)\s+)")
DEFERRED_SECTION = re.compile(r"(?ms)^## Deferred.*?(?=^## |\Z)")
NAME_A_CHANGE = "name an open change under openspec/changes/, or nothing to list them"
FIX_ARTIFACTS = "fix the change's artifacts and rerun"
BASE_SPECS = "the base specs no longer take this delta — fix them and rerun"
BROKEN_CLI = "the openspec CLI is missing or broken — fix its install, not the change"
EXIT_USAGE = 2
EXIT_SEVERAL = 3
EXIT_NONE = 4
DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")
ARCHIVE_REFUSAL = "Archive would refuse this delta"


def usage(message=None):
    if message:
        print(message, file=sys.stderr)
    print(
        "usage: spec-preflight [--archive-verdict] [<change name> | <path to tasks.md>]",
        file=sys.stderr,
    )
    print(
        "       spec-preflight [--archive-verdict] --project-input <JSON> "
        "[--require-current-branch] <change name | tasks.md path>",
        file=sys.stderr,
    )
    print("       spec-preflight --batch-arguments < arguments.json", file=sys.stderr)
    sys.exit(EXIT_USAGE)


def unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key in JSON object")
    return fields


def reject_json_constant(_value):
    raise ValueError("nonstandard JSON constant")


class DeclaredRepo(NamedTuple):
    path: str
    branch: Optional[str]


class ProjectInput(NamedTuple):
    draft: bool
    repos: dict[str, DeclaredRepo]


class PreflightOptions(NamedTuple):
    change: Optional[str]
    project: Optional[ProjectInput]
    require_current_branch: bool
    archive_verdict: bool
    init_state: Optional[str] = None


def read_project_input(value):
    project = json.loads(
        value, object_pairs_hook=unique_object, parse_constant=reject_json_constant
    )
    if not isinstance(project, dict) or project.keys() - {"draft", "repos"}:
        raise ValueError("expected a JSON object with optional draft and repos keys")
    if not isinstance(project.get("draft", False), bool):
        raise ValueError("draft must be a boolean")
    repos = project.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("repos must be an object")
    declared = {}
    for alias, repo in repos.items():
        if alias in {".", ".."} or not REPO_ALIAS.fullmatch(alias):
            raise ValueError("repository aliases must be single path components")
        if (
            not isinstance(repo, dict)
            or "path" not in repo
            or repo.keys() - {"path", "branch"}
        ):
            raise ValueError(f"repo {alias}: expected a path and optional branch")
        path = repo["path"]
        if not isinstance(path, str) or not path or "\0" in path:
            raise ValueError(f"repo {alias}: path must be a nonempty path string")
        branch = repo.get("branch")
        if "branch" in repo and (
            not isinstance(branch, str)
            or not branch.strip()
            or not branch.isprintable()
        ):
            raise ValueError(
                f"repo {alias}: branch must be a nonempty printable string"
            )
        declared[alias] = DeclaredRepo(path, branch)
    return ProjectInput(draft=project.get("draft", False), repos=declared)


def parse_arguments(args):
    project = None
    argument = None
    init_state = None
    flags = set()
    args = iter(args)
    for arg in args:
        if not arg.startswith("-") and argument is None:
            argument = arg
            continue
        if arg not in {
            "--archive-verdict",
            "--require-current-branch",
            "--project-input",
            "--init-state",
        }:
            usage()
        if arg in flags and arg != "--archive-verdict":
            usage(f"duplicate option: {arg}")
        flags.add(arg)
        if arg == "--project-input":
            value = next(args, None)
            if value is None or value.startswith("--"):
                usage("--project-input requires inline JSON")
            try:
                project = read_project_input(value)
            except (ValueError, RecursionError) as error:
                usage(f"--project-input: {error}")
        elif arg == "--init-state":
            value = next(args, None)
            if value is None or value.startswith("--"):
                usage("--init-state requires a state file path")
            init_state = value
    strict = "--require-current-branch" in flags
    if strict and project is None:
        usage("--require-current-branch requires --project-input")
    if project is not None and not argument:
        usage("--project-input requires an explicit change")
    return PreflightOptions(
        change=argument,
        project=project,
        require_current_branch=strict,
        archive_verdict="--archive-verdict" in flags,
        init_state=init_state,
    )


def batch_arguments(args):
    try:
        if args != ["--batch-arguments"]:
            raise ValueError(
                "--batch-arguments cannot be combined with other CLI arguments"
            )
        document = json.load(sys.stdin)
        if not isinstance(document, dict) or set(document) != {
            "changes",
            "no_commit",
            "archive",
        }:
            raise ValueError("expected an object with changes, no_commit and archive")
        changes = document["changes"]
        if (
            not isinstance(changes, list)
            or not changes
            or any(
                not isinstance(change, str) or not change.strip() for change in changes
            )
        ):
            raise ValueError("changes must be a nonempty array of nonempty strings")
        if not isinstance(document["no_commit"], bool) or not isinstance(
            document["archive"], bool
        ):
            raise ValueError("no_commit and archive must be booleans")
    except (ValueError, OSError) as error:
        print(json.dumps({"error": "invalid_batch_arguments", "message": str(error)}))
        return EXIT_USAGE

    if len(changes) > 1 and document["no_commit"]:
        print(
            json.dumps(
                {
                    "error": "unsupported_batch_no_commit",
                    "message": "multiple changes require per-change commits; use separate --no-commit "
                    "invocations or request a different commit policy",
                }
            )
        )
        return 1
    document["archive_skipped"] = document["archive"] and document["no_commit"]
    print(json.dumps(document))
    return 0


class Failure(Exception):
    def __init__(self, message, detail=(), *, stop):
        super().__init__(message)
        self.message = message
        self.detail = list(detail)
        self.stop = stop


def read_checkout_git(checkout, *args):
    env = os.environ.copy()
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_IMPLICIT_WORK_TREE",
    ):
        env.pop(name, None)
    return subprocess.run(
        ["git", *args],
        cwd=checkout,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10,
    )


def resolve_repos(root, repos):
    resolved = {}
    for alias, repo in sorted(repos.items()):
        candidate = os.path.join(root, repo.path)
        try:
            result = read_checkout_git(candidate, "rev-parse", "--show-toplevel")
            top = os.fsdecode(result.stdout.removesuffix(b"\n"))
            checkout = os.path.realpath(candidate)
            if result.returncode == 0 and os.path.normcase(top) == os.path.normcase(
                checkout
            ):
                resolved[alias] = DeclaredRepo(checkout, repo.branch)
                continue
        except subprocess.TimeoutExpired:
            usage(
                f"--project-input: repo {alias}: Git timed out while checking the path"
            )
        except (OSError, ValueError):
            pass
        usage(f"--project-input: repo {alias}: path must point to a Git checkout root")
    return resolved


def current_branch(checkout, alias):
    stop = "inspect the declared Git checkout and rerun"
    try:
        result = read_checkout_git(checkout, "symbolic-ref", "--quiet", "HEAD")
    except subprocess.TimeoutExpired:
        raise Failure(f"branch: {alias} — Git timed out", stop=stop)
    except OSError:
        raise Failure(f"branch: {alias} — could not run Git", stop=stop)
    if result.returncode == 1:
        return None
    prefix = b"refs/heads/"
    ref = result.stdout.rstrip(b"\r\n")
    if result.returncode != 0 or not ref.startswith(prefix) or ref == prefix:
        raise Failure(f"branch: {alias} — could not read the current branch", stop=stop)
    return os.fsdecode(ref.removeprefix(prefix))


def check_branches(repos, strict):
    mismatched = []
    for alias, repo in repos.items():
        required = repo.branch
        if required is None:
            continue
        current = current_branch(repo.path, alias)
        print(f"branch: {alias} — current {current or 'detached'}, required {required}")
        if current != required:
            mismatched.append(alias)
    if strict and mismatched:
        raise Failure(
            f"branch: required branch not checked out in {', '.join(mismatched)}",
            stop="prepare the required branches and rerun",
        )


def read_metadata(change_dir):
    try:
        with open(os.path.join(change_dir, METADATA_FILE), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as error:
        raise Failure(
            f"change: cannot read {METADATA_FILE}: {error}",
            stop=FIX_ARTIFACTS,
        ) from error


def inside_directory(path, directory):
    real = os.path.realpath(path)
    directory_real = os.path.realpath(directory)
    try:
        return (
            real != directory_real
            and os.path.commonpath([real, directory_real]) == directory_real
        )
    except ValueError:
        return False


def archived_name(root, name):
    archive = os.path.join(root, CHANGES, "archive")
    if not os.path.isdir(archive):
        return None
    for entry in os.listdir(archive):
        if not os.path.isdir(os.path.join(archive, entry)):
            continue
        if DATE_PREFIX.sub("", entry) == name:
            return name
    return None


def resolve_name(root, name, changes_real):
    if (
        name in {".", "..", "archive"}
        or name.startswith(".")
        or "/" in name
        or "\\" in name
    ):
        if name == "archive":
            raise Failure("change: archive is not an active change", stop=NAME_A_CHANGE)
        raise Failure(f"change: {name} — invalid change name", stop=NAME_A_CHANGE)
    change_dir = os.path.join(root, CHANGES, name)
    if os.path.isfile(os.path.join(change_dir, "tasks.md")):
        if not inside_directory(change_dir, changes_real):
            raise Failure(
                f"change: {name} — symlinked outside openspec/changes/",
                stop=NAME_A_CHANGE,
            )
        if is_draft(read_metadata(change_dir)):
            raise Failure(
                f"change: {name} — draft, remove x-draft from "
                f"{os.path.join(CHANGES, name, METADATA_FILE)} to apply it",
                stop=NAME_A_CHANGE,
            )
        return name, os.path.join(CHANGES, name, "tasks.md")
    if archived_name(root, name) is not None:
        raise Failure(
            f"change: {name} — archived, under openspec/changes/archive/",
            stop=NAME_A_CHANGE,
        )
    if os.path.isdir(change_dir):
        raise Failure(
            f"change: {name} — no tasks.md under openspec/changes/{name}/",
            stop=NAME_A_CHANGE,
        )
    raise Failure(
        f"change: {name} — no directory under openspec/changes/", stop=NAME_A_CHANGE
    )


def resolve_path(root, argument, changes_real):
    root_real = os.path.realpath(root)
    relpath = os.path.relpath(os.path.realpath(argument), root_real)
    parts = relpath.split(os.sep)
    if len(parts) >= 3 and parts[0] == "openspec" and parts[1] == "changes":
        rest = parts[2:]
        if rest[0] == "archive":
            if len(rest) >= 2:
                name = DATE_PREFIX.sub("", rest[1])
                raise Failure(
                    f"change: {name} — archived, under openspec/changes/archive/",
                    stop=NAME_A_CHANGE,
                )
        elif len(rest) == 2 and rest[1] == "tasks.md":
            return resolve_name(root, rest[0], changes_real)
    raise Failure(
        f"change: {argument} — not a tasks.md under openspec/changes/",
        stop=NAME_A_CHANGE,
    )


def resolve(root, argument, changes_real):
    if "/" in argument or argument.endswith(".md"):
        return resolve_path(root, argument, changes_real)
    return resolve_name(root, argument, changes_real)


def discover(changes_dir):
    if not os.path.isdir(changes_dir):
        return []
    changes_real = os.path.realpath(changes_dir)
    pairs = []
    for name in os.listdir(changes_dir):
        if name in {".", "..", "archive"} or name.startswith("."):
            continue
        change_dir = os.path.join(changes_dir, name)
        tasks = os.path.join(change_dir, "tasks.md")
        if not os.path.isfile(tasks) or not inside_directory(change_dir, changes_real):
            continue
        if is_draft(read_metadata(change_dir)):
            continue
        pairs.append((name, os.path.join(CHANGES, name, "tasks.md")))
    return sorted(pairs)


def status_shaped(document):
    status = document.get("status")
    return isinstance(status, list) and all(
        isinstance(entry, dict) and "message" in entry for entry in status
    )


def items_shaped(document):
    items = document.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return False
    item = items[0]
    if not isinstance(item.get("valid"), bool):
        return False
    issues = item.get("issues", [])
    return isinstance(issues, list) and all(
        isinstance(issue, dict)
        and "level" in issue
        and "path" in issue
        and isinstance(issue.get("message"), str)
        for issue in issues
    )


def run_openspec(root, prefix, *args):
    try:
        return subprocess.run(
            ["openspec", *args],
            cwd=root,
            env=dict(os.environ, OPENSPEC_TELEMETRY="0"),
            timeout=30,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        raise Failure(f"{prefix}: openspec not found on PATH", stop=BROKEN_CLI)
    except subprocess.TimeoutExpired:
        raise Failure(f"{prefix}: openspec timed out", stop=BROKEN_CLI)
    except OSError as error:
        raise Failure(
            f"{prefix}: openspec could not run: {error.strerror}", stop=BROKEN_CLI
        )


def run_openspec_json(root, prefix, shaped, *args):
    result = run_openspec(root, prefix, *args)
    try:
        document = json.loads(result.stdout)
    except ValueError:
        document = None
    if isinstance(document, dict) and status_shaped(document):
        raise Failure(
            f"{prefix}: " + "; ".join(entry["message"] for entry in document["status"]),
            stop=FIX_ARTIFACTS,
        )
    if not isinstance(document, dict) or not shaped(document):
        lines = (result.stdout.splitlines() + result.stderr.splitlines())[:20]
        raise Failure(f"{prefix}: unreadable output", detail=lines, stop=BROKEN_CLI)
    return result, document


def run_validate(root, name):
    result, document = run_openspec_json(
        root,
        "validate",
        items_shaped,
        "validate",
        name,
        "--type",
        "change",
        "--strict",
        "--no-interactive",
        "--json",
    )
    items = document["items"]
    issues = items[0].get("issues", [])
    rendered = [
        f"validate: [{issue['level']}] {issue['path']}: {issue['message']}"
        for issue in issues
    ]
    errors = [issue for issue in issues if issue["level"] == "ERROR"]
    refused = any(issue["message"].startswith(ARCHIVE_REFUSAL) for issue in errors)
    if result.returncode != 0 or not items[0]["valid"] or errors:
        if not rendered:
            raise Failure(f"validate: exit {result.returncode}", stop=BROKEN_CLI)
        stop = BASE_SPECS if refused else FIX_ARTIFACTS
        raise Failure(rendered[0], detail=rendered[1:], stop=stop)
    return rendered


def print_validate(rendered):
    for line in rendered:
        print(line)
    print("validate: ok")


def check_validate(root, name):
    rendered = run_validate(root, name)
    print_validate(rendered)
    return rendered


def progress_shaped(document):
    progress = document.get("progress")
    return isinstance(progress, dict) and all(
        isinstance(progress.get(key), int) and not isinstance(progress.get(key), bool)
        for key in ("total", "complete")
    )


def run_progress(root, name):
    result, document = run_openspec_json(
        root,
        "tasks",
        progress_shaped,
        "instructions",
        "apply",
        "--change",
        name,
        "--json",
    )

    if result.returncode != 0:
        raise Failure(f"tasks: exit {result.returncode}", stop=BROKEN_CLI)

    progress = document["progress"]
    if progress["total"] == 0:
        raise Failure(
            f"tasks: {name} — no checkbox task in tasks.md", stop=FIX_ARTIFACTS
        )
    return progress["complete"], progress["total"]


def print_progress(complete, total):
    print(f"tasks: {complete}/{total} done")


def check_progress(root, name):
    complete, total = run_progress(root, name)
    print_progress(complete, total)
    return complete, total


def path_candidates(text):
    paths = set()
    for line in DEFERRED_SECTION.sub("", text).splitlines():
        removed_end = None
        for match in PATH_TOKEN.finditer(line):
            path = match.group(1)
            before = line[: match.start()]
            if REMOVAL_VERB.search(before) or (
                removed_end is not None
                and REMOVAL_JOINER.fullmatch(line[removed_end : match.start()])
            ):
                removed_end = match.end()
                continue
            if RENAME_VERB.search(before) and RENAME_TARGET.match(line, match.end()):
                continue
            paths.add(path)
    return sorted(paths)


def exists_in_checkout(checkout, path):
    absolute = os.path.join(checkout, path)
    return os.path.exists(absolute) and inside_directory(absolute, checkout)


def is_missing_reference(root, repos, fallback_checkout, path):
    first, relative = path.split("/", 1)
    declared = repos.get(first) if repos is not None else None
    if declared is not None:
        return not exists_in_checkout(declared.path, relative)
    if IMPORT_PATH.match(path) or ("/" not in relative and "." not in relative):
        return False
    if repos is None or SIBLING_PATH.match(path):
        return not os.path.exists(os.path.join(root, path))
    if exists_in_checkout(root, path):
        return False
    return fallback_checkout is None or not exists_in_checkout(fallback_checkout, path)


def check_paths(root, name, repos):
    texts = []
    for artifact in ("tasks.md", "design.md"):
        path = os.path.join(root, CHANGES, name, artifact)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    texts.append(f.read())
            except (OSError, UnicodeDecodeError) as error:
                raise Failure(
                    f"change: {name} — cannot read {artifact}: {error}",
                    stop=FIX_ARTIFACTS,
                ) from error
    planning_root = os.path.realpath(root) if repos is not None else root
    checkouts = {repo.path for repo in repos.values()} if repos is not None else set()
    fallback_checkout = next(iter(checkouts)) if len(checkouts) == 1 else None
    missing = [
        path
        for path in path_candidates("\n".join(texts))
        if is_missing_reference(planning_root, repos, fallback_checkout, path)
    ]
    for path in missing:
        print(f"missing: {path}")
    return missing


def render_archive_verdict(complete, total, validate_lines, missing):
    reasons = []
    if complete != total:
        reasons.append(f"{complete}/{total} tasks done")
    if validate_lines:
        reasons.append("validate warnings")
    if missing:
        reasons.append("missing paths")
    return f"archive: ask — {', '.join(reasons)}" if reasons else "archive: clean"


def stop_with(failure, archive_verdict_requested):
    if archive_verdict_requested:
        print("archive: stop")
    print(failure.message, file=sys.stderr)
    for line in failure.detail:
        print(line, file=sys.stderr)
    print(f"stop: {failure.stop}", file=sys.stderr)
    sys.exit(1)


TASK_CHECKBOX_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s+([A-Za-z0-9_.-]+)\b")


def _parse_tasks_for_state(tasks_path):
    tasks = {}
    if not os.path.isfile(tasks_path):
        return tasks
    with open(tasks_path, encoding="utf-8") as handle:
        for line in handle:
            match = TASK_CHECKBOX_RE.match(line)
            if match:
                checked, task_id = match.groups()
                tasks[task_id] = "done" if checked.lower() == "x" else "pending"
    return tasks


def _init_spec_state_for_change(root, name, state_file):
    spec_state_script = Path(__file__).resolve().parent / "spec_state.py"
    tasks_path = os.path.join(root, CHANGES, name, "tasks.md")
    tasks_map = _parse_tasks_for_state(tasks_path)
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(spec_state_script),
                "init",
                "--state-file",
                state_file,
                "--change",
                name,
                "--tasks",
                json.dumps(tasks_map),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as error:
        raise Failure(
            f"failed to initialize spec state at {state_file}: timed out",
            stop="fix --init-state path and rerun",
        ) from error
    if proc.returncode != 0:
        raise Failure(
            f"failed to initialize spec state at {state_file}: {proc.stdout or proc.stderr}",
            stop="fix --init-state path and rerun",
        )
    return state_file


def _change_capabilities(root, name):
    specs_dir = Path(root) / CHANGES / name / "specs"
    if not specs_dir.is_dir():
        return set()
    caps = set()
    for item in specs_dir.rglob("*.md"):
        if item.is_file():
            caps.add(item.relative_to(specs_dir).parent.as_posix())
    return caps


def _change_target_files(root, name):
    files = set()
    for artifact in ("tasks.md", "design.md"):
        path = os.path.join(root, CHANGES, name, artifact)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                files.update(path_candidates(handle.read()))
    return files


def check_parallel_safety(args):
    if args != ["--check-parallel-safety"]:
        print(
            json.dumps(
                {
                    "error": "invalid_parallel_safety_arguments",
                    "message": "--check-parallel-safety cannot be combined with other CLI arguments",
                }
            )
        )
        return EXIT_USAGE
    try:
        document = json.load(sys.stdin)
        if not isinstance(document, dict) or not isinstance(
            document.get("changes"), list
        ):
            raise ValueError("expected a JSON object with a changes array")
        raw_changes = document["changes"]
        if not raw_changes or not all(
            isinstance(item, str) and item.strip() for item in raw_changes
        ):
            raise ValueError("changes must be a nonempty array of nonempty strings")
        changes = [item.strip() for item in raw_changes]
    except (ValueError, OSError) as error:
        print(
            json.dumps(
                {"error": "invalid_parallel_safety_arguments", "message": str(error)}
            )
        )
        return EXIT_USAGE

    root = git_toplevel(os.getcwd())
    changes_real = os.path.realpath(os.path.join(root, CHANGES))
    resolved = []
    seen_names = set()
    for item in changes:
        try:
            name, _ = resolve(root, item, changes_real)
        except Failure as failure:
            print(
                json.dumps(
                    {
                        "error": "unresolved_change",
                        "change": item,
                        "message": failure.message,
                    }
                )
            )
            return EXIT_USAGE
        if name in seen_names:
            print(
                json.dumps(
                    {
                        "parallel_safe": False,
                        "conflicts": [{"type": "duplicate_change", "change": name}],
                    }
                )
            )
            return 1
        seen_names.add(name)
        resolved.append(
            (name, _change_capabilities(root, name), _change_target_files(root, name))
        )

    conflicts = []
    for i in range(len(resolved)):
        name_a, caps_a, files_a = resolved[i]
        for j in range(i + 1, len(resolved)):
            name_b, caps_b, files_b = resolved[j]
            cap_overlap = sorted(caps_a & caps_b)
            if cap_overlap:
                conflicts.append(
                    {
                        "type": "shared_capability",
                        "changes": [name_a, name_b],
                        "paths": cap_overlap,
                    }
                )
            file_overlap = sorted(files_a & files_b)
            if file_overlap:
                conflicts.append(
                    {
                        "type": "shared_target_file",
                        "changes": [name_a, name_b],
                        "paths": file_overlap,
                    }
                )
    report = {
        "parallel_safe": not conflicts,
        "changes": [name for name, _, _ in resolved],
        "conflicts": conflicts,
    }
    print(json.dumps(report))
    return 0 if not conflicts else 1


def main():
    args = sys.argv[1:]
    if "--batch-arguments" in args:
        sys.exit(batch_arguments(args))
    if "--check-parallel-safety" in args:
        sys.exit(check_parallel_safety(args))
    options = parse_arguments(args)

    root = git_toplevel(os.getcwd())
    changes_real = os.path.realpath(os.path.join(root, CHANGES))

    try:
        if options.change is not None:
            name, relpath = resolve(root, options.change, changes_real)
        else:
            pairs = discover(os.path.join(root, CHANGES))
            if not pairs:
                print(
                    "no open change under openspec/changes/ — name one", file=sys.stderr
                )
                sys.exit(EXIT_NONE)
            if len(pairs) > 1:
                for pair_name, pair_relpath in pairs:
                    print(f"{pair_name}\t{pair_relpath}")
                sys.exit(EXIT_SEVERAL)
            name, relpath = pairs[0]
        if options.project is not None and options.project.draft:
            raise Failure(
                f"change: {name} — draft in project input",
                stop="use a change that is not a project draft",
            )
        repos = (
            resolve_repos(root, options.project.repos)
            if options.project is not None
            else None
        )
        print(f"change: {name} — {relpath}")
        if repos is not None:
            check_branches(repos, options.require_current_branch)
        with ThreadPoolExecutor(max_workers=2) as executor:
            validate_future = executor.submit(run_validate, root, name)
            progress_future = executor.submit(run_progress, root, name)
            validate_lines = validate_future.result()
            print_validate(validate_lines)
            complete, total = progress_future.result()
            print_progress(complete, total)
        missing = check_paths(root, name, repos)
        if options.init_state:
            state_path = _init_spec_state_for_change(root, name, options.init_state)
            print(f"state_file: {state_path}")
    except Failure as failure:
        stop_with(failure, options.archive_verdict)

    if options.archive_verdict:
        print(render_archive_verdict(complete, total, validate_lines, missing))
    sys.exit(0)


if __name__ == "__main__":
    main()
