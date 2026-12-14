---
name: plan-do
description: Execute a reviewed implementation plan in waves, resume interrupted work from durable state, re-pin proven internal anchor drift without stops or user questions, and close out once through wrap-up. Use for explicit execution requests, not standalone planning or amendments.
argument-hint: "[<plan-path>] [--no-commit]"
---

# Execute and resume a plan

## Package resources

Resolve this package root from the absolute filesystem path used to load this `SKILL.md`. The file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references.

Read `<package>/references/dispatch.md` at that root. Follow `Package resources` in `<package>/references/dispatch.md` for resource locations, load-once, and compaction reload. Use `<package>/scripts/role-profile.py` as specified in `Effective profiles` in `<package>/references/dispatch.md`.

Read `<package>/skills/plan-new/references/plan-format.md` for syntax and its `Digest and review` section for digest rules. Use `<package>/skills/plan-new/scripts/plan.py` for parsing, validation, selection, waves, digests, and anchor checks. Use `<package>/skills/plan-new/scripts/run_state.py` for durable state.

From `<package>/skills/plan-new/references/run-state.md`, load only: `State`, `Identity`, `Revision and locking`, `Ownership`, `Step lifecycle`, `Checkpoints and drift`, `CLI protocol`, `Initialization and review operations`, `Execution and ownership operations`. Consult `Schema` or `Errors` when needed.

## Trigger and boundary

Run only on an explicit request to execute or resume an accepted plan. Do not edit plan contracts; re-pinning a drifted anchor span is not a contract edit. Use `plan-new` for planning and `plan-revise` for contract changes. Scripts refuse OpenSpec projects with `openspec_project`; see `<package>/references/dispatch.md` (`OpenSpec boundary`).

## Preflight

1. Accept a plan path and `--no-commit`. Reject other flags. Explicit invocation authorizes this run's scoped commit unless `--no-commit` applies.
2. Without a path, run `<package>/skills/plan-new/scripts/plan.py select <repository>`. Use the sole candidate. If several candidates exist, list them in sorted order and ask which to run. If no choice is possible, stop with the list.
3. Use direct read-only Git commands to find the canonical worktree root, absolute Git directory, branch or detached marker, and HEAD. Record staged, unstaged, and untracked work with `git status --porcelain`. Preserve unrelated edits. Block unsafe overlaps.
4. Before validation, follow `Terminal archive recovery` in `<package>/skills/plan-new/references/plan-format.md` for missing or archived paths.
5. Run `<package>/skills/plan-new/scripts/plan.py preflight <plan> [--steps <IDs>]` as the entry check for Context and the steps not yet done. Keep the original diagnostics. Stop on validation errors.
6. Read `## Decisions` and `## Open questions`. Under `## Open questions`, an unresolved bullet that names `step <n>` or `steps …` (case-insensitively) blocks those named steps. An unresolved bullet with no step reference blocks all steps not yet done until the user resolves it. Block steps affected by changed acceptance or unexplained requirement changes until the user authorizes them.
7. Run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> show` under the shared identity and storage rules. If it reports `head_changed`, follow [HEAD changes](#head-changes).

### Review, initialization, and baseline

1. If `show` reports `state_missing` and any step is checked `[x]`, stop until the original durable state is restored (`Initialization and review operations` in `<package>/skills/plan-new/references/run-state.md`). If `show` reports `state_missing` on an unticked plan, no durable review receipt exists yet. Stop before baseline checks or `init`. Return to `<package>/skills/plan-new/SKILL.md` unless you confirm clean review readiness for the current digest first. Only after that confirmation, run `init` with all `step_ids` and `step_dependencies` from `plan.py inspect`, and record the clean `review` receipt.
2. With durable state, use durable step statuses (`steps.<id>.status`), not `[x]` ticks, to select the work left. If the current `plan.py` digest has no review receipt, a stale receipt, or an unclean verdict, stop before baseline checks, `accept`, or dispatch. Then return to `<package>/skills/plan-new/SKILL.md` for re-review.
3. Base the first-run baseline on unstarted execution, not on a missing state file. Unstarted execution means that `accepted_digest` is `null` and every step status is `pending`. On an unstarted run, first confirm a clean review receipt. Then select only non-tier narrow or sanity checks from `## Verification`. Leave full-suite and integration commands for the final readiness gate under `Selection` and `Reuse within a run` in `<package>/references/checks.md`. Skip this pre-execution run when `## Verification` lists only full-suite tier commands. Record executed baseline results with preflight evidence. Before `accept` and dispatch, resolve failures that predate this run or confirm scope with the user. When `accepted_digest` is non-null or any step is no longer `pending`, reuse the durable state and do not rerun the baseline.

