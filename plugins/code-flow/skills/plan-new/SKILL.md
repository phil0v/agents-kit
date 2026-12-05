---
name: plan-new
description: Create and independently review an implementation plan grounded in the current repository. Use for requests to plan a change; never for execution, commits, or OpenSpec artifact writes.
argument-hint: "[<change-request>]"
---

# Create and review a plan

## Package resources

Resolve this package root from the absolute filesystem path used to load this `SKILL.md`: the file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations, resolving active-harness effective roles with `<package>/scripts/role-profile.py`.

Read `<package>/skills/plan-new/references/plan-format.md` for the shared plan contract. Use `<package>/skills/plan-new/scripts/plan.py` for parsing, validation, selection, digest, and anchor checks. Use `<package>/skills/plan-new/scripts/run_state.py` to record review receipts. If the request names a design, read `<package>/skills/design-new/references/design-format.md` and use `<package>/skills/design-new/scripts/design.py` to validate it and read its pointer.

From [run-state.md](references/run-state.md#state), load only: `State`, `Identity`, `Revision and locking`, `CLI protocol`, `Initialization and review operations`. Consult `Schema` or `Errors` when needed.

Stop on the `openspec_project` diagnostic; see `<package>/references/dispatch.md` (`OpenSpec boundary`).

## Trigger and boundary

This skill fires on explicit requests to plan a change, write an implementation plan, or prepare a plan before doing the work. It does not implement code, revise code, make commits, run `plan-do`, or start any execution workflow. It leaves the target repository's working tree untouched.

## Investigation

Before drafting, read the target repository's instructions, the relevant existing code, tests, callers, and at least one nearby established skill pattern. Gather repository facts with tool calls; ask only for decisions. Batch genuine decisions if choices affect scope or behavior, and word each question so that `yes` accepts the recommended answer. If every decision with settled prerequisites is answered, stop interviewing.

Size each step to one fresh context window. Prefer complete vertical slices, using additive expand/migrate/contract steps for broad migrations. For any step that makes two consumers share one source, such as a validator and the docs that describe it, or a config and the forms generated from it, state each consumer's current behavior and mark it preserved or changed, so behavior preservation is a stated decision rather than a review-round discovery. Before drafting a live-probe step, verify live-probe isolation, auth feasibility and behavior, and exact hook trigger inputs.

## Design input

If the request names a design, run `<package>/skills/design-new/scripts/design.py validate <design>` non-interactively with stdin from `/dev/null` and require exit `0` with empty `diagnostics`. Stop on `openspec_project` or design diagnostics.

Copy the `design: <path> <sha256>` pointer from `design.py validate` or `design.py digest` into `## Context` following `<package>/skills/design-new/references/design-format.md` (`Plan pointer`). Derive each `## Acceptance` criterion from a story in the design's `## User stories` and cite its `S<k>` IDs. Take test seams from the design's `## Testing` section, and name any new seam in the step contract.

## Plan location

Save English plans to `plans/<slug>.md`, or `plans/<ticket>/<slug>.md` when the request supplies a ticket. Derive `<slug>` from the request. If a file already exists at the chosen path, preserve it and ask whether to overwrite, append, or choose a new name; do not silently replace an existing plan.

## Validation

Before showing the plan to the user or sending it for review, run `<package>/skills/plan-new/scripts/plan.py validate <plan>` and `<package>/skills/plan-new/scripts/plan.py anchors <plan>`. Fix every diagnostic and anchor drift in the plan. Keep the validation result as evidence.

This skill keeps the separate `validate` and `anchors` calls instead of `preflight` on purpose: it loops over individual diagnostics while fixing a draft, so it needs the per-command payloads.

## Review

Resolve durable state before selecting owed steps under [Initialization and review operations](references/run-state.md#initialization-and-review-operations). Without state, checked steps block planning until state is restored; do not infer completion or rerun them. With state, its step statuses are authoritative over `[x]` progress ticks.

Before the first review dispatch, show the user the repository-relative plan link and the owed step list, and ask for approval to start the review. Do not dispatch the reviewer without that approval.

Send the plan path and all owed step IDs to `<package>/harnesses/codex/plan-reviewer.toml`. Owed steps are those not durably `done`, or all steps of a fresh unticked plan; `owed:` is authoritative over `[x]` ticks, so the reviewer inspects every step listed in `owed:` regardless of heading checkboxes. Follow `<package>/references/dispatch.md` (`Role resources`) to create a fresh independent agent using the reviewer's effective profile for the active harness, with its canonical `developer_instructions` carried by reference, the absolute package root, the plan path, and `owed: <step numbers>`.

Resolve returned findings by editing the plan. After each round, re-validate and re-check anchors, then request a follow-up review covering the steps the latest fixes changed or made newly inconsistent, plus whole-plan Coverage and Design if any acceptance criterion or common rule changed.

The correction-round gate is `<package>/references/dispatch.md` (`Correction rounds`); this skill adds no delta.

## Review receipt

Resolve the repository and plan identity before touching state. Initialize missing state only under the shared initialization rule with `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> init`, passing all `step_ids` and `step_dependencies` from `plan.py inspect`. `init` inspects the plan itself and refuses checked steps without durable state. Reuse existing state for the same plan; never omit completed dependencies or synthesize completion evidence.

Only record a clean review receipt for a complete review of the current revision with no actionable findings and the exact response `verdict: clean`. Missing, malformed, incomplete or `verdict: needs revision` responses produce no clean receipt, even if they contain a clean verdict elsewhere.

Map that response to `"result": "clean"` by running `<package>/skills/plan-new/scripts/run_state.py --state-root <state-root> review` with the current digest and the state's current `expected_revision`. This is a `review` mutation of the run state. Never record a receipt for an older digest: if the plan is edited after review, request a new review first.

Acceptance of the reviewed plan is not recorded here; `plan-do` records it with the run-state `accept` command at the first explicit execution request.

## Finish

End with the repository-relative plan link, step summary, material decisions and remaining blockers/findings. State that implementation has not started and no commit was made. Never automatically start `plan-do`.
