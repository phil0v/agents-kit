---
name: spec-batch
description: Run several explicitly named OpenSpec changes sequentially through spec-flow, with preflight for the whole batch and a stop at the first unsuccessful change. Use for a batch of full implementation workflows.
argument-hint: "<change-or-tasks-path>... [--no-commit] [--archive]"
---

# Run OpenSpec changes in order

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Accept one or more change names or paths to their `tasks.md`, plus `--no-commit` and `--archive`. Reject other flags. Accept only explicitly named changes; preserve the supplied order.

Read `<package>/skills/spec-flow/SKILL.md`. It owns preflight, apply, verification, commits, archive, and each change's outcome. Stop if it is missing.

## Preflight the whole batch

First run `<package>/skills/spec-flow/scripts/spec-preflight.py --batch-arguments` with `python3`. Pass a JSON object on stdin with `changes`, `no_commit`, and `archive`. The `changes` value holds the supplied names or paths in order, as a nonempty array of nonempty strings. `no_commit` and `archive` are booleans. This argument-only mode runs before the preflight or apply of each change. It does not inspect or modify the project. Exit 0 returns those fields plus `archive_skipped`. Exit 2 returns a JSON `error: invalid_batch_arguments` and message for invalid input. Exit 1 with `error: unsupported_batch_no_commit` rejects `--no-commit` for more than one change. Report the reason once. Stop before the preflight of each change, and suggest separate single-change invocations. Never override `--no-commit` or start a partial batch. For a supported single change with both flags, report `archive_skipped: true` and leave archive skipped as spec-flow requires.

Before implementing any change, run spec-flow's preflight alone for every argument. Reject arguments that resolve to the same change. Reject any pair that shares a capability path; compare complete relative paths, including nested capabilities.

Collect each change's project-declared draft, repository, and branch constraints as specified in `<package>/skills/spec-flow/SKILL.md` (`Run the preflight script`). Record the current and necessary branches without strict comparison: later changes can declare different branches. Report any constraint that the user's instructions and the project workflow do not permit safely as a blocker.

Follow `<package>/skills/spec-flow/SKILL.md` (`Check necessary live dependencies`) for each change. Do the read-only assessment during batch preflight; do not start services. Report prerequisites and classify each change as ready, feasible with authorized bounded setup, or blocked.

Collect failures for the whole batch. Deduplicate project-wide failures and report them together. If any change is blocked, stop with nothing applied. For a preflight-only request, stop after the report.

## Run sequentially

1. Announce `batch: <i>/<total> <name> — running`, then follow `<package>/skills/spec-flow/SKILL.md` for that change. Prepare and verify any necessary branch only for this change as specified in `<package>/skills/spec-flow/SKILL.md` (`Verify the task branch before apply`). Pass `--archive` as supplied. Forward `--no-commit` to spec-flow unchanged for a supported single change; there it means "leave the verified edits uncommitted" and skips archive even when requested. Changes with disjoint capability paths, disjoint target files, and identical clean base setup can run apply and check workers in parallel in isolated worktrees, then land and commit in order.
2. Wait for the flow's final outcome. A question pauses this change and the batch; the user's answer resumes it before any later change starts. Keep each flow's outcome and commit hashes in the conversation.
3. Advance only after `committed` for the expected change. A `ready` result is successful only for a single-change invocation under `--no-commit`. Any other result, missing or mismatched outcome, failed archive, or blocker halts the batch; mark all later changes `not run`.
4. After compaction or interruption, reconcile the conversation's last outcome with the current branch, worktree, and commits. Include the OpenSpec task and archive state. Continue an unfinished flow rather than starting it again. If completion cannot be established, stop and report the uncertainty; never infer success from task checkboxes alone.

End with one line for each requested change, in the supplied order. Each line reports one state: committed with hashes, ready and uncommitted, halted with reason, or not run. For a halted batch, give a rerun command. Include the halted and not-run changes with the original flags. Note any partial commit or archive that needs reconciliation first. List next archive steps only for committed changes that remain active. Never push or land a branch.
