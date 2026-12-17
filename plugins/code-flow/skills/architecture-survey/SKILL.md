---
name: architecture-survey
description: Survey a repository or one direction for architecture refactoring candidates and write one ranked Markdown report to docs/architecture-survey.md. Edits no code and starts no design. Use when the user asks for an architecture survey, refactoring candidates, or deepening opportunities, or invokes `architecture-survey` directly.
argument-hint: "[<direction>]"
---

# Survey the architecture for refactoring candidates

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Read `<package>/references/dispatch.md` at that root and apply its `## Package resources` section for resource locations.

Read `<package>/standards/code-design.md` for the design vocabulary, `<package>/standards/test-quality.md` for the test vocabulary, and `<package>/skills/architecture-survey/references/lenses.md` for the survey lenses and the candidate card. Load them under the load-once and compaction rules of `Package resources` in `<package>/references/dispatch.md`.

## Trigger and boundary

This skill edits no code. It writes only `docs/architecture-survey.md`, and it creates the `docs/` directory if it is missing. It starts no design and makes no commit. Use only the vocabulary of `<package>/standards/code-design.md` and `<package>/standards/test-quality.md`, and the lens names of `<package>/skills/architecture-survey/references/lenses.md`. Candidate cards cite paths in the target repository.

## Scope

- An area is a top-level directory under the repository root. Root-level files form one area named `(root)`.
- Count file touches with `git log -200 --name-only --pretty=format:`. Each listed path is one touch of its file and of its area.
- Rank only areas that contain a tracked path; a touch on a path that is no longer tracked counts for no area.
- No direction: the scope is every tracked path (`git ls-files`). Rank the areas by touch count, highest first, then area name in byte order. If the repository has no commit, halt.
- A direction is a path prefix or a glob over tracked paths. The scope is the tracked paths that the direction matches. If the direction matches no tracked path, halt. A concept name that matches no tracked path also halts. If the repository has no commit, every touch count is 0.

## Explore

Before the scan, read any `GLOSSARY.md` or ADRs the repository keeps. Do not re-open a recorded decision.

## Scan

Complete `<package>/references/dispatch.md` (`Capability preflight`) for one generic agent; if it blocks the dispatch, halt. Dispatch one fresh generic agent under the generic-agent paragraph of `<package>/references/dispatch.md` (`Role resources`). Name no bundled role. On a listed harness, resolve the model and effort with `<package>/scripts/role-profile.py --harness <id> --role reviewer`. On an unlisted harness, use the `agentic` profile and leave unrequested runtime defaults unchanged.

Pass the absolute package root, the repository of record, the scope, `<package>/skills/architecture-survey/references/lenses.md`, `<package>/standards/code-design.md`, and `<package>/standards/test-quality.md`. With no direction, pass all areas in rank order, with no cut. State in the prompt that the agent edits no file. The agent returns candidates, each with its lenses, file paths, and evidence.

If the agent fails, halt and write no report. The agent fails if it returns an error, times out, returns an incomplete result, or asks a question instead of a list of candidates. A result is incomplete if a candidate has no lenses or no file paths, or if the agent marks the result as partial. For a `Speculative` candidate, its inference counts as its evidence. A completed scan that returns zero candidates is not a failure.

## Report

Write `docs/architecture-survey.md` as Markdown with no CDN assets. Replace the file on each run. If the file cannot be written, halt.

- Write one candidate card for each candidate. Use the form of the `lenses.md` card, with its strength and any ADR conflict.
- Rank the cards by these keys in this order. First, ADR conflict: cards without one come first. Then strength: `Strong`, then `Worth exploring`, then `Speculative`. Then the sum of the touches of the card's files in the last 200 commits, highest first. Then the first file path in byte order. Then the candidate title in byte order.
- End the report with the first-ranked card as the one top recommendation. Propose no interface yet.
- If the agent returns no candidate, write that no candidate was found and give no top recommendation.

## Finish

In the `surveyed:` and `halted:` lines, `<scope>` is `repository` if no direction is named. If not, it is the direction as given.

- No candidate: finish with `surveyed: <scope> — <path> — 0 candidates`. Ask no question about candidates and do not name the next design step.
- One or more candidates: finish with `surveyed: <scope> — <path> — <n> candidates`. Then ask which candidate to explore, and name `design-new` (`<package>/skills/design-new/SKILL.md`) as the next step. Never start it.
- Halt: finish with `halted: <scope> — <reason>` in each of these cases. The direction matches no tracked path. No direction is named and the repository has no commit. `Capability preflight` blocks the agent dispatch. The scan agent fails. The report file cannot be written.
