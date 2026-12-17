---
name: spec-new
description: Create one new OpenSpec change through explore, propose, strict validation, and independent artifact review. Planning artifacts only, never code edits, no commits. Use for requests to propose or start an OpenSpec change; implementation belongs to spec-flow.
argument-hint: "[<change-request>]"
---

# Propose one new OpenSpec change

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Resolve every dispatched role through `<package>/scripts/role-profile.py` for the active harness. Follow `<package>/references/dispatch.md`; its effective profile owns model, effort policy, tools, and canonical instructions. Load each reference once for each conversation under the dispatch reference's load-once rule. After a compaction resume, reload exactly the references this skill lists.

## Trigger and boundary

This skill fires on explicit requests to propose, start, or create one new OpenSpec change. It applies to projects with an OpenSpec root, where `plan-new` refuses OpenSpec projects. It does not implement code, commit, archive, or start any execution workflow. Write only planning artifacts, inside the new change directory under the project's `openspec/changes/` tree. `<package>/skills/spec-flow/SKILL.md` owns the implementation of a change that already exists.

## Preflight

Finish these checks before writing artifacts.

- Run `openspec context --json` from the repository working directory. No OpenSpec root in the result is a blocker: report it and stop.
- Locate the project's generated `openspec-propose` skill in the project's configured skill locations or available project skills catalog. Missing integration stops the flow before artifact writes. Report the missing skill and the installed CLI's setup guidance: `openspec config profile` to enable the workflow, then `openspec update`.
- Confirm the bundled spec-reviewer resource that the dispatch reference lists, `<package>/roles/spec-reviewer.toml`. Complete the dispatch reference's capability preflight for it.
- Derive a kebab-case change name from the request. A name colliding with an active change asks the user.
- Record the starting branch, HEAD, staged, unstaged, and untracked work. Preserve unrelated edits and the index. Stay on the current branch.

## Explore

Before you create the change, read the repository instructions. Read the context field that `openspec context --json` reports under the generated `openspec-propose` skill's rules. Read the main specs of the capabilities the request touches, relevant archived changes, and the code the request touches. Verify every claim about current behavior against that code. Batch material ambiguity that affects scope, behavior, compatibility, or acceptance criteria into one user message. Resolve it before you create the change.

## Propose

Follow the generated `openspec-propose` skill exactly. Scaffold with `openspec new change "<name>"`. Read `openspec status --change <name> --json` for the build order. Write each artifact from `openspec instructions <artifact-id> --change "<name>" --json` in dependency order. The order is proposal, spec deltas for each capability, design, then tasks under the default schema. Never reconstruct artifacts by hand; the generated skill owns artifact production.

Write each artifact to the artifact standards in `<package>/references/artifact-review.md` (`Artifact verifier contract`, `Artifact standards`); the project's schema instructions keep ownership of artifact format.

Start with the full current requirement when you change behavior in place. For a scenario rename, use an explicit old-to-new mapping only if the installed schema documents it. If strict validation rejects the new heading, keep the old heading only when it still describes the updated scenario. If not, use a documented requirement replacement only if the installed workflow permits it and the request authorizes that replacement. Preserve unaffected scenarios and update their references. If there is no supported representation, report the schema blocker. Do not weaken validation or edit a base spec to make the delta pass.

## Validation

Run `openspec validate <name> --strict` before every review round, and again immediately after every artifact correction edit, before the next edit or the follow-up dispatch. Keep the command and its output as evidence. Correct a failed validation in the artifacts and rerun it before any dispatch. Keep requirement bodies within the schema's length target on the first write. Strict validation fails on style warnings as well as errors. Long carried-over base text is the usual source. After a correction that renames or moves a term, grep the change directory for the superseded terms. Such a term is a requirement, a mechanism, or a filter. Update every stale cross-reference before you validate. A zero-hit grep is part of the evidence. Check the change name before every dispatch. If edits move the change's scope so the name no longer reflects the content, rename the change directory under `openspec/changes/` with `mv`. Update every reference to the old name inside the change directory. Rerun strict validation under the new name. Report a reference outside the change to the user instead of editing it. A rename that collides with an active change asks the user.

Before the first dispatch, record an impact map in the planning artifacts. Trace each changed behavior to its implementation, consumers, tests, and maintained documentation copies. Search for the old behavior as well as the changed symbols. Mark each affected test keep, update, or delete. Mark a test of removed behavior delete. For rollout or rollback, trace the actual entry points, automatic triggers, and all writes. Assign each effect an implementation task, an acceptance check, or an explicit out-of-scope owner.

Before every review dispatch, verify the applicable anchors and red paths. Check each cited `file:line` against the source. Verify framework-dependent claims the same way. Before an artifact states a framework fact, read the installed vendor source or the pinned documentation. A framework fact is a config key, a security semantic, or a wiring behavior of the pinned framework. Confirm the exact form. A reviewer suggestion is a lead, not evidence. Run the narrowest available baseline compile or collection check that can reach the affected tests, without changing tracked files. Record its command and result. If the baseline fails or you cannot check it, state why. Add a buildable or runnable baseline gate before the planned red run. Do not count setup, compile, or skip outcomes as evidence of a red assertion. Read the named fixtures. Use the actual check arguments and transaction setup. Verify that the proposed inputs fail for the old behavior. For example, a sorting fixture must arrive in an order that cannot pass without sorting. Include the affected tests that are already in the repository in the tasks under their mark, and the smoke checks too. Repeat the impact search for corrected requirements before re-review.

Before every dispatch, run the claim sweep in `<package>/references/artifact-review.md` (`OpenSpec change review`). `claim-sweep.py` checks cited anchors, attributes, `new Class(` inventory counts, and task-order path introductions across the repository through `git grep`. Verify each constructor or collaborator membership claim not covered by an anchor before dispatch.

## Review

Dispatch one fresh independent agent on the spec-reviewer profile for Round 1. Follow `<package>/references/dispatch.md` (`Role resources`) and `<package>/references/artifact-review.md` (`OpenSpec change review`). Include the resolved role reference, the absolute package root, the repository of record, and the user's request and material decisions. Include the change directory and the schema provenance that names the workflow schema and artifact instructions consumed. Include the claim-sweep report path and its SHA-256 from the current artifact revision.

Findings stay inline. Resolve them by editing the artifacts. After each fix batch, rerun strict validation and the claim sweep, and repair any new diagnostic, before the next fix batch or the follow-up dispatch. Then dispatch a follow-up review of the changed artifacts (plus whole-change coverage when a requirement changed) under `<package>/references/dispatch.md` (`Warm session continuity`). Send it to the Round 1 reviewer session if the harness supports it. If not, start a fresh agent. If a prescribed fix requires a new mechanism decision, verify that mechanism against the installed framework source or the pinned documentation before you write it.

The correction-round gate is `<package>/references/artifact-review.md` (`Correction rounds`). Delta: one approval can cover a batch of rounds. Every round in the batch applies only fixes the findings prescribe verbatim, reruns strict validation, and dispatches a follow-up review. Return to approval for each round when a round produces a finding outside the prescription or a new finding category. Only the exact response `verdict: clean` from a complete review closes the round clean.

## Finish

End with one outcome: `proposed: <name> — clean`, `proposed: <name> — findings remaining`, or `halted: <name> — <reason>`. Link the created artifacts by repository-relative path. Summarize material decisions, the findings that remain, and validation evidence. State that implementation has not started and that you made no commit. Approval gate: only user approval of the proposed change starts the next step — `<package>/skills/spec-flow/SKILL.md` with the change name — never this skill.