### Acceptance and ownership

1. If `accepted_digest` is `null` and the user explicitly requested execution, run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> accept`. Supply the current digest, acceptance identifiers as `criteria`, exact text as `criterion_text`, and current `expected_revision`.
2. Follow `Ownership` in `<package>/skills/plan-new/references/run-state.md`: `claim` released ownership, continue with this session's active token, or permit takeover only with ended-run evidence. Without that evidence, ask the recovery question and stop dependent work.
3. If work is interrupted, use `recover` before another `start`.
4. Resolve revalidation under [Checkpoints and drift](#checkpoints-and-drift). Then evaluate source-anchor drift under [Automatic anchor amendments](#automatic-anchor-amendments) before dispatch.

### User pause

If the user explicitly asks to pause, stop without concluding the run:

1. Use `release` with a resume reason. Omit `watched_files` before an imminent stash or reset to prevent false drift. Include any stash commit SHA in the reason so a later pop is traceable in durable state.
2. Keep the interrupted step's status and leave unmerged worker results unmerged.
3. On resume, `claim` ownership. If a step was interrupted, use `recover` before any `start`.

## HEAD changes

On `head_changed`, load `HEAD reconciliation` in `<package>/skills/plan-new/references/run-state.md` and inspect the stored HEAD and state before further dispatch or acceptance mutations.

Look for a reachable commit after the stored HEAD. Its parent must be that HEAD, and its paths must exactly match the recorded scope. Use the exact-set predicate in `Terminal archive recovery` in `<package>/skills/plan-new/references/plan-format.md`, not containment. On a match, take the terminal path below. If there is no match, follow the shared HEAD reconciliation procedure and [Checkpoints and drift](#checkpoints-and-drift) before continuing.

### External completion

1. Verify the scoped blobs against the run's verified hashes. Re-run the affected checks at the new HEAD.
2. Follow the shared reconciliation procedure.
3. Discharge every `pending_revalidation` obligation according to the holding step's status:
   - For a recoverable step (`running`, `blocked`, `needs-manual-check`), record the re-run checks as verified `recover` evidence.
   - For a step reset to `pending`, use the reviewed `start`/`record` path. Use the external-commit verification as the handback.
4. Save close-out as `blocked` with a reason that names the external commit as `completed externally`. Run `release`. Report which blobs the run did not verify.

## Checkpoints and drift

Follow `Checkpoints and drift` in `<package>/skills/plan-new/references/run-state.md`. It covers pre-dispatch `watched_files`, checkpoint updates after authorized step or close-out edits, and every `pending_revalidation` obligation after drift or HEAD reconciliation. Stop for inspection if changes before the next call, or outside its verified changed-file set, have no explanation.

Preserve completion history if an authorized edit changes an earlier step's quotation. Recheck Context and every anchor of the steps not yet done before dispatch. Re-pin proven internal drift under [Automatic anchor amendments](#automatic-anchor-amendments). Changed prerequisites block dispatch for inspection or a user decision.

## Automatic anchor amendments

If source anchors drift during this authorized run, load `<package>/skills/plan-new/references/anchor-amendment.md` in full. Follow `Preconditions`, `Provenance`, `Re-pin`, `Blocked drift`, and `Resumption` there. A re-pin copies the current exact source line into the anchor span and updates its line number. It does not change the accepted digest, the review receipt, durable state, or dispatch ownership, and it never asks the user. Drift that fails provenance or changes meaning stops or routes to `plan-revise` under `Blocked drift`. Keep ownership, commit authorization, and implementation dispatch in this run.

## Dispatch loop

1. After an interruption, recover each `running` step of the wave before a new wave.
2. Run `<package>/skills/plan-new/scripts/plan.py waves <plan>` and take the first wave. Filter that wave against durable state (`steps.<id>.status == "pending"` with every `depends_on` durably `done`), because `waves` reads Markdown `[x]` ticks only while durable step status is authoritative. Never call `start` on a `blocked` or `needs-manual-check` step. If no `pending` step of the wave can run and a non-`done` step blocks it, resolve each non-`done` blocker with `recover` (for recoverable statuses) or stop and report. If the wave has no `pending` step and no non-`done` blocker, tick each durably `done` step (`N. [ ]` to `N. [x]`) and continue with the next `plan.py waves` call. The dispatch loop ends only when `waves` returns no unfinished wave and every necessary step is proven `done`.
3. Call `start` for each runnable `pending` step of the wave in the listed order before spawning its worker, with `parallel` set to `true` when more than one step runs. Pass `watched_files` at each `start` of the wave; all `start` calls come before the first merge, so the working tree equals the last checkpoint at each `start`. Keep each step `running` while work is in progress.
4. Dispatch one fresh, independent `worker` for each started step, supplying the inputs below.
5. Merge and `record` the results in step order, one step at a time, before the next wave. If a handback fails or blocks a step, `record` that step with its failed checks or `block` it; the other steps of the wave continue, and the next iteration filters `waves` against durable `steps.<id>.status == "pending"`.

Keep all coordinator step evidence in one durable directory for the run, outside the worktree and readable by delegated agents. For example, use `mktemp -d` under the system temp directory. Store context packs, `run-check.py` logs, and the style-gate `--files-from` JSON list and report there.

For each worker dispatch, follow `Role resources` in `<package>/references/dispatch.md` for the effective `<package>/roles/worker.toml` profile, canonical `instructions` by reference, and exact-check-argv rule. Supply:

- The step ID, title, body, `depends on`, `acceptance`, and `done when`.
- The declared `test` with the interpreter resolved under `Execution` in `<package>/references/checks.md`.
- The exact lint command: `<resolved-python> "<package>/scripts/style-gate.py" --repo "<repository>" --check-only <existing-assigned-paths> > "<run-dir>/step-<id>-style-gate.json"` over the assigned paths that exist on disk (`os.path.lexists`) after the worker's edits. As an alternative, use the exact project lint command from `## Checks` or repository instructions. Skip `style-gate.py` if zero assigned paths exist on disk. The worker must run that command before handback when at least one assigned path exists on disk.
- Common plan context above `## Steps`, assigned paths from that context and the step contract, and acceptance IDs, criterion identifiers, and exact text from `## Acceptance`.
- A fresh context pack path when at least one assigned path is a regular file on disk (`is_file()`). Run `<package>/scripts/context-pack.py --repo "<repository>"` over only those regular files. Skip `context-pack.py` and omit the pack when zero such regular files exist (such as a creation-only step). Regenerate when paths change; never reuse the pack across steps.
- The plan path, accepted digest and kind, state ownership token, and repository instructions location. Use the `plan.py` normalized digest, not raw file `shasum`. Confirm that the `digest` field from `plan.py validate` matches the accepted digest.
- The repository instructions and constraint files.

