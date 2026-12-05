<!-- flow:title -->
# Review protocol
<!-- /flow:title -->
<!-- flow-alt:title -->
# Shared review protocol

This protocol owns scope selection and workflow overrides when a standalone reference differs.

Resolve `<package>` from the caller's absolute package root; the references are internal resources, not separately installed skills. A routing hand-off names the corresponding bundled review reference in the dispatch table.
<!-- /flow-alt:title -->

## Scope and comparison

<!-- flow:scope-run -->
A scope the caller named — paths, a commit, a range, a branch, or the uncommitted work — is the scope: honor it exactly, and a named range keeps its supplied endpoints. Read the repository instructions and run `git status --porcelain` before resolving the comparison. Then get the scope from `scripts/review-scope.py` in the code-reviewer skill directory, the directory of its `SKILL.md`. Run it with `python3` from the repository root, or give `--repo PATH`. It writes one JSON manifest to stdout and changes no file. Select the flags from the scope:

- Uncommitted work → `--worktree`, the default when you give no mode flag. It includes staged, unstaged, and untracked files, and it works on an unborn branch.
- A single commit → `--commit <sha>`. It compares the commit with its parent, or with the empty tree for a root commit.
- A range → `--from <start> --to <end>` with the supplied endpoints. It compares the merge-base of the two refs with `<end>`.
- A branch → `--from <base> --to HEAD`, where `<base>` is the comparison branch that the next rules resolve.
- Named paths → add them as pathspecs after the flags. They narrow every mode. A named file with no diff is listed as `reviewable` with zero line counts.
- Skipped trees → add each skip-list entry of the selected reference that the defaults do not cover, such as `dist/`, `.next/`, `var/`, or Doctrine proxies, as an `--exclude PATTERN`. The manifest then marks those files `excluded`, and they do not go into a bundle.

A non-zero exit means that the scope did not resolve: Git failed, or a pathspec matches no change and no file. Report the stderr message as blocked and do not review.
<!-- /flow:scope-run -->
<!-- flow-alt:scope-run -->
A scope the caller named — paths, a commit, a range, a branch, or the uncommitted work — is the scope: honor it exactly, and a named range keeps its supplied endpoints. Read the repository instructions and run `git status --porcelain` before resolving the comparison, and inspect the staged, unstaged, and untracked state before inferring scope from a branch. For uncommitted work, inspect both staged and unstaged changes with `git diff HEAD -- <paths>` and read the scoped untracked files directly; neither command shows them. A single commit means its introduced changes: its parent comparison, or the root-commit form when it has no parent. On an unborn branch, inspect the staged additions and the scoped untracked files without assuming HEAD exists.
<!-- /flow-alt:scope-run -->

<!-- flow:edits -->
<!-- /flow:edits -->
<!-- flow-alt:edits -->
For a named committed change with existing local edits, inspect the original diff plus the caller's separately recorded workflow edits; unrelated changes stay context.
<!-- /flow-alt:edits -->

With no explicit scope and local changes, review the uncommitted work. With a clean tree, resolve the default comparison branch in this order: `refs/remotes/origin/HEAD`, then `origin/main`, `origin/master`, `main`, `master`; a target branch passed as the argument sets the base instead. State the resolved comparison before reviewing its merge-base diff against HEAD. Validate a named branch instead of silently substituting another one: a named branch that is not a ref is reported, never replaced. No base and a clean tree → say so and stop. When no scope is supplied and no local change identifies the task, report what is missing and stop. An unresolved scope, a missing required reference, unreadable evidence, or an incomplete result is reported as blocked or incomplete, never as a clean verdict; a clean or empty diff alone does not prove every requested file was inspected.

<!-- flow:base -->
<!-- /flow:base -->
<!-- flow-alt:base -->

```bash
base=""
for ref in "$(git symbolic-ref --short -q refs/remotes/origin/HEAD < /dev/null)" refs/remotes/origin/HEAD origin/main origin/master main master; do
  [ -n "$ref" ] && git rev-parse --verify -q "$ref^{commit}" >/dev/null < /dev/null && base="$ref" && break
done
[ -n "$base" ] || { echo "no comparison base" >&2; exit 1; }
git --no-pager diff "$base"...HEAD -- . ':(exclude)*.lock' ':(exclude,glob)**/*-lock.json' ':(exclude,glob)**/pnpm-lock.yaml' < /dev/null
```
<!-- /flow-alt:base -->

## Ownership

<!-- flow:ownership -->
Read [code design](<package>/standards/code-design.md>) and [code style](<package>/standards/code-style.md>) before judging their respective categories. Read [test quality](<package>/standards/test-quality.md>) when the diff includes application code, infrastructure or config code, or tests; skip it only on pure AI agent-configuration diffs routed to [agent configuration review](<package>/standards/agent-config.md>) with no test files. Read [Go conventions](<package>/standards/golang.md>) only for Go code or `go.mod`. Standalone application review reports actionable style issues as 🔵 Style; agent configuration review retains its own Minor band for comment noise. When a calling workflow separates the style pass from correctness review, leave style to that pass and test quality with correctness. Design findings use the named design section's severity band. Acceptance failures are Major and tagged `[acceptance]`; configuration findings without a Tag column use their category name as the tag. Preserve the selected reference's specific category tags and stricter stack constraints.
<!-- /flow:ownership -->
<!-- flow-alt:ownership -->
Honor the caller's exact scope and return contract. For workflow review, the bundled reviewer and style-reviewer TOML instructions own their return formats, read coverage, and acceptance evidence; they replace standalone reference output formats. The style-reviewer owns comments, naming, test shape, imports, and behavior-preserving simplification; the reviewer owns correctness, security, reliability, test quality, and acceptance. Use the named reference's substantive rules and severity bands for those responsibilities. A style finding belongs with the style-reviewer rather than a duplicate correctness finding.
<!-- /flow-alt:ownership -->

