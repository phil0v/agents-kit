---
name: wrap-up
description: Finish an existing change with one combined style and correctness review round that traces findings to root causes, delegated fixes for every finding, checks, a verification round, and an authorized scoped commit. Use for close-out, not review-only requests.
argument-hint: "[<scope>] [--gate] [--no-commit] [--fast | --thorough]"
---

# Wrap up a change

## Package resources

1. Resolve this package root from the absolute filesystem path used to load this `SKILL.md`. The file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references.
2. Read `<package>/references/dispatch.md`. Follow its `## Package resources` section for resource locations, load-once, and compaction. If supplied, use `references already loaded in this conversation, unchanged since load: <paths>` instead of reading those references again.
3. Resolve roles for the active harness with `<package>/scripts/role-profile.py` as specified in `Effective profiles` in `<package>/references/dispatch.md`. Complete `Capability preflight` in `<package>/references/dispatch.md` before any edits, including the style gate.

## Coordination and authorization

As main agent, coordinate work and verify results. Use the bundled `worker` for edits, and `style-reviewer` and `reviewer` for read-only inspection. Use direct execution or the bundled `tool-runner` for checks. Follow Role resources in the dispatch reference for worker inputs. Let workers collect their own code context. Without worker confirmation that edits are visible in the repository of record, treat the batch as unverified.

Follow Round evidence in `closeout.md` for the dispositions ledger and Run for reports in the conversation. Group fixes by root cause across groups before partitioning by file, as specified in Run step 2.

After each worker returns, run `flow.py dispatch` with the role, the model, the effort, the outcome, and the measured duration of that worker. Put the same values and the reported count of tool calls into each result file.

Accept an optional scope, `--gate`, `--no-commit`, and at most one of `--fast` or `--thorough`. If the user supplies both `--fast` and `--thorough`, stop and report the conflict. Map `--fast` to `init --mode fast` and `--thorough` to `init --mode thorough`; without either flag, `init` uses `standard`. Record commit authorization before starting:

- An explicit request to run this skill authorizes its scoped commit unless the user supplies `--no-commit`. Follow any separate, explicit instruction to leave the work uncommitted.
- Use `--no-commit` for automatic close-out. Implicit skill selection alone does not authorize a commit.
- Pass `--no-commit` from a nested workflow. The calling workflow owns its commit policy.

## Scope

1. Use the named plan, branch, commit, range, or paths. Without a named scope, use the current task's changed files, or uncommitted work if there is no active task. If the tree is clean and no change is identifiable, ask for scope and stop.
2. Inspect staged, unstaged, and untracked work with `git status --porcelain`. Preserve unrelated changes. Generate the scoped file list from that output by script, not by hand.
3. Resolve exact diff commands and `review-manifest.py init` baselines before dispatch. Keep them throughout review.

   | Scope | Diff and manifest baseline |
   | --- | --- |
   | Uncommitted work | `git diff --find-renames HEAD -- <paths>` (`--baseline HEAD`) |
   | Unborn branch (no commits) | `git diff --find-renames --cached -- <paths>` plus scoped untracked files (`--baseline=--cached`) |
   | Single commit | Only the diff the commit introduced, with rename detection (`--baseline <commit>~1..<commit>`; add `--current-baseline <commit>~1` on post-fix rounds) |
   | Branch | `git diff --find-renames <merge-base>..HEAD -- <paths>` (`--baseline <merge-base>..HEAD`; add `--current-baseline <merge-base>` on post-fix rounds) |
   | Range | `git diff --find-renames <start>..<end> -- <paths>` (`--baseline <start>..<end>`; add `--current-baseline <start>` on post-fix rounds) |

4. Inspect both paths for each rename and the deletion side for each removal. Read scoped untracked files separately.
   - Stop if you cannot resolve the repository, scope, or comparison. Report what is missing.
5. For a named committed change:
   - Record initial local diffs before editing. Use the local edits that predate this run, and later commits, only as context.
   - Give each inspector the original scoped diff (`--baseline`) and a `current_diff` (`--current-baseline`). On Round 2+ manifests, the `current_diff` includes this run's uncommitted `worker` fixes. Do not edit manifest JSON by hand.
   - Check diff coverage for every scoped path. Read untracked paths and paths with no diff content separately.
   - Verify fixes against current files, not only the original commit diff.
   - Preserve unrelated edits. Stop and report overlap that prevents a safe scoped fix.

## Requirements and checks

