---
name: plan-revise
description: Amend remaining work in an accepted plan while preserving completed history and accepted criteria. Use for explicit amendments and worker blockers; a standalone revision does not implement the plan.
argument-hint: "[<plan-path>] [<feedback-or-blocker>]"
---

# Amend a plan

## Package resources

Resolve this package root from the absolute filesystem path used to load this `SKILL.md`: the file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations, resolving active-harness effective roles with `<package>/scripts/role-profile.py`.

Read `<package>/skills/plan-new/references/plan-format.md` for plan syntax and digest semantics. Use `<package>/skills/plan-new/scripts/plan.py` for parsing, validation, selection, digest, and anchor checks. Use `<package>/skills/plan-new/scripts/run_state.py` to manage durable state, ownership, review receipts, and accepted-baseline amendments. On `design_drift`, read `<package>/skills/design-new/references/design-format.md` and validate the design with `<package>/skills/design-new/scripts/design.py`.

From `<package>/skills/plan-new/references/run-state.md`, load only: `State`, `Identity`, `Revision and locking`, `Ownership`, `Step lifecycle`, `Checkpoints and drift`, `Amendments`, `CLI protocol`, `Initialization and review operations`, `Execution and ownership operations`, `Amendment operation`. Consult `Schema` or `Errors` when needed.

Stop on the `openspec_project` diagnostic; see `<package>/references/dispatch.md` (`OpenSpec boundary`).

## Trigger and boundary

Use for explicit revisions and worker blockers. Do not create new plans, execute implementation, commit, or write OpenSpec artifacts. `plan-new` owns initial planning; `plan-do` owns execution and resumption. A revision ends with a validated, reviewed plan and released ownership; implementation stays with `plan-do`.

## Workflow

Execute these five stages in order:

### 1. State initialization, HEAD reconciliation, and ownership

1. Accept the plan path and feedback or blocker verbatim. Resolve the canonical worktree root, absolute Git directory, branch or detached marker, HEAD, and plan realpath. Record staged, unstaged, and untracked work with `git status --porcelain`; preserve unrelated edits.
2. Run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> show`.
3. If `show` reports `state_missing`: if any step is checked `[x]`, stop until the original durable state is restored (`Initialization and review operations` in `<package>/skills/plan-new/references/run-state.md`); otherwise initialize state with `run_state.py init`, supplying all `step_ids` and `step_dependencies` from `plan.py inspect`.
4. On `head_changed`, load and follow `HEAD reconciliation` in `<package>/skills/plan-new/references/run-state.md` before further state mutations. Retain every `pending_revalidation` obligation; implementation verification stays with `plan-do`.
5. Acquire ownership under `Ownership` in `<package>/skills/plan-new/references/run-state.md`: `claim` released ownership, or use `takeover` only with ended-run evidence (asking the recovery question and stopping otherwise).

### 2. Amendment dispatch (`worker` rewrite)

Read affected current code and the plan. Preserve existing step IDs, consecutive numbering, heading checkboxes (`[ ]` and `[x]`), and completed step contracts and evidence as immutable history. Amend unfinished steps in place, keep `## Summary` consistent, and append new step IDs to undo or extend completed behavior. Convert unneeded implementation into explicit verification under the same step ID and unchanged acceptance baseline.

On `design_drift`, first validate the design with `<package>/skills/design-new/scripts/design.py validate <design>` and require no diagnostics. If `design.py validate` exits non-zero or reports diagnostics, stop before editing the plan, route standalone runs to stage 5 to release ownership, and report the design diagnostics. Read the design change against the plan. Verify or amend steps, `## Acceptance` criteria, `S<k>` references, and seams so every step and criterion still delivers the design. Update the recorded `<sha256>` in `## Context` only after that delivery check passes, keeping completed step history immutable and routing changed criteria through stage 4.

Delegate the scoped plan rewrite to `<package>/harnesses/codex/worker.toml` (`Role resources` in `<package>/references/dispatch.md`) with `<package>/skills/plan-new/references/plan-format.md`, the verbatim feedback or blocker, affected step IDs, any referenced design path (and `<package>/skills/design-new/references/design-format.md` on `design_drift`), and assigned plan path. Add no role; edit only the plan in place.

### 3. Validation, independent review, and review receipt

Confirm the rewritten plan is visible in the repository of record, then run `<package>/skills/plan-new/scripts/plan.py preflight <plan> [--steps <IDs>]` over Context and changed or remaining steps. Resolve all diagnostics before review.

Dispatch `<package>/harnesses/codex/plan-reviewer.toml` only after reconciliation and a clean `preflight` pass; if an isolated reviewer reports a digest mismatch against the current plan, abort that call without recording a verdict and re-dispatch after reconciliation. Send the plan path and `owed: <step numbers>` covering changed, added, or newly inconsistent unfinished steps plus whole-plan Coverage and Design. Durable step statuses and `owed:` are authoritative over `[x]` ticks, so the reviewer inspects every step in `owed:` regardless of progress checkboxes.

Follow `<package>/references/dispatch.md` (`Correction rounds`: at most two correction rounds, re-running `preflight` after each plan edit) and `Review` / `Review receipt` in `<package>/skills/plan-new/SKILL.md`. Record `"result": "clean"` via `run_state.py review` only for the stabilized post-review digest when the complete review ends with `verdict: clean`. Unresolved findings leave an explicitly unready draft with no clean receipt; still proceed to stage 5 to release ownership.

### 4. Acceptance baseline and `amend`

1. If `accepted_digest` is `null` (an unaccepted draft), do not run `amend`: the clean `review` receipt recorded in stage 3 on the stabilized digest is sufficient, and `<package>/skills/plan-do/SKILL.md` establishes the accepted baseline via `accept` when execution is requested.
2. If `accepted_digest` is non-null and stage 3 produced a stabilized post-review plan, run `run_state.py amend` against that stabilized digest using the active `owner`, `prior_digest` set to `accepted_digest`, `step_ids`, `step_dependencies`, `affected_steps`, `invalidated`, `new_criteria`, and exact `criterion_text` from `## Acceptance` (`Amendments` in `<package>/skills/plan-new/references/run-state.md`).
3. Preserve accepted requirements; a blocker never authorizes weaker tests or removed requirements. Unchanged criteria and criterion text apply immediately, updating `accepted_digest` while preserving `pending_revalidation`, reset-step obligations, historical flags, and checkpoints. Changed criteria or criterion text park a `pending_proposal` (`authorization_pending`) and retain the former accepted baseline: present exact before/after criterion text for user decision, and record `"approve"` or `"reject"` through `amend` (`authorization`) when decided. Standalone revision performs no implementation and fabricates no recovery evidence.

### 5. Release ownership and finish

Run `run_state.py release` with the active `owner` and latest `expected_revision` before returning — including when stopping on unresolved review findings or awaiting user authorization on `pending_proposal` — so a subsequent `plan-do` run never encounters `owner_active`.

## Constraints

Stay on the current branch; create no worktree, merge, rebase, or commit. Leave checkboxes unchanged: they do not affect the digest and completion evidence belongs to `plan-do`.

Keep the plan in place. End with its repository-relative link, summary, decisions awaiting authorization, and blockers.