Do not gather implementation context before the call.

## Verify and record

Verify the handback against current files, the scoped diff, and the reported checks. A failed check, a necessary tool that is unavailable, or a missing handback prevents `done`. Keep the worker's three-attempt limit for the same check failure.

For each step, run its declared `test` and only the extra checks from `Selection` in `<package>/references/checks.md` for its changed files. At completion, run the necessary cross-step and acceptance checks. Apply `Reuse within a run` in `<package>/references/checks.md` to both. Set `TMPDIR` to the durable artifact directory for every check so `log_path` stays available.

Before `record`, filter the step's verified changed-file set to paths that exist on disk at that time (`os.path.lexists`, omitting deleted or renamed-away paths). If zero paths are left, skip `style-gate.py` for the step. If not, follow `Pre-round style gate` in `<package>/references/closeout.md` with these step rules:

1. Read `<run-dir>/step-<id>-style-gate.json` in the durable run directory if that file exists. Recompute the SHA-256 of every file in the filtered step set that exists on disk (or of its symlink target, read with `os.readlink`).
2. Reuse that saved report if it meets the reuse condition in `Pre-round style gate` in `<package>/references/closeout.md`. That condition applies over the filtered step paths that exist on disk. A recorded passing gate entry with valid shared reuse evidence also qualifies under that same condition. If not, write the filtered paths that exist on disk to a JSON array file and run `<resolved-python> "<package>/scripts/style-gate.py" --repo "<repository>" --files-from <json> > "<run-dir>/step-<id>-style-gate.json"`.
3. Record the report's post-format `sha256` for exit-`0` formatter changes (`mutated: true` stays valid without rerunning).
4. Use `worker` to fix lint diagnostics until the gate exits 0 over the step paths that exist on disk. Unfixed diagnostics fail the step check; do not defer them to wrap-up.
5. Record `style-gate` with the hashes of the changed files that exist as `input_hashes`, and `<run-dir>/step-<id>-style-gate.json` as `log_path`.

