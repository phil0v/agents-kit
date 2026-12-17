# Design format

The shared contract for durable feature designs. `design-new` owns this contract, and
`skills/design-new/scripts/design.py` is its only parser and validator. `plan-new` and
`plan-revise` link here instead of restating these rules.

A design is English Markdown saved at `designs/<slug>.md`. It states what the change
must achieve and why, not which files or lines the implementation edits.

`design.py` refuses OpenSpec projects with the `openspec_project` diagnostic; see
`<package>/references/artifact-review.md` (`OpenSpec boundary`).

## Sections

A design carries these `##` sections, in this order:

1. `Problem` — what problem exists and why it matters.
2. `Solution` — the chosen behavior and architectural approach.
3. `User stories` — numbered user stories (grammar below).
4. `Decisions` — design-level choices and accepted tradeoffs.
5. `Testing` — public surfaces and test seams for verification.
6. `Out of scope` — what this design explicitly excludes.
7. `Open questions` — unresolved questions, or omitted when none exist.

`Problem`, `Solution`, `User stories`, `Decisions`, `Testing`, and `Out of scope`
are necessary sections. `Open questions` is optional: omit it when empty. A missing necessary
section fails validation with `missing_section`, a repeated section fails with
`duplicate_section`, and out-of-order sections fail with `section_order`.

Fenced code blocks (` ``` ` or `~~~`) are examples: their contents are never parsed
as sections, stories, paths, or anchors.

## User stories

Each story is one numbered item under `## User stories`:

```markdown
1. As an operator, I want a design digest command, so that plans can detect design drift.
```

- Grammar: `N. As an? <actor>, I want <feature>, so that <benefit>`.
- Story IDs are consecutive integers starting at `1`.
- A line that breaks the grammar fails validation with `story_format`. A repeated
  story ID fails with `duplicate_story_id`. A gap in numbering or an empty
  `## User stories` section fails with `missing_story_id`.

## Paths, anchors, and prose

A design stays durable and free of file paths and line anchors:

- No-path rule: outside fenced code blocks, any backticked span containing `/` and
  no whitespace fails validation with `path_in_design`.
- No-anchor rule: outside fenced code blocks, any plan-form anchor
  (`` `path:line` "quote" `` or single-quoted form) fails validation with
  `anchor_in_design`.
- Fenced-snippet exception: fenced code blocks (` ``` ` or `~~~`) are exempt from the
  no-path and no-anchor rules so interface sketches or CLI examples can appear there.

Follow the prose rules in
`<package>/skills/plan-new/references/plan-format.md` (`Prose`).

## Testing and seams

`## Testing` specifies the verification boundaries without naming implementation file paths:

- Seam rule: test through the highest public surface that is already in the repository
  before adding a new seam. Such a surface is a CLI, HTTP endpoint, or public
  module API.
- If no public surface that is already in the repository reaches the behavior, name a
  new seam in `## Testing`.
  Confirm each new seam with the user before planning.
- A design that removes behavior states in `## Testing` that the removal has
  no test of its own. It names the mechanical proof: the deletion, a zero-hit search,
  and the suite the change leaves behind.

## Plan pointer

A plan that implements a design records one pointer line in `## Context`:

```markdown
design: designs/feature.md 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

- An optional list bullet (`- `, `* `, or `+ `) can precede `design:`.
- `<path>` is unbackticked and repository-relative; `plan.py` applies its normal path
  checks (`absolute_path`, `escaping_path`, `symlink_escape`, `missing_file`).
- `<sha256>` is 64 hexadecimal digits produced by `design.py digest <design>`.
- Plans without a `design:` line keep their current diagnostics unchanged.
- When a valid pointer resolves to a design that is already in the repository,
  `## Acceptance` criteria cite `S<k>` tokens that match the design's `## User stories` IDs.

Plan-side diagnostics reported by `plan.py`:

- `design_malformed` — a second `design:` line in `## Context`, a backticked `<path>`,
  or a hash other than 64 hexadecimal digits.
- `design_drift` — the design file's current SHA-256 differs from the recorded `<sha256>`.
- `unknown_story_reference` — an `## Acceptance` criterion cites `S<n>` where `n` is
  not defined in the design's `stories`.
- `uncovered_story` — reported once, listing every story ID in the design's `stories`
  that no `## Acceptance` criterion cites.

## CLI

`design.py` exposes read-only commands and prints JSON on stdout. Exit 0 is success, 1 is
invalid or blocked input, and 2 is a usage failure or an input-output failure:

- `validate <design>` — emits `design`, `sha256`, and `diagnostics`.
- `digest <design>` — emits `design` and `sha256`, or `design` and `diagnostics` with
  exit 1 on `openspec_project`.