1. Read the repository instructions. Identify requirements, plan constraints, and outstanding necessary gates. Follow Selection in `<package>/references/checks.md` for checks on the final scoped changes, and `Pre-round checks` in `<package>/references/closeout.md` for the narrow-tier split (writing checks before `flow.py prepare-round`, read-only narrow checks with the first inspection round).
2. Delegate clearly owed in-scope implementation to `worker` before inspection, subject to `--gate` below. If a missing requirement needs a user decision, ask and stop.
3. Build the acceptance checklist from user requirements and plan artifacts. Keep each source and identifier. Assign stable identifiers in the conversation where missing. Keep the agreed meaning unless the user explicitly authorizes a change. Record if there are no criteria.

## Modes

- `standard` (default): runs one verification round over the fix delta, then at most one combined exit-fix pass.
- `fast`: runs no verification round, unless the run fixes a Critical finding or records an unmet acceptance criterion.
- `thorough`: runs the full procedure in `<package>/references/closeout.md`.

## Close-out procedure

Read `<package>/references/closeout.md` before close-out. Use `<package>/scripts/flow.py` (`init -> prepare-round -> result (per group) -> ingest-round -> record-fixes`) to automate round snapshots, exclusions, manifests, style-gate reuse, and disposition ledgers. Run `flow.py` `next` argvs unchanged, and follow `Engine CLI` in `closeout.md` for `run-check` argvs and `fix_terminal`. Dispatch the rendered prompts unchanged, and read `status` for the gate state. Follow Inspection groups and gates for coverage, acceptance, and mutation checks. Follow Run for inspection, fixes, retries, pass limits, and final verification. Run also covers dispatch waves, reuse of validated manifests on replacement calls, and final-round skip conditions.

### If the user supplies `--gate`

Follow Gate in `closeout.md`: inspect first without a gate report. Verify and present findings, then ask for approval to fix them. Until approval, do not run the style gate or any project formatter, linter, or check. Do not edit, delegate fixes, or stage files. If the user declines, report and stop without changing the worktree or index or committing.

On approval, run the normal gate and worker fix loop, then continue from fix delegation as Gate specifies. Gate approval does not change commit authorization. Without `--gate`, run the normal gate and fix loop before initial inspection. In both cases, follow Pre-round style gate for the complete scoped file list and when to attach its verified report.

### Dispatch each round

Follow `Inspection groups and gates` and `Engine CLI` in `<package>/references/closeout.md` for manifest contents and the single-group no-manifest fast path. Include `--exclude` for generated and terminal-evidence paths. Include `--context-pack <group_id>=<path>` after generating packs over regular files on disk. Apply the dispatch prompt requirements in `Review-round manifests` in `<package>/references/dispatch.md` to every review dispatch, including inline rounds. Follow its cleanup rules when you use a manifest.

1. For a manifest round, after `review-manifest.py init`, diff `round_scope` against the generated scoped file list. Confirm that each staged or untracked task-owned path belongs to one group. Apply the exclusions in Inspection groups and gates. Then validate with `<package>/scripts/review-manifest.py` before dispatch.
2. If you cite the plan baseline, identify its digest as the `plan.py` normalized digest, verified with `plan.py validate`, not the file's `shasum`.
3. If a fix adds a path, follow Run step 2 for coordinator-only regeneration and validation before the next dispatch. Include the path in the round's checks and follow-up review. Leave unrelated paths untouched.

## Readiness

Before readiness or commit, confirm complete file coverage and acceptance verification under `<package>/references/closeout.md`. Report a gap that qualifies for the final-style exception in `Run` step 4 as a limitation. In a `fast` run, report the skipped verification round as a limitation. A final-round dispatch that cannot start or returns no result still blocks the run. Stop for unresolved or declined Critical or Major findings or unresolved or declined code-design findings.

Confirm passing available relevant checks on the final scoped changes. Follow Execution and Reuse within a run in `<package>/references/checks.md`. Report missing test tools as a limitation, not a pass. Missing necessary evidence blocks readiness and commit. Passing checks do not replace review or acceptance evidence.

## Commit and finish

A failed or incomplete close-out leaves the work uncommitted.

- If `--no-commit` applies, the invocation is automatic, or there is no authorization, leave the verified edits uncommitted.
- If none of those applies, inspect the final task diff and index. Stop before staging if you cannot isolate the edits safely. Report the overlap. Stage only this run's scoped edits. Commit with a one-line English message and no `Co-Authored-By`. Verify the commit's paths and diff against the recorded scope. Confirm that unrelated staged work is intact.
- If there are no new scoped edits to commit, report that fact. The review of a commit that already exists does not authorize rewriting it. Never push.

Report:

- What changed.
- The checks and their results.
- The count of checked files and the count of assigned files.
- The consolidated acceptance checklist with evidence.
- Findings or blockers that remain, with the root cause of each unresolved item.
- The verified commit hash or the reason the work remains uncommitted.