Use `<package>/skills/plan-new/scripts/run_state.py record` under `Step lifecycle` and `Checkpoints and drift` in `<package>/skills/plan-new/references/run-state.md` for status, checks, handback, hashes, and checkpoint. Before the first mutating call of each command in a session, get its request fields from `run_state.py describe`, not prose.

After recording completion, tick `N. [ ]` to `N. [x]` in the step heading. This does not change the digest or review receipt. Do not rerun completed steps after later authorized edits. Recover interrupted calls before dispatch.

If a step cannot execute as agreed, stop for `plan-revise`. Make routine choices within the accepted contract without further approval. If the expected results must change, ask the user to decide.

## Close-out

### Run wrap-up

When every necessary step is proven `done` and `pending_revalidation` is empty:

1. Filter the non-excluded plan-owned files to paths that exist on disk at that time (`os.path.lexists`). If zero paths are left, skip `wrapup-style-gate.json`. If not, compare `gate_fingerprint` across the verified `step-<id>-style-gate.json` files:
   - Merge those step reports into `<run-dir>/wrapup-style-gate.json` with the `style-gate.py` JSON schema only when both conditions hold. First, all `gate_fingerprint` values are equal. Second, every non-excluded plan-owned path in that filtered set has a verified entry. Keep the latest verified `files` entry for each path that exists across steps. Keep `deadline_exceeded: false`, that shared `gate_fingerprint`, shared `repo`, `deadline_seconds`, and `rule_family_coverage`. Keep `uncovered` as the sorted union of the merged files' `uncovered` lists. Compute `check_only` as `all(r["check_only"] for r in reports)` and `mutated` as `any(r["mutated"] for r in reports)` (or `any(f["mutated"] for f in files)` when top-level `mutated` is absent). Confirm that the merged report satisfies the verified gate report rules in `Pre-round style gate` in `<package>/references/closeout.md`. At least one file must have non-empty `tools`. Every file must have `uncovered: []`. Tool outcomes must be clean. Current disk bytes or symlink targets must match each `sha256`.
   - Two conditions cause a rerun: `gate_fingerprint` values differ, or the merged report lacks a verified entry for one of the filtered non-excluded plan-owned paths. In that case, write those paths to `<json>` and run `<resolved-python> "<package>/scripts/style-gate.py" --repo "<repository>" --files-from <json> > "<run-dir>/wrapup-style-gate.json"`. Follow `Pre-round style gate` in `<package>/references/closeout.md` for formatter updates, affected checks, and fixes. Stop on exit 2. Use `worker` to fix exit-1 lint diagnostics. Then rerun over the paths that exist on disk, so `<run-dir>/wrapup-style-gate.json` holds verified post-edit entries.
2. Follow `<package>/skills/wrap-up/SKILL.md` with `--no-commit` exactly once. Pass the actual plan-owned files, the acceptance checklist from the baseline, and the note `references already loaded in this conversation, unchanged since load: <paths>` that `Package resources` in `<package>/references/dispatch.md` defines. Pass `<run-dir>/wrapup-style-gate.json` when it satisfies the verified gate report rules in `<package>/references/closeout.md`. Keep close-out ownership in this run.

### Decide readiness

Use `ready` only if wrap-up reports complete passing coverage and passing acceptance. Set `blocked` for:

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
