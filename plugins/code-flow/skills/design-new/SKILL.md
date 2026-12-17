---
name: design-new
description: Create and independently review a durable feature design through explore, write, validation, and design-reviewer review. Design artifact only, never code edits or plans, no commits. Use for requests to design a feature before planning.
argument-hint: "[<change-request>]"
---

# Create and review a feature design

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Resolve every dispatched role through `<package>/scripts/role-profile.py` for the active harness. Follow `<package>/references/dispatch.md`; its effective profile owns model, effort policy, tools, and canonical instructions. Read `<package>/skills/design-new/references/design-format.md` for the shared design contract. Use `<package>/skills/design-new/scripts/design.py` for validation and digest generation. Load each reference once for each conversation under the dispatch reference's load-once rule. After a compaction resume, reload exactly the references this skill lists.

## Trigger and boundary

This skill fires on explicit requests to design a feature, write a feature design, or agree on what and why before planning. It refuses OpenSpec projects with `openspec_project`; see `<package>/references/artifact-review.md` (`OpenSpec boundary`). It writes only one English Markdown design at `designs/<slug>.md`. It never writes plans, edits code, makes commits, or starts `<package>/skills/plan-new/SKILL.md` or any execution workflow.

## Preflight

Finish these checks before writing any file.

- Check the repository root for an `openspec/` directory. If one exists, stop with `openspec_project` under `<package>/references/artifact-review.md` (`OpenSpec boundary`).
- Confirm the bundled design-reviewer resource `<package>/roles/design-reviewer.toml`. Complete `<package>/references/dispatch.md` (`Capability preflight`) for it.
- Derive a kebab-case `<slug>` from the request for `designs/<slug>.md`. If `designs/<slug>.md` already exists, refuse to overwrite it and ask the user for another slug or halt without editing the file.
- Record the starting branch, `HEAD`, and staged, unstaged, and untracked work. Preserve unrelated edits and the index. Stay on the current branch.

## Explore

Read the target repository instructions and any `GLOSSARY.md` or ADRs the repository keeps. Read the code, tests, and callers the request touches. Verify each claim about current behavior against that code. Batch material ambiguity about scope, behavior, boundaries, or tradeoffs into user questions. Resolve it before you draft. Never ask the user for facts that you can read in the repository.

## Write

Before you draft the design sections, identify the test seams for the requested behavior. Use the highest public surface already in the repository (CLI, HTTP endpoint, or public module API) under `<package>/skills/design-new/references/design-format.md` (`Testing and seams`). If no such public surface reaches the behavior, ask the user to confirm each new seam before you write `## Testing`.

Write the English design to `designs/<slug>.md` following `<package>/skills/design-new/references/design-format.md`:

- Include the sections in canonical order: `Problem`, `Solution`, `User stories`, `Decisions`, `Testing`, `Out of scope`, and optional `Open questions` (omit when empty).
- Write each story in `## User stories` as `N. As an? <actor>, I want <feature>, so that <benefit>` with consecutive integer IDs from `1`.
- Keep the design durable and anchor-free. Write no backticked path that contains `/` and no plan-form anchor outside fenced code blocks. Follow the prose rules cited by `<package>/skills/design-new/references/design-format.md` (`Paths, anchors, and prose`).

## Validation

Run `<package>/skills/design-new/scripts/design.py validate <design>` before every review round, and again immediately after every correction edit, before the next edit or the follow-up dispatch. Run it non-interactively, with stdin from the null device. Keep the command, exit status, and output as evidence. If `validate` reports `openspec_project`, halt immediately. Fix all other diagnostics in `designs/<slug>.md`. Re-run `design.py validate` until it exits `0` with empty `diagnostics`, before you dispatch review.

## Review

Dispatch one fresh independent agent on the `design-reviewer` profile (`<package>/roles/design-reviewer.toml`) for Round 1. Follow `<package>/references/dispatch.md` (`Role resources`) and `<package>/references/artifact-review.md` (`Artifact verifier contract`). Pass the resolved role reference (`role_source.path` and `role_source.sha256`) and the resolved harness with the exact resolver argv. Also pass the absolute package root, the repository of record, the design file path, and the user's request with material decisions.

Findings stay inline. Resolve actionable findings by editing `designs/<slug>.md`. After each fix batch, re-run `design.py validate` until it is clean, before the next fix batch or the follow-up dispatch. Then dispatch a follow-up review under `<package>/references/dispatch.md` (`Warm session continuity`). Send the prior round's findings and the changes that the corrections made to the Round 1 reviewer session. If the harness cannot send messages to a session, start a fresh agent.

Apply `<package>/references/artifact-review.md` (`Correction rounds`) with no delta. Allow at most two correction rounds. After them, get explicit user approval for each extra converging round. Only the exact response `verdict: clean` from a complete review closes the round clean.

## Finish

If a design exists on disk, run `<package>/skills/design-new/scripts/design.py digest <design>` to compute its SHA-256 pointer.

End with one outcome line: `designed: <slug> — clean`, `designed: <slug> — findings remaining`, or `halted: <slug> — <reason>`. Print the pointer line `design: <design-path> <sha256>` from `design.py digest` when you produced a design. Summarize material decisions, confirmed new seams, the findings left, and validation evidence. State that you created no plan, implementation has not started, and you made no commit. Name `plan-new` (`<package>/skills/plan-new/SKILL.md`) with the design path as the next step; never start `plan-new`.
