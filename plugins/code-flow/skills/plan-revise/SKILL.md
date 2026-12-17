---
name: plan-revise
description: Amend remaining work in an accepted plan while preserving completed history and accepted criteria. Use for explicit amendments and worker blockers; a standalone revision does not implement the plan.
argument-hint: "[<plan-path>] [<feedback-or-blocker>]"
---

# Amend a plan

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations, resolving active-harness effective roles with `<package>/scripts/role-profile.py`.

Read `<package>/skills/plan-new/references/plan-format.md` for plan syntax and digest semantics. Use `<package>/skills/plan-new/scripts/plan.py` for parsing, validation, selection, digest, and anchor checks. Use `<package>/skills/plan-new/scripts/run_state.py` to manage durable state, ownership, review receipts, and accepted-baseline amendments. On `design_drift`, read `<package>/skills/design-new/references/design-format.md` and validate the design with `<package>/skills/design-new/scripts/design.py`.

From `<package>/skills/plan-new/references/run-state.md`, load only: `State`, `Identity`, `Revision and locking`, `Ownership`, `Step lifecycle`, `Checkpoints and drift`, `Amendments`, `CLI protocol`, `Initialization and review operations`, `Execution and ownership operations`, `Amendment operation`. Consult `Schema` or `Errors` when needed.

Stop on the `openspec_project` diagnostic; see `<package>/references/artifact-review.md` (`OpenSpec boundary`).

## Trigger and boundary

Use for explicit revisions and worker blockers. Do not create new plans, execute implementation, commit, or write OpenSpec artifacts. `plan-new` owns initial planning; `plan-do` owns execution and resumption. A revision ends with a validated, reviewed plan and released ownership; implementation stays with `plan-do`.

## Workflow

Execute these five stages in order:

### 1. State initialization, HEAD reconciliation, and ownership

1. Accept the plan path and feedback or blocker verbatim. Resolve the canonical worktree root, absolute Git directory, branch or detached marker, HEAD, and plan realpath. Record staged, unstaged, and untracked work with `git status --porcelain`; preserve unrelated edits.
2. Run `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> show`.
3. If `show` reports `state_missing`, apply two rules. If any step is checked `[x]`, stop until the original durable state is restored (`Initialization and review operations` in `<package>/skills/plan-new/references/run-state.md`). If no step is checked `[x]`, initialize state with `run_state.py init`, and supply all `step_ids` and `step_dependencies` from `plan.py inspect`.
4. On `head_changed`, load and follow `HEAD reconciliation` in `<package>/skills/plan-new/references/run-state.md` before further state mutations. Retain every `pending_revalidation` obligation; implementation verification stays with `plan-do`.
5. Acquire ownership under `Ownership` in `<package>/skills/plan-new/references/run-state.md`: `claim` released ownership, or use `takeover` only with ended-run evidence. Without that evidence, ask the recovery question and stop.

### 2. Amendment dispatch (`worker` rewrite)

Read affected current code and the plan. Preserve the current step IDs, consecutive numbering, and heading checkboxes (`[ ]` and `[x]`). Preserve completed step contracts and evidence as immutable history. Amend unfinished steps in place, keep `## Summary` consistent, and append new step IDs to undo or extend completed behavior. Convert unneeded implementation into explicit verification under the same step ID and unchanged acceptance baseline.

On `design_drift`, first validate the design with `<package>/skills/design-new/scripts/design.py validate <design>`. Accept only a result with no diagnostics. If `design.py validate` exits non-zero or reports diagnostics, stop before editing the plan. Route standalone runs to stage 5 to release ownership, and report the design diagnostics. Read the design change against the plan. Verify or amend steps, `## Acceptance` criteria, `S<k>` references, and seams so every step and criterion still delivers the design. Update the recorded `<sha256>` in `## Context` only after that delivery check passes. Keep completed step history immutable. Route changed criteria through stage 4.

Delegate the scoped plan rewrite to `<package>/roles/worker.toml`. Follow `Role resources` in `<package>/references/dispatch.md`. Give it `<package>/skills/plan-new/references/plan-format.md`, the verbatim feedback or blocker, and the affected step IDs. Give it the assigned plan path and any referenced design path. Add `<package>/skills/design-new/references/design-format.md` on `design_drift`. Add no role; edit only the plan in place.

### 3. Validation, independent review, and review receipt

Confirm that the rewritten plan is visible in the repository of record. Then run `<package>/skills/plan-new/scripts/plan.py preflight <plan> [--steps <IDs>]` over Context and the steps that changed or are not yet done. Resolve all diagnostics before review.

Dispatch `<package>/roles/plan-reviewer.toml` only after reconciliation and a clean `preflight` pass. If an isolated reviewer reports a digest mismatch against the current plan, abort that call without a recorded verdict. Re-dispatch after reconciliation. Send the plan path and `owed: <step numbers>`. The list covers changed, added, or newly inconsistent unfinished steps, plus whole-plan Coverage and Design. Durable step statuses and `owed:` are authoritative over `[x]` ticks. So the reviewer inspects every step in `owed:` regardless of progress checkboxes.

Follow `<package>/references/artifact-review.md` (`Correction rounds`: at most two correction rounds; rerun `preflight` after each plan edit) and `Review` / `Review receipt` in `<package>/skills/plan-new/SKILL.md`. Record `"result": "clean"` through `run_state.py review` only for the stabilized post-review digest, and only when the complete review ends with `verdict: clean`. Unresolved findings leave an explicitly unready draft with no clean receipt. Still proceed to stage 5 to release ownership.

### 4. Acceptance baseline and `amend`

1. If `accepted_digest` is `null` (an unaccepted draft), do not run `amend`. The clean `review` receipt recorded in stage 3 on the stabilized digest is sufficient. `<package>/skills/plan-do/SKILL.md` establishes the accepted baseline with `accept` when the user requests execution.
2. If `accepted_digest` is non-null and stage 3 produced a stabilized post-review plan, run `run_state.py amend` with `replacement_digest` set to the digest of the stabilized post-review plan. Supply the active `owner`, `prior_digest` set to `accepted_digest`, `step_ids`, `step_dependencies`, `affected_steps`, `invalidated`, and `new_criteria`. Supply the exact `criterion_text` from `## Acceptance` (`Amendments` in `<package>/skills/plan-new/references/run-state.md`).
3. Preserve accepted requirements; a blocker never authorizes weaker tests or removed requirements. If criteria and criterion text are unchanged, the amendment applies immediately. It updates `accepted_digest` and preserves `pending_revalidation`, reset-step obligations, historical flags, and checkpoints. Changed criteria or criterion text park a `pending_proposal` (`authorization_pending`) and retain the former accepted baseline. Present the exact criterion text before and after the change for a user decision. When the user decides, record `"approve"` or `"reject"` through `amend` (`authorization`). A standalone revision performs no implementation and fabricates no recovery evidence.

### 5. Release ownership and finish

Run `run_state.py release` with the active `owner` and latest `expected_revision` before you return. This includes a stop on unresolved review findings and a wait for user authorization on `pending_proposal`. So a subsequent `plan-do` run never encounters `owner_active`.

## Constraints

Stay on the current branch; create no worktree, merge, rebase, or commit. Leave checkboxes unchanged: they do not affect the digest and completion evidence belongs to `plan-do`.

Keep the plan in place. End with its repository-relative link, summary, decisions awaiting authorization, and blockers.