## Scope guardrails

<!-- flow:guardrails -->
Review only the files in the manifest from `scripts/review-scope.py`; do not audit the tree. Referenced but unchanged files are context, and a contradiction between a changed file and one it references is in scope.

- Review the manifest `bundles` in order, `bundle-1` first. Read every file of a bundle before you start the next bundle. Bundles hold only `reviewable` files. The script limits each bundle with `--max-files` (default 12) and `--max-lines` (default 1500), and a file larger than the line limit gets a bundle of its own.
- Do not open, read, or diff a `blocked` file. An `excluded` file is out of review.
- Report coverage per bundle: give each bundle `id` as reviewed or not reviewed, and the `coverage` counts of the manifest.
- Report each bundle that you did not review and each `blocked` file, with its matched pattern, as a limitation. Never report them as a clean verdict, and never truncate silently.
<!-- /flow:guardrails -->
<!-- flow-alt:guardrails -->
Review only the diff or the files explicitly requested; do not audit the tree. Referenced but unchanged files are context, and a contradiction between a changed file and one it references is in scope. Past ~50 files or ~2,000 changed lines, take the highest-risk first and say which were left out; never silently truncate. Under a grouped workflow, review every file in the assigned group without truncating; the parent workflow bounds group size and enforces complete scope coverage.
<!-- /flow-alt:guardrails -->

## Read-only execution

A review is read-only: inspect files and repository state, and return findings without applying fixes, formatting files, changing branches or the index, or creating commits; those belong to a separately authorized implementation task or to the workflow's authorized owners. Existing tests are evidence: run them only when the user or the calling workflow explicitly includes execution in the review; otherwise inspect them and report the limit. Suggested code in the response is permitted.<!-- flow:gates --><!-- /flow:gates --><!-- flow-alt:gates --> Read across groups for context while anchoring findings in the assigned files. The caller retains coverage, acceptance, retry, and commit gates.<!-- /flow-alt:gates -->

## Verify in context

<!-- flow:read -->Read the diff of each manifest `reviewable` file with the command for the mode: uncommitted work `git diff HEAD -- <path>` (on an unborn branch, read the whole file, or `git show :<path>` when the file is not in the worktree); a commit `git diff <sha>^ <sha> -- <path>` (for a root commit, `git show <sha> -- <path>`); a range or a branch `git diff <from>...<to> -- <path>`. Read the whole file when it has no diff: an untracked file, which `git status --porcelain` shows as `??`, or a named file with zero line counts. The script does not detect renames, so a renamed file is one deleted file and one added file.<!-- /flow:read --><!-- flow-alt:read -->Read every assigned diff and each scoped untracked file.<!-- /flow-alt:read --> Batch independent searches and reads: issue every independent read, grep and glob in one call — serialized single-file reads are the slowest part of a review, and nothing needs one file's contents to choose the next. Read around each suspicious hunk, not just the diff, and confirm the issue is reachable and not already mitigated by the framework, a library or the surrounding code. Inspect surrounding code and callers only as needed to establish a reachable finding; open referenced unchanged files as context, not additional audit scope. Stop once every finding you intend to write has a line you can cite; a finding you cannot point at a line for is not a finding. Drop what does not survive, silently.

<!-- flow:reflect -->
Before you write the output, check each drafted finding again against the code:

- Line drift: the cited path and line still point at the code that the finding describes.
- Reachability: an input or path reaches the code.
- Mitigation: the framework, a library, or the surrounding code does not already prevent the issue.
- Duplicate root cause: no other drafted finding has the same root cause. Merge the duplicates into one finding.

Correct a finding that drifted. Drop a finding that fails a check.
<!-- /flow:reflect -->

Retain the caller's requirements and acceptance criteria with their sources. Mark each criterion met with evidence, unmet, or blocked, and distinguish static evidence from a passing test result. If no criteria were supplied, say so rather than inventing requirements. If criteria or a plan are supplied, report added behavior that no criterion or plan step asks for. A scope-creep finding is `[acceptance]`, Major, and names the added code location and the exceeded criteria or plan scope.

## Comments

Comment noise is a reportable finding, not a style preference. The standard is the **Comments** section of [code style](<package>/standards/code-style.md>), all of it — its not-earned list and its earned cases alike, so a comment it allows (`// 8 MiB` on `1 << 23`) is allowed here. Type hints that duplicate an existing annotation (`@param`/`@return` duplicating a native type hint, JSDoc types duplicating a TypeScript annotation) are not earned either. The fix is deletion, or a rename or extraction making it redundant; say which.

Each reference assigns the band for a comment finding through its own severity table.

## Findings format

Number findings as follows; each reference's own severity bands, verdict line, and stack-specific rules stay authoritative<!-- flow:return --><!-- /flow:return --><!-- flow-alt:return -->, and workflow reviewers replace this format with their TOML return contract<!-- /flow-alt:return -->. Follow the selected reference's result format unless the caller supplies a more specific return contract; include assigned-file coverage when requested.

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
