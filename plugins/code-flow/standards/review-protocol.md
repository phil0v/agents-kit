# Shared review protocol

This protocol owns scope selection and workflow overrides when a standalone reference differs.

Resolve `<package>` from the caller's absolute package root; the references are internal resources, not separately installed skills. A routing hand-off names the corresponding bundled review reference in the dispatch table.

## Scope and comparison

A scope the caller named — paths, a commit, a range, a branch, or the uncommitted work — is the scope: honor it exactly, and a named range keeps its supplied endpoints. Read the repository instructions and run `git status --porcelain` before resolving the comparison, and inspect the staged, unstaged, and untracked state before inferring scope from a branch. For uncommitted work, inspect both staged and unstaged changes with `git diff HEAD -- <paths>` and read the scoped untracked files directly; neither command shows them. A single commit means its introduced changes: its parent comparison, or the root-commit form when it has no parent. On an unborn branch, inspect the staged additions and the scoped untracked files without assuming HEAD exists.

For a named committed change with existing local edits, inspect the original diff plus the caller's separately recorded workflow edits; unrelated changes stay context.

With no explicit scope and local changes, review the uncommitted work. With a clean tree, resolve the default comparison branch in this order: `refs/remotes/origin/HEAD`, then `origin/main`, `origin/master`, `main`, `master`; a target branch passed as the argument sets the base instead. State the resolved comparison before reviewing its merge-base diff against HEAD. Validate a named branch instead of silently substituting another one: a named branch that is not a ref is reported, never replaced. No base and a clean tree → say so and stop. When no scope is supplied and no local change identifies the task, report what is missing and stop. An unresolved scope, a missing required reference, unreadable evidence, or an incomplete result is reported as blocked or incomplete, never as a clean verdict; a clean or empty diff alone does not prove every requested file was inspected.

```bash
base=""
for ref in "$(git symbolic-ref --short -q refs/remotes/origin/HEAD < /dev/null)" refs/remotes/origin/HEAD origin/main origin/master main master; do
  [ -n "$ref" ] && git rev-parse --verify -q "$ref^{commit}" >/dev/null < /dev/null && base="$ref" && break
done
[ -n "$base" ] || { echo "no comparison base" >&2; exit 1; }
git --no-pager diff "$base"...HEAD -- . ':(exclude)*.lock' ':(exclude,glob)**/*-lock.json' ':(exclude,glob)**/pnpm-lock.yaml' < /dev/null
```

## Ownership

Honor the caller's exact scope and return contract. For workflow review, the bundled reviewer and style-reviewer TOML instructions own their return formats, read coverage, and acceptance evidence; they replace standalone reference output formats. The style-reviewer owns comments, naming, test shape, imports, and behavior-preserving simplification; the reviewer owns correctness, security, reliability, test quality, and acceptance. Use the named reference's substantive rules and severity bands for those responsibilities. A style finding belongs with the style-reviewer rather than a duplicate correctness finding.

## Scope guardrails

Review only the diff or the files explicitly requested; do not audit the tree. Referenced but unchanged files are context, and a contradiction between a changed file and one it references is in scope. Past ~50 files or ~2,000 changed lines, take the highest-risk first and say which were left out; never silently truncate. Under a grouped workflow, review every file in the assigned group without truncating; the parent workflow bounds group size and enforces complete scope coverage.

## Read-only execution

A review is read-only: inspect files and repository state, and return findings without applying fixes, formatting files, changing branches or the index, or creating commits; those belong to a separately authorized implementation task or to the workflow's authorized owners. Existing tests are evidence: run them only when the user or the calling workflow explicitly includes execution in the review; otherwise inspect them and report the limit. Suggested code in the response is permitted. Read across groups for context while anchoring findings in the assigned files. The caller retains coverage, acceptance, retry, and commit gates.

## Verify in context

Read every assigned diff and each scoped untracked file. Batch independent searches and reads: issue every independent read, grep and glob in one call — serialized single-file reads are the slowest part of a review, and nothing needs one file's contents to choose the next. Read around each suspicious hunk, not just the diff, and confirm the issue is reachable and not already mitigated by the framework, a library or the surrounding code. Inspect surrounding code and callers only as needed to establish a reachable finding; open referenced unchanged files as context, not additional audit scope. Stop once every finding you intend to write has a line you can cite; a finding you cannot point at a line for is not a finding. Drop what does not survive, silently.

Retain the caller's requirements and acceptance criteria with their sources. Mark each criterion met with evidence, unmet, or blocked, and distinguish static evidence from a passing test result. If no criteria were supplied, say so rather than inventing requirements. If criteria or a plan are supplied, report added behavior that no criterion or plan step asks for. A scope-creep finding is `[acceptance]`, Major, and names the added code location and the exceeded criteria or plan scope.

## Comments

Comment noise is a reportable finding, not a style preference. The standard is the **Comments** section of [code style](code-style.md), all of it — its not-earned list and its earned cases alike, so a comment it allows (`// 8 MiB` on `1 << 23`) is allowed here. Type hints that duplicate an existing annotation (`@param`/`@return` duplicating a native type hint, JSDoc types duplicating a TypeScript annotation) are not earned either. The fix is deletion, or a rename or extraction making it redundant; say which.

Each reference assigns the band for a comment finding through its own severity table.

## Findings format

Number findings as follows; each reference's own severity bands, verdict line, and stack-specific rules stay authoritative, and workflow reviewers replace this format with their TOML return contract. Follow the selected reference's result format unless the caller supplies a more specific return contract; include assigned-file coverage when requested.

- Past 10 findings, add a one-line index after the verdict line.
- Number from 1, ordered by severity band, highest first. One issue per number, except that findings in one file share a number when they sit in the reference's lowest reported band or are comment findings banded by its severity table.
- Every Critical and Major carries a code snippet or a concrete pointer, cites both sides when it is a contradiction, and names the path or input that triggers it; paths and line numbers are accurate relative to the diff.
- One finding per root cause: no duplicate findings for one root cause, no preamble, no restatement of the task, no closing summary.
- No material issues → say so briefly and name one or two things done well.

A finding needs an actual file and line, the triggering input or path, and a concrete consequence; a contradiction needs evidence from both sides. Report a missing dependency, unreadable file, unresolved requirement, or incomplete inspection as a limitation rather than a clean verdict.

````markdown
**[N] Severity | File: path/to/file (line X)**
What is wrong, why it matters, and the input or path that triggers it.
````

Add a `suggestion` block where the finding leaves the correction open: the block holds the replacement text, and the finding's own words stay in the finding.
