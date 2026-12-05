---
name: spec-new
description: Create one new OpenSpec change through explore, propose, strict validation, and independent artifact review. Planning artifacts only, never code edits, no commits. Use for requests to propose or start an OpenSpec change; implementation belongs to spec-flow.
argument-hint: "[<change-request>]"
---

# Propose one new OpenSpec change

## Package resources

Resolve this package root from the absolute filesystem path used to load this `SKILL.md`: the file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Resolve every dispatched role through `<package>/scripts/role-profile.py` for the active harness, following `<package>/references/dispatch.md`; its effective profile owns model, effort policy, tools, and canonical instructions. Load each reference once per conversation under the dispatch reference's load-once rule; after a compaction resume, reload exactly the references this skill lists.

## Trigger and boundary

This skill fires on explicit requests to propose, start, or create one new OpenSpec change, in projects with an OpenSpec root — where `plan-new` refuses OpenSpec projects. It does not implement code, commit, archive, or start any execution workflow. Writes are confined to the new change directory under the project's `openspec/changes/` tree: planning artifacts only. Implementing an existing change belongs to `<package>/skills/spec-flow/SKILL.md`.

## Preflight

Finish these checks before writing artifacts.

- Run `openspec context --json` from the repository working directory. No OpenSpec root in the result is a blocker: report it and stop.
- Locate the project's generated `openspec-propose` skill in the project's configured skill locations or available project skills catalog. Missing integration stops the flow before artifact writes. Report the missing skill and the installed CLI's setup guidance: `openspec config profile` to enable the workflow, then `openspec update`.
- Require the bundled spec-reviewer resource listed by the dispatch reference, `<package>/harnesses/codex/spec-reviewer.toml`; complete the dispatch reference's delegation preflight for it.
- Derive a kebab-case change name from the request. A name colliding with an active change asks the user.
- Record the starting branch, HEAD, staged, unstaged, and untracked work. Preserve unrelated edits and the index. Stay on the current branch.

## Explore

Before the change is created, read the repository instructions, the context field `openspec context --json` reports per the generated `openspec-propose` skill's rules, the main specs of the capabilities the request touches, relevant archived changes, and the code the request touches. Verify every claim about existing behavior against that code. Material ambiguity affecting scope, behavior, compatibility, or acceptance criteria is batched into one user message and resolved before the change is created.

## Propose

Follow the generated `openspec-propose` skill exactly — scaffold with `openspec new change "<name>"`, read `openspec status --change <name> --json` for the build order, and write each artifact from `openspec instructions <artifact-id> --change "<name>" --json` in dependency order: proposal, spec deltas per capability, design, then tasks under the default schema. Never reconstruct artifacts by hand; the generated skill owns artifact production.

Start with the full existing requirement when changing behavior in place. For a scenario rename, use an explicit old-to-new mapping only if the installed schema documents it. If strict validation rejects the new heading, keep the old heading only when it still describes the updated scenario. Otherwise use a documented requirement replacement only if the installed workflow permits it and the request authorizes that replacement. Preserve unaffected scenarios and update their references. If there is no supported representation, report the schema blocker. Do not weaken validation or edit a base spec to make the delta pass.

## Validation

Run `openspec validate <name> --strict` before every review round and after every artifact correction, keeping the command and its output as evidence. A failed validation is corrected in the artifacts and re-run before any dispatch. Keep requirement bodies within the schema's length target on the first write: strict validation fails on style warnings as well as errors, and long carried-over base text is the usual source. After a correction that renames or moves a term — a requirement, a mechanism, a filter — grep the change directory for the superseded terms and update every stale cross-reference before validating; a zero-hit grep is part of the evidence.

Before the first dispatch, record an impact map in the planning artifacts. Trace each changed behavior to its implementation, consumers, tests, and maintained documentation copies. Search for the old behavior as well as the changed symbols. For rollout or rollback, trace the actual entry points, automatic triggers, and all writes. Assign each effect an implementation task, an acceptance check, or an explicit out-of-scope owner.

Before every review dispatch, verify the applicable anchors and red paths. Check each cited `file:line` against the source. Verify framework-dependent claims the same way: before an artifact states a config key, a security semantic, or a wiring behavior of the pinned framework, read the installed vendor source or the pinned documentation and confirm the exact form; a reviewer suggestion is a lead, not evidence. Run the narrowest available baseline compile or collection check that can reach the affected tests, without changing tracked files. Record its command and result. If the baseline fails or cannot be checked, state why; add a buildable or runnable baseline gate before the planned red run. Do not count setup, compile, or skip outcomes as evidence of a red assertion. Read the named fixtures, use the actual check arguments and transaction setup, and verify that the proposed inputs fail for the old behavior. For example, a sorting fixture must arrive in an order that cannot pass without sorting. Include affected existing tests and smoke checks in the tasks. Repeat the impact search for corrected requirements before re-review.

## Review

Dispatch one fresh independent agent on the spec-reviewer profile per round, per `<package>/references/dispatch.md` (`Role resources`, `OpenSpec change review`). Include the resolved role reference, the absolute package root, the repository of record, the user's request and material decisions, the change directory, and the schema provenance naming the workflow schema and artifact instructions consumed.

Findings stay inline. Resolve them by editing the artifacts, then rerun strict validation and dispatch a follow-up covering the changed artifacts, plus whole-change coverage when a requirement changed. If a prescribed fix requires a new mechanism decision, verify that mechanism against the installed framework source or the pinned documentation before writing it.

The correction-round gate is `<package>/references/dispatch.md` (`Correction rounds`). Delta: one approval may cover a batch of rounds. Every round in the batch applies only fixes the findings prescribe verbatim, reruns strict validation, and dispatches a follow-up review. Return to per-round approval when a round produces a finding outside the prescription or a new finding category. Only the exact response `verdict: clean` from a complete review closes the round clean.

## Finish

End with one outcome: `proposed: <name> — clean`, `proposed: <name> — findings remaining`, or `halted: <name> — <reason>`. Link the created artifacts by repository-relative path, summarize material decisions, remaining findings, and validation evidence, and state that implementation has not started and no commit was made. Approval gate: only user approval of the proposed change starts the next step — `<package>/skills/spec-flow/SKILL.md` with the change name — never this skill.
