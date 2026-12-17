---
name: plan-do
description: Execute a reviewed implementation plan in waves, resume interrupted work from durable state, re-pin proven internal anchor drift without stops or user questions, and close out once through wrap-up. Use for explicit execution requests, not standalone planning or amendments.
argument-hint: "[<plan-path>] [--no-commit] [--verify-regression]"
---

# Execute and resume a plan

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references.

Read `<package>/references/dispatch.md` at that root. Follow `Package resources` in `<package>/references/dispatch.md` for resource locations, load-once, and compaction reload. Use `<package>/scripts/role-profile.py` as specified in `Effective profiles` in `<package>/references/dispatch.md`.

Read `<package>/skills/plan-new/references/plan-format.md` for syntax and its `Digest and review` section for digest rules. Use `<package>/skills/plan-new/scripts/plan.py` for parsing, validation, selection, waves, digests, and anchor checks. Use `<package>/skills/plan-new/scripts/run_state.py` for durable state.

From `<package>/skills/plan-new/references/run-state.md`, load only: `State`, `Identity`, `Revision and locking`, `Ownership`, `Step lifecycle`, `Checkpoints and drift`, `CLI protocol`, `Initialization and review operations`, `Execution and ownership operations`. Consult `Schema` or `Errors` when needed.

## Trigger and boundary

Run only on an explicit request to execute or resume an accepted plan. Do not edit plan contracts; re-pinning a drifted anchor span is not a contract edit. Use `plan-new` for planning and `plan-revise` for contract changes. Scripts refuse OpenSpec projects with `openspec_project`; see `<package>/references/artifact-review.md` (`OpenSpec boundary`).

## Preflight

1. Accept a plan path, `--no-commit`, and `--verify-regression`. Reject other flags. Explicit invocation authorizes this run's scoped commit unless `--no-commit` applies. Pass `--verify-regression` to `plan-step.py finish`, `plan-step.py wrapup-prep`, and `flow.py start` (`Regression verification` in `<package>/references/checks.md`), or pass `verify_regression: true` as a `plan_do_workflow.py` argument.
2. Without a path, run `<package>/skills/plan-new/scripts/plan.py select <repository>`. Use the sole candidate. If several candidates exist, list them in sorted order and ask which to run. If no choice is possible, stop with the list.
3. Use direct read-only Git commands to find the canonical worktree root, absolute Git directory, branch or detached marker, and HEAD. Record staged, unstaged, and untracked work with `git status --porcelain`. Preserve unrelated edits. Block unsafe overlaps.
4. Before validation, follow `Terminal archive recovery` in `<package>/skills/plan-new/references/plan-format.md` for missing or archived paths.
5. Run `<package>/skills/plan-new/scripts/plan.py preflight <plan> [--steps <IDs>]` as the entry check for Context and the steps not yet done. Keep the original diagnostics. Stop on validation errors.
6. Read `## Decisions` and `## Open questions`. Under `## Open questions`, an unresolved bullet that names `step <n>` or `steps …` (case-insensitively) blocks those named steps. An unresolved bullet with no step reference blocks all steps not yet done until the user resolves it. Block steps affected by changed acceptance or unexplained requirement changes until the user authorizes them.
7. Run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> show` under the shared identity and storage rules. If it reports `head_changed`, follow [HEAD changes](../plan-new/references/plan-recovery.md#head-changes).

### Review, initialization, and baseline

1. If `show` reports `state_missing` and any step is checked `[x]`, stop until the original durable state is restored (`Initialization and review operations` in `<package>/skills/plan-new/references/run-state.md`). If `show` reports `state_missing` on an unticked plan, no durable review receipt exists yet. Stop before baseline checks or `init`. Return to `<package>/skills/plan-new/SKILL.md` unless you confirm clean review readiness for the current digest first. Only after that confirmation, run `init` with all `step_ids` and `step_dependencies` from `plan.py inspect`, and record the clean `review` receipt.
2. With durable state, use durable step statuses (`steps.<id>.status`), not `[x]` ticks, to select the work left. If the current `plan.py` digest has no review receipt, a stale receipt, or an unclean verdict, stop before baseline checks, `accept`, or dispatch. Then return to `<package>/skills/plan-new/SKILL.md` for re-review.
3. Base the first-run baseline on unstarted execution, not on a missing state file. Unstarted execution means that `accepted_digest` is `null` and every step status is `pending`. On an unstarted run, first confirm a clean review receipt. Then select only non-tier narrow or sanity checks from `## Verification`. Leave full-suite and integration commands for the final readiness gate under `Selection` and `Reuse within a run` in `<package>/references/checks.md`. Skip this pre-execution run when `## Verification` lists only full-suite tier commands. Record executed baseline results with preflight evidence. Before `accept` and dispatch, resolve failures that predate this run or confirm scope with the user. When `accepted_digest` is non-null or any step is no longer `pending`, reuse the durable state and do not rerun the baseline.

