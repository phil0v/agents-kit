---
name: spec-flow
description: Implement one existing OpenSpec change, verify it, run wrap-up, and commit it, optionally archiving afterward. Use for requests to run a change through its full implementation workflow.
argument-hint: "[<change-or-tasks-path>] [--no-commit] [--archive] [--verify-regression]"
---

# Run one OpenSpec change

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references.

Read `<package>/references/dispatch.md` at that root. Use its `## Package resources` section to locate resources.

Follow the load-once and compaction rules in that section. Resolve each role for the active harness with `<package>/scripts/role-profile.py` as specified in `Effective profiles` in `<package>/references/dispatch.md`.

## Select the change

Accept one change name or its `openspec/changes/<name>/tasks.md` path. Accept only `--no-commit`, `--archive`, and `--verify-regression` as flags. When `--verify-regression` is active, pass it to `spec-step.py finish` (step 1.7) and `spec-step.py wrapup-prep` (step 2) (`Regression verification` in `<package>/references/checks.md`). If no change is given, use the project's declared source of draft status to list eligible active changes. If the project does not declare one, use no-argument preflight. Select the only eligible change or ask which to run. A batch always names its change.

## Preflight

Complete preflight before edits. In batch preflight-only mode, make no edits, do not prepare or switch branches, and do not start services. Return the resolved name, capability paths, branch requirements, live-check readiness, and any failures.

### Run the preflight script

From the planning repository's working directory, run `<package>/skills/spec-flow/scripts/spec-preflight.py` with `python3` and the selected change. No-argument discovery checks OpenSpec metadata only.

Read project instructions before selection and preflight. Read project-declared values from the source those instructions name, such as native metadata or a generated tool. If the project declares values, pass `--project-input '<JSON object>'` with the named change or its `tasks.md` path. The optional keys are `draft` (boolean) and `repos` (object). Each `repos` key is an alias whose value has `path` (an absolute or planning-root-relative Git root) and, if declared, `branch` (the exact necessary branch). Do not add a project-specific parser or committed configuration. Do not guess branch names or repository mappings.

Resolve alias-qualified artifact paths in the declared checkout. For an unqualified path, use the planning root if the path exists there, else the single execution checkout if there is one. With more than one execution checkout, ambiguous paths need a qualifier. Explicit sibling paths still work.

The script finds the change in `openspec/changes/`. It must have `tasks.md`. It excludes `archive/`, archived changes, and symlinks that lead outside `openspec/changes/`. It stops early on project `draft: true` or OpenSpec `x-draft`. It runs strict validation and the apply instructions from the planning root. It reports the current branch (or detached HEAD) and any necessary branch; it does not switch branches. Stop and show the evidence for a failed command, blocked apply state, unreadable result, or zero tasks.

| Exit code | Action |
| --- | --- |
| `0` | Use the resolved change. Keep the `change: <name> — <relpath>`, `validate: [<level>] …`, `tasks: <done>/<total> done`, and any `missing: <path>` lines. Keep validation warnings visible. |
| `1` | Stop. Show the script's stderr lines, with the `stop:` line last. |
| `2` | Report a usage error. |
| `3` | List the eligible changes and ask which to run. |
| `4` | Report that no open change exists. |

### Check integration and record the baseline

1. Find and read the generated `openspec-apply-change` and `openspec-verify-change` skills in the project's configured locations or skill catalog. With `--archive`, also find and read `openspec-archive-change`.
2. Confirm that `<package>/skills/wrap-up/SKILL.md` and the bundled `worker`, `reviewer`, `style-reviewer`, and `tool-runner` are present. Follow `Capability preflight` and `Role resources` in `<package>/references/dispatch.md`.
3. If an integration is missing, stop before artifact writes. Report the missing skill and the installed CLI's setup guidance: `openspec init --tools codex` for Codex; `openspec config profile` to enable missing workflows, then `openspec update`. Follow the generated skills and project schema. Do not reconstruct artifacts by hand.
4. Record the starting branch, HEAD, and staged, unstaged, and untracked work in each affected checkout. Preserve unrelated edits and the index. Stop for overlap that prevents safe separation. Capability paths are the relative directories below the change's `specs/` with `spec.md`, including nested directories.
5. Before implementation, read and record the agreed requirements, acceptance criteria, and scenario meanings from the user's request and change artifacts. Keep this baseline through verification, wrap-up, and archive. Correct structure or clarify wording without changing meaning. Do not delete or weaken requirements or scenarios or reduce their coverage to pass implementation or verification. Change meaning only with explicit user authorization and an updated baseline. If not, report the mismatch as unresolved.

### Check necessary live dependencies

Before edits, assess each named necessary live check as specified in `Necessary live checks` in `<package>/references/live-and-lockfile-checks.md`.

### Verify the task branch before apply

