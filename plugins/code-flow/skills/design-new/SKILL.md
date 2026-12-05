---
name: design-new
description: Create and independently review a durable feature design through explore, write, validation, and design-reviewer review. Design artifact only, never code edits or plans, no commits. Use for requests to design a feature before planning.
argument-hint: "[<change-request>]"
---

# Create and review a feature design

## Package resources

Resolve this package root from the absolute filesystem path used to load this `SKILL.md`: the file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Resolve every dispatched role through `<package>/scripts/role-profile.py` for the active harness, following `<package>/references/dispatch.md`; its effective profile owns model, effort policy, tools, and canonical instructions. Read `<package>/skills/design-new/references/design-format.md` for the shared design contract. Use `<package>/skills/design-new/scripts/design.py` for validation and digest generation. Load each reference once per conversation under the dispatch reference's load-once rule; after a compaction resume, reload exactly the references this skill lists.

## Trigger and boundary

This skill fires on explicit requests to design a feature, write a feature design, or agree on what and why before planning. It refuses OpenSpec projects with `openspec_project`; see `<package>/references/dispatch.md` (`OpenSpec boundary`). It writes only one English Markdown design at `designs/<slug>.md`. It never writes plans, edits code, makes commits, or starts `<package>/skills/plan-new/SKILL.md` or any execution workflow.

## Preflight

Finish these checks before writing any file.

- Check the repository root for an `openspec/` directory; if one exists, stop with `openspec_project` per `<package>/references/dispatch.md` (`OpenSpec boundary`).
- Require the bundled design-reviewer resource `<package>/harnesses/codex/design-reviewer.toml` and complete `<package>/references/dispatch.md` (`Capability preflight`) for it.
- Derive a kebab-case `<slug>` from the request for `designs/<slug>.md`. If `designs/<slug>.md` already exists, refuse to overwrite it and ask the user for another slug or halt without editing the file.
- Record the starting branch, `HEAD`, and staged, unstaged, and untracked work. Preserve unrelated edits and the index. Stay on the current branch.

## Explore

Read the target repository instructions, any `GLOSSARY.md` or ADRs the repository keeps, and the existing code, tests, and callers the request touches. Verify each claim about existing behavior directly against that code. Batch material ambiguity affecting scope, behavior, boundaries, or tradeoffs into user questions and resolve it before drafting; never ask the user for facts you can read in the repository.

## Write

Before drafting the design sections, identify the test seams for the requested behavior, preferring the highest existing public surface (CLI, HTTP endpoint, or public module API) per `<package>/skills/design-new/references/design-format.md` (`Testing and seams`). If no existing public surface reaches the behavior, ask the user to confirm each new seam before writing `## Testing`.

Write the English design to `designs/<slug>.md` following `<package>/skills/design-new/references/design-format.md`:

- Include the sections in canonical order: `Problem`, `Solution`, `User stories`, `Decisions`, `Testing`, `Out of scope`, and optional `Open questions` (omit when empty).
- Write each story in `## User stories` as `N. As an? <actor>, I want <feature>, so that <benefit>` with consecutive integer IDs from `1`.
- Keep the design durable and anchor-free: no backticked paths containing `/` and no plan-form anchors outside fenced code blocks, and follow the prose limits cited by `<package>/skills/design-new/references/design-format.md` (`Paths, anchors, and prose`).

## Validation

Run `<package>/skills/design-new/scripts/design.py validate <design>` before every review round and after every correction, running non-interactively with stdin from the null device and keeping the command, exit status, and output as evidence. If `validate` reports `openspec_project`, halt immediately. Fix all other diagnostics in `designs/<slug>.md` and re-run `design.py validate` until it exits `0` with empty `diagnostics` before dispatching review.

## Review

Dispatch one fresh independent agent on the `design-reviewer` profile (`<package>/harnesses/codex/design-reviewer.toml`) per round under `<package>/references/dispatch.md` (`Role resources`, `Artifact verifier contract`). Pass the resolved role reference (`role_source.path` and `role_source.sha256`), the resolved harness and exact resolver argv, the absolute package root, the repository of record, the design file path, and the user's request with material decisions.

Findings stay inline. Resolve actionable findings by editing `designs/<slug>.md`, then re-run `design.py validate` until clean and dispatch a follow-up review with the prior round's findings and what corrections changed.

Apply `<package>/references/dispatch.md` (`Correction rounds`) with no delta: allow at most two correction rounds, then require explicit user approval per additional converging round. Only the exact response `verdict: clean` from a complete review closes the round clean.

## Finish

If a design exists on disk, run `<package>/skills/design-new/scripts/design.py digest <design>` to compute its SHA-256 pointer.

End with one outcome line: `designed: <slug> — clean`, `designed: <slug> — findings remaining`, or `halted: <slug> — <reason>`. Print the pointer line `design: <design-path> <sha256>` from `design.py digest` when a design was produced, summarize material decisions, confirmed new seams, remaining findings, and validation evidence, and state that no plan was created, implementation has not started, and no commit was made. Name `plan-new` (`<package>/skills/plan-new/SKILL.md`) with the design path as the next step; never start `plan-new`.