### Acceptance and ownership

1. If `accepted_digest` is `null` and the user explicitly requested execution, run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> accept`. Supply the current digest, acceptance identifiers as `criteria`, exact text as `criterion_text`, and current `expected_revision`.
2. Follow `Ownership` in `<package>/skills/plan-new/references/run-state.md`: `claim` released ownership, continue with this session's active token, or permit takeover only with ended-run evidence. Without that evidence, ask the recovery question and stop dependent work.
3. If work is interrupted, use `recover` before another `start`.
4. Resolve revalidation under [Checkpoints and drift](#checkpoints-and-drift). Then evaluate source-anchor drift under [Automatic anchor amendments](#automatic-anchor-amendments) before dispatch.

### Pause and HEAD recovery

If the user requests a pause or `show` reports `head_changed`, read `<package>/skills/plan-new/references/plan-recovery.md` and follow its `User pause` or `HEAD changes` rules before further dispatch or state mutations.

## Checkpoints and drift

Follow `Checkpoints and drift` in `<package>/skills/plan-new/references/run-state.md`. It covers pre-dispatch `watched_files`, checkpoint updates after authorized step or close-out edits, and every `pending_revalidation` obligation after drift or HEAD reconciliation. Stop for inspection if changes before the next call, or outside its verified changed-file set, have no explanation.

Preserve completion history if an authorized edit changes an earlier step's quotation. Recheck Context and every anchor of the steps not yet done before dispatch. Re-pin proven internal drift under [Automatic anchor amendments](#automatic-anchor-amendments). Changed prerequisites block dispatch for inspection or a user decision.

## Automatic anchor amendments

If source anchors drift during this authorized run, load `<package>/skills/plan-new/references/anchor-amendment.md` in full. Follow `Preconditions`, `Provenance`, `Re-pin`, `Blocked drift`, and `Resumption` there. A re-pin copies the current exact source line into the anchor span and updates its line number. It does not change the accepted digest, the review receipt, durable state, or dispatch ownership, and it never asks the user. Drift that fails provenance or changes meaning stops or routes to `plan-revise` under `Blocked drift`. Keep ownership, commit authorization, and implementation dispatch in this run.

## Dispatch loop

On Antigravity with `run_workflow`, after preflight, receipt checks, `accept`, and `claim`, you can dispatch `<package>/workflows/plan_do_workflow.py` (`Code-driven workflow fast-path` in `<package>/references/harnesses/antigravity.md`) to drive step waves, `plan-step.py finish`, isolated background streaming reviews, `wrapup-prep`, and wrap-up rounds in code. When it returns, continue at [Decide readiness](#decide-readiness). Other harnesses and manual runs keep the CLI steps below unchanged.

1. After an interruption, recover each `running` step before you start new work.
2. Keep all coordinator step evidence in one durable directory for the run outside the worktree (for example, `mktemp -d`).
3. Run `<package>/skills/plan-new/scripts/plan-step.py next --plan <plan> --state-root <state-root> --run-dir <run-dir> --harness <harness> [--provider <provider>]` to select ready `pending` steps (respecting the 5-worker cap and path conflicts), start them in durable state with `watched_files`, resolve `worker` once, build context packs concurrently, and render `<run-dir>/step-<id>-prompt.md` (`pre_verified_by_engine: true`). When a completed dependency shares the area and recorded an `agent_id`, `next` emits `dispatch_mode: "resume"` with `resume_agent_id` and a compact delta prompt. Never start a `blocked` or `needs-manual-check` step. If `started` is empty and no step is `running` while unfinished steps remain, resolve blockers with `recover` or stop and report.
4. Dispatch one `worker` for each `started` entry (resuming `resume_agent_id` when `dispatch_mode` is `resume`, else fresh), sending its compiled `prompt_path` (with `prompt_sha256`). Do not gather implementation context before the call.
5. As each worker returns, verify its handback and declared step checks against current files (`os.path.lexists`, scoped diff, `run-check.py` log), keeping the three-attempt limit on check failures. Then run `<package>/skills/plan-new/scripts/plan-step.py finish --plan <plan> --state-root <state-root> --run-dir <run-dir> --step <id> --handback <json-or-@file> [--verify-regression]`. `finish` reuses or runs `style-gate.py --autofix`, runs `<package>/scripts/verify-regression.py` when `--verify-regression` is active (blocking `decorative_tests` before recording completion), records durable `done` state and checkpoint hashes, ticks `N. [ ]` to `N. [x]` mechanically, and returns `next_ready` plus `streaming_review_ready` / `streaming_review_argv` for files that no step left to run owns. When `HEAD` resolves to a baseline commit, `streaming_review_argv` passes `--isolated-worktree` so concurrent step edits do not trigger `mutation_detected` in background review runs and final `wrap-up` reuses clean cached verdicts. When `streaming_review_ready` is not empty, follow `Streaming review` in `<package>/references/closeout.md`. If `finish` returns `style_gate_failed`, fix lint diagnostics through `worker` and re-run `finish`. Immediately call `plan-step.py next` after `finish` so unblocked downstream steps start without waiting for slow siblings. If a handback fails or blocks a step, call `run_state.py record` or `block` directly and let non-dependent branches continue.

## Verify and record

For each step, run its declared `test` and only the extra checks from `Selection` in `<package>/references/checks.md` for its changed files. At completion, run the necessary cross-step and acceptance checks. Apply `Reuse within a run` in `<package>/references/checks.md` to both. Set `TMPDIR` to the durable artifact directory for every check so `log_path` stays available.

Use `plan-step.py finish` (or `run_state.py record` directly for non-`done` outcomes under `Step lifecycle` and `Checkpoints and drift` in `<package>/skills/plan-new/references/run-state.md`). Do not rerun completed steps after later authorized edits. Recover interrupted calls before dispatch.

If a step cannot execute as agreed, stop for `plan-revise`. Make routine choices within the accepted contract without further approval. If the expected results must change, ask the user to decide.

## Close-out

### Run wrap-up

When `all_done` is true and `pending_revalidation` is empty:

1. Run `<package>/skills/plan-new/scripts/plan-step.py wrapup-prep --plan <plan> --state-root <state-root> --run-dir <run-dir> --harness <harness> --no-commit [--verify-regression] --run-start` to merge verified step style-gate reports into `<run-dir>/wrapup-style-gate.json`, write `<run-dir>/wrapup-{scope,acceptance,checks}.json`, and launch `flow.py start` in one call (pass `--verify-regression` when active to forward it to `flow.py start`). If `wrapup-prep` or `flow.py start` reports `fix_style_gate`, use `worker` to fix lint diagnostics and re-run.
2. Follow `<package>/skills/wrap-up/SKILL.md` with `--no-commit` from that prepared run, passing the note `references already loaded in this conversation, unchanged since load: <paths>` that `Package resources` in `<package>/references/dispatch.md` defines. Keep close-out ownership in this run.

### Decide readiness

Use `ready` only if wrap-up reports complete passing coverage and passing acceptance. A reported `verification_skipped` limitation with the reason `mechanical-only, AST-equal` counts as the post-fix verification for that fix delta. Set `blocked` for:

- A necessary independent inspection that could not run. Report it as a limitation.
- An interrupted step that is not reconciled with `recover` before close-out, or any interruption of wrap-up.
- A check without a result.
- An unresolved Critical or Major finding.
- An unresolved or declined code-design finding.

If wrap-up reports a final style coverage gap as a limitation, do not count it as incomplete coverage. Missing test tools that wrap-up reports as limitations do not block readiness. Record final relevant-file hashes after close-out fixes. If they change later, set close-out to `blocked`.

### Finalize, release, and commit

Follow `Completed plan archive` in `<package>/skills/plan-new/references/plan-format.md`. Use `close` to save the result and any necessary archive receipt. Then run `release` under the recorded identity even on `--no-commit` runs. Run it before any scoped commit, so that commit needs no HEAD reconciliation.

If `--no-commit` applies, do not stage or commit the edits. If not, this run owns the scoped commit after clean archive finalization:

1. Inspect the final task diff and index before staging. If you cannot isolate plan-owned edits safely, stop and report the overlap. Stage only those edits. Preserve unrelated staged work.
2. Commit with one English line and no `Co-Authored-By`. Verify the commit's paths against the recorded scope.

## Constraints

Stay on the current branch. Create no worktree. Do not merge, rebase, or push. On clean close-out, leave edits uncommitted only under `--no-commit`.

Report the outcome:

- `ready — committed <hash>` after the close-out commit lands.
- `ready — not committed` under `--no-commit`.
- `blocked — <reason>` with evidence if a step, check, drift, or unresolved decision prevents completion.