Stay on the current branch unless this change declares a different necessary branch. Prepare or switch to that branch only when the user and project workflow already authorize it. Do not push or land it.

If the change declares a necessary branch, rerun the named preflight with the same project input and `--require-current-branch` before writing code. Verify the exact necessary branch in each checkout that has one. A mismatch stops apply. If you cannot safely prepare a necessary branch, report `halted: <name> — <reason>` with the checkout, its current branch or detached HEAD, and the necessary branch. Report the same if an explicit stay-current instruction conflicts with it.

## Apply and verify

### 1. Apply the change

For each necessary live check, review the readiness assessment after branch preparation. Reassess only if relevant facts changed. Assign one setup owner before dispatch if needed. Follow `Necessary live checks` in `<package>/references/live-and-lockfile-checks.md`.

Follow `openspec-apply-change` for the selected change. If all tasks are complete, skip implementation and continue to verification.

1. Run `<package>/skills/spec-flow/scripts/spec-step.py start --change <name> --run-dir <run-dir> --harness <harness> [--project-input '<json>']` to initialize durable `spec_state.py`, collect cached repo facts (`repo-facts.py`), build context packs, and render `<run-dir>/workstream-prompt.md` (`pre_verified_by_engine: true`).
2. Use one `worker` for each independent workstream, not for each task. `start` renders one prompt and one handback path (`<run-dir>/task-handback.json`) for all pending tasks. For one workstream, dispatch that prompt unchanged. For more than one workstream, give each worker its task group and a separate handback path (for example `<run-dir>/task-handback-<workstream>.json`).
3. Just before dispatch, read the producing code once: the entities, serializer groups, and DTO field shapes that consumers use. Pin each contract's field names, types, nullability, and id kinds from the code in each consumer's prompt.
4. Dispatch in one wave the workstreams whose mutual dependencies are fully pinned, not in dependency order. If the current code cannot pin a dependency, run the producer first. With isolated workers, a consumer never fully pins new code that it must compile against (such as an import or type). The consumer does not have that code until merge.
5. Pass each task group and the acceptance baseline. Follow the exact-check-argv rule in `Role resources` in `<package>/references/dispatch.md`. In each worker's validation argv, include task-named step checks and the formatter and linter checks that close-out and review enforce on the worker's changed files. Use `Necessary live checks` in `<package>/references/live-and-lockfile-checks.md` for both step checks and final live acceptance.
6. After rate limiting, retain successful results. Retry only failed or incomplete workstreams. For a wrong pin, stop the affected workstream, report the contract correction, and derive the corrected pin from the code before resuming.
7. Run `<package>/skills/spec-flow/scripts/spec-step.py finish --change <name> --run-dir <run-dir> --task <id> --handback <json-or-@file> [--verify-regression]` after each completed task to run `style-gate.py --autofix`, run `<package>/scripts/verify-regression.py` when `--verify-regression` is active (blocking `decorative_tests` before it records completion), record durable task and check state, tick `- [ ] <id>` to `- [x] <id>` mechanically, and return `streaming_review_ready`. When `streaming_review_ready` is not empty, follow `Streaming review` in `<package>/references/closeout.md`. Each task id that `start` reports is valid for `--task`, also a synthetic `t<n>` id for an unnumbered task. Each handback check needs `argv`, an integer `exit_status`, and `log_path`. A rerun of `start` keeps the recorded task and check state. Pause for questions or blockers. Resume the same change after the answer.

### 2. Run wrap-up with initial verification

Run `<package>/skills/spec-flow/scripts/spec-step.py wrapup-prep --change <name> --run-dir <run-dir> --harness <harness> --run-start [--async-checks] [--auto-checks] [--verify-regression]` to merge step style-gate reports and launch `<package>/scripts/flow.py start --no-commit` with this change's implementation and artifact paths, agreed acceptance baseline, and recorded passing step checks. `--verify-regression` passes the same flag to `flow.py start`. Follow `<package>/skills/wrap-up/SKILL.md` with `--no-commit` from that prepared run. Include edits from before this run only if they belong to the change and ownership is clear. Use unrelated work only as context.

- Give wrap-up the caller verification duty and agreed acceptance baseline. Use its fused initial round for verification as specified in `Inspection groups and gates` in `<package>/references/closeout.md`. If wrap-up edits code after Round 1, attach that duty to its post-fix verification round. Do not verify separately before wrap-up.
- Give wrap-up the exact final live acceptance commands (`--check` or `run-check.py` after fixes) and their readiness records for the final gate. Carry step-check results separately as evidence (`--check-results`). Follow `Necessary live checks` in `<package>/references/live-and-lockfile-checks.md`.
- List the loaded references in the dispatch prompt: `references already loaded in this conversation, unchanged since load: <paths>`. Follow the inheritance rule in `Package resources` in `<package>/references/dispatch.md`.
- Follow `Run` step 1 in `<package>/references/closeout.md` for review dispatch waves and rate-limit fallback.

