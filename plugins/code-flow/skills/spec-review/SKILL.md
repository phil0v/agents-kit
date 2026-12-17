---
name: spec-review
description: Review and correct one existing OpenSpec change's planning artifacts through strict validation and independent review rounds until a clean verdict or an explicitly unready draft. Planning artifacts only, never code edits, no commits. Use for reviewing an existing OpenSpec change; creation belongs to spec-new, implementation to spec-flow.
argument-hint: "<change> [<request-or-decisions>] [<prior-findings>]"
---

# Review one OpenSpec change

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Resolve `spec-reviewer` through `<package>/scripts/role-profile.py` for the active harness. Follow `<package>/references/dispatch.md` (`Effective profiles`, `Role resources`). Load each reference once for each conversation under its load-once rule. After a compaction resume, reload exactly the references this skill lists.

## Inputs and stop conditions

Confirm these inputs: the change name, the user's request and material decisions, and the schema provenance. The change name is an `openspec/changes/<id>/` directory that already exists in the current repository. The schema provenance names the workflow schema and the artifact instructions consumed. Confirm `<package>/roles/spec-reviewer.toml`. Complete capability preflight as `<package>/references/dispatch.md` specifies.

Stop with `halted: <name> — <reason>` if the repository has no `openspec/` directory or if the change does not exist. Stop the same way if the request, the material decisions, or the schema provenance are missing after one ask. The reviewer returns `blocked` without them.

## Validation

Run `openspec validate <name> --strict` from the planning repository root before every review dispatch, and again immediately after every correction edit, before the next edit or the follow-up dispatch. Keep the command and its output as evidence. Correct failed validation in the change's artifacts before any dispatch. After a correction that renames or moves a term, grep the change directory for superseded terms and update stale cross-references before validating. Then run the claim sweep in `<package>/references/artifact-review.md` (`OpenSpec change review`).

## Review rounds

Dispatch one fresh independent agent on the `spec-reviewer` profile for Round 1. For follow-up correction rounds, reuse that reviewer session under `<package>/references/dispatch.md` (`Warm session continuity`) if the harness supports it. If not, start a fresh agent. Follow `<package>/references/dispatch.md` (`Role resources`) and `<package>/references/artifact-review.md` (`OpenSpec change review`). Include the resolved role reference, the absolute package root, the repository of record, and the user's request and material decisions. Include the change directory and the schema provenance. Include the claim-sweep report path and its SHA-256 from the current artifact revision. In a correction round, also include the prior findings and the changed-artifacts scope. Keep findings inline.

## Corrections

Resolve findings by editing only the change's own artifacts. After each fix batch, rerun strict validation and the claim sweep, and repair any new diagnostic, before the next fix batch or the follow-up dispatch. Then dispatch a follow-up review of the changed artifacts, plus whole-change coverage when a requirement changed. If a prescribed fix requires a new mechanism decision, verify that mechanism against the installed framework source or pinned documentation before you write it. Check the change name before every dispatch. If edits move the change's scope so the name no longer reflects the content, rename the change directory under `openspec/changes/` with `mv`. Update every reference to the old name inside the change directory. Rerun strict validation under the new name. Report a reference outside the change to the user instead of editing it. A rename that collides with an active change asks the user. Never weaken validation, edit a base spec or code to make a delta pass, stage, or commit. Invoking this skill authorizes the review and correction of these artifacts; each round needs no further approval.

## Gate

Follow `<package>/references/artifact-review.md` (`Correction rounds`): allow at most two correction rounds. When the limit is exhausted with converging findings, present the findings that remain with a proposed ruling for each. One explicit user approval authorizes one further round. If unresolved findings remain without convergence, leave the change as an explicitly unready draft with no clean review receipt. Only the exact response `verdict: clean` closes a round clean.

## Finish

End with one outcome line: `reviewed: <name> — clean`, `reviewed: <name> — findings remaining (unready draft)`, or `halted: <name> — <reason>`. Link artifacts by repository-relative path. Summarize findings and their resolution. Keep validation evidence. State that implementation has not started and that you made no commit. Approval gate: only user approval starts the next step — `<package>/skills/spec-flow/SKILL.md` with the change name.