Before continuing, confirm complete file coverage. Confirm a complete acceptance checklist with all affected criteria met against the agreed OpenSpec baseline. Include post-fix verification if wrap-up edited code after Round 1. A reported `verification_skipped` limitation with the reason `mechanical-only, AST-equal` counts as the post-fix verification for that fix delta. Confirm passing available checks. A final style gap that wrap-up reports as a limitation does not make coverage incomplete. If you cannot confirm one of them, stop. Stop for any unresolved or declined Critical or Major finding or unresolved or declined code-design finding.

### 3. Rerun verification only if needed

Skip the standalone `openspec-verify-change` rerun only when both conditions hold. First, `wrap-up` left the active change directory under `openspec/` untouched after Round 1. Second, it completed post-fix verification with all affected criteria met against the agreed OpenSpec baseline. A reported `verification_skipped` limitation with the reason `mechanical-only, AST-equal` counts as that post-fix verification. Rerun standalone `openspec-verify-change` against that baseline only if `wrap-up` edited any file in the change directory after Round 1. Rerun it also if `wrap-up` left an OpenSpec artifact check unverified. Check the implementation against the change's artifacts. Do not repeat a completed review or verification pass if its scope and inputs have not changed.

1. If the rerun reports a critical issue (a blocking result), do one correction round. Resolve supported code or artifact issues within scope. Use the project schema. If a requirement needs a user decision, pause.
2. If that round changes files, run the linters and tests on those files before the verification rerun. Filter the correction round's changed file list to paths on disk that pass `os.path.lexists` (omit deleted or renamed-away paths). If paths remain, write them as a JSON array file outside the worktree and run the style gate as specified in `Pre-round style gate` in `<package>/references/closeout.md`. Skip `style-gate.py` when zero paths remain. Put reports, logs, and `TMPDIR` in wrap-up's run artifacts directory if it still exists. If not, use a new `mktemp -d` directory outside the worktree. Select, run, and reuse checks as specified in `Selection`, `Execution`, and `Reuse within a run` in `<package>/references/checks.md`. Fix failures through `worker` in the same correction round. Stop if you cannot fix a failure in scope. Do not start a new review round.
3. After that round, rerun verification.
4. If a blocking result remains or appears after that round, or verification is incomplete, stop. Do not start another correction round. Report warnings and suggestions explicitly.

### 4. Check task completion and artifacts

Read apply progress again and rerun strict validation. Confirm valid artifacts, complete final verification, and all tasks complete except explicit post-deploy or manual operations. An example is production data repair. Report these as pending manual steps. Tick them only on explicit user confirmation. Report missing test tools as a limitation, not a pass. Stop if the artifacts are invalid or final verification is incomplete.

## Commit and archive

An explicit user request to run this workflow authorizes commits for the selected change only. A user-invoked batch can carry this authorization. Do not commit with `--no-commit`. Pass it for automatic close-out. Implicit skill selection does not authorize a commit. Never push.

### Commit the implementation

If `--no-commit` is given, leave the verified edits uncommitted and report `ready: <name> — not committed`. If `--archive` is also given, skip archive and say so. Do not run the commit steps below.

Without `--no-commit`, run these steps only with commit authorization:

1. Inspect the final diff. Stop before staging if you cannot isolate the change safely. Stage only this change's edits. Preserve unrelated staged work.
2. If there is nothing to commit, report `halted: <name> — nothing to commit`. If not, commit with a one-line English message. Verify the contents and record the hash.

### Archive only if requested

Archive only with `--archive` and an implementation commit from this run.

1. From the planning repository root, run `<package>/skills/spec-flow/scripts/spec-preflight.py` with `--archive-verdict`, the change name, and the same `--project-input` if supplied at preflight. Stop on a nonzero exit or a missing verdict.
2. Use the verdict:
   - `archive: stop`: Stop the archive.
   - `archive: ask — <reasons>`: Ask the user once if they want the archive regardless. If they decline, skip the archive.
   - `archive: clean`: Proceed.
3. If you proceed, let the installed `openspec-archive-change` skill run the archive operations. Follow its spec synchronization and confirmation rules.
4. Run relevant checks and strict validation over the resulting main specs. Commit only archive and spec-sync edits in a separate commit. On failure, stop, preserve the implementation commit, and report the archive state.

## Report the outcome

End with one outcome:

- `committed: <name> — <hash>` (append the archive hash when applicable)
- `ready: <name> — not committed`
- `halted: <name> — <reason>`

Include checks, verification findings, and limitations. If a committed change still needs archive and the archive skill is available, give `/openspec-archive-change <name>` as the next step. Keep the outcome in the conversation for batch callers.
