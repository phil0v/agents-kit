# Plan format

The shared contract for implementation plans. `plan-new` owns this contract and
`skills/plan-new/scripts/plan.py` is its only parser and validator; `plan-do` and
`plan-revise` link here instead of restating these rules.

A plan is English Markdown saved at `plans/<slug>.md`, or
`plans/<ticket>/<slug>.md` when the request supplies a ticket.
`plans/backlog/` is a reserved unticketed location, never a ticket grouping.

## Completed plan archive

The archive conditions are: all necessary steps are proven `done`;
`pending_revalidation` is empty; the single wrap-up close-out is clean. Then
plan-do archives the completed plan before its own scoped commit. Move `plans/<slug>.md` to
`plans/archive/YYYY-MM-DD-<slug>.md`, using the local completion date. Preserve
ticket grouping by moving `plans/<ticket>/<slug>.md` to
`plans/<ticket>/archive/YYYY-MM-DD-<slug>.md`. A plan under the reserved
unticketed `plans/backlog/` location archives to `plans/archive/` like a root
plan; `plans/backlog/archive/` is never a valid archive destination. Keep the
plan body unchanged, including criteria, decisions, progress and history;
update current pointers without rewriting historical evidence. Include both
move paths in the scoped commit.

Under `--no-commit`, leave the plan at its active path. Draft, blocked or
incomplete plans and standalone plan-revise runs never archive. An archived
plan is terminal evidence, excluded from active selection and execution;
explicit `validate` and `inspect` remain available for historical inspection.

Keep run state under its original identity and key. Before moving, retain the
original identity, plan digest and content SHA-256. After moving, verify the
same digest and bytes. Then persist a passing archive verification check
through the `close` request's `checks` metadata, alongside the actual wrap-up
checks. The check entry's `archive` object records repository-relative
`original_path`, `archive_path`, `plan_digest` and `sha256`. Store final hashes for the archived
path and other scoped files; preserve earlier checkpoints and evidence at
their original paths. This receipt is terminal evidence, never permission to
execute under an archived identity. Do not rekey, recreate or migrate state,
change `plan_realpath`, or bypass identity checks. Inspect the receipt with the original identity. A
subsequent HEAD change still requires normal explicit reconciliation, and the
archive does not become an active plan.

Never overwrite an archive destination. If the destination already exists,
resume only under three conditions. The original state's archive receipt must
prove this exact pair of original and archive paths, the digest, and the
SHA-256. The source must be absent. The target must match both recorded
hashes. If not, stop with the collision. A failed move, a failed verification,
or a failed state receipt blocks readiness and commit; preserve both evidence
and files for recovery. Before readiness, persist the final receipt with the
original identity, the active owner, and the current revision. If interrupted
after the move but before a receipt, report the incomplete archive. Do not
guess the identity or treat target existence as success.

### Terminal archive recovery

Before active-plan validation, an explicit missing original path or archived
path enters this terminal preflight. An archive path identifies a candidate
original only through the exact dated layout above; confirm that mapping from
the receipt of the original state. Load `show` using the original
`plan_realpath` and state key, never the archive as identity. Four cases block
recovery: missing state or receipt, an invalid path pair, a source that is
still present, or a mismatched target. Never `init`, rekey, migrate, or invent
an identity to continue.

The receipt must show these facts. Its original and archive paths, digest, and
SHA-256 match the target. Every necessary state step is `done`.
`pending_revalidation` is empty. `close_out.status` is `ready` with complete
passing wrap-up and archive checks.
Verify all final file hashes. Run `plan.py validate` and `plan.py inspect` on
the archived body solely as terminal evidence. Compare its digest, completed
steps, acceptance identifiers, and recorded criterion text with the accepted
baseline and the matching clean review. Those parser commands do not
change state identity. Missing or stale acceptance evidence or review evidence
blocks terminal recovery. Do not start review or execution again.

Keep the normal identity, branch, HEAD, ownership and revision gates. Before
any mutation, continue the active owner or claim released ownership; takeover
requires ended-run evidence. Use the latest `expected_revision`. On
`head_changed`, use the shared run-state HEAD procedure to inspect the original
stored identity. A read-only already-committed report needs Git proof of a
reachable scoped commit after the stored HEAD. That commit must satisfy four
conditions. Its parent is that HEAD. Its paths exactly match the recorded
scope. Its original plan is deleted, and its archive blob matches the receipt.
Its scoped blob hashes and modes match the verified final files. Report the
hash and any outstanding state HEAD mismatch without mutating state. Mere
target existence is not commit proof. If not, follow normal explicit HEAD
reconciliation before mutations; any resulting revalidation obligation blocks
this terminal route.

Resume only unfinished terminal receipt and commit work, with the original
state and the scoped commit authorization already given. Do not fall through
into active validation, initialization, acceptance, review, step dispatch or
another wrap-up. Under `--no-commit`, report verified terminal evidence without staging
or committing; do not undo the archive. Invalid receipts, collisions or
unresolved obligations block the commit and need recovery, not active
execution of the archived plan.

`plan.py` and `run_state.py` refuse OpenSpec projects with the `openspec_project`
diagnostic; see `<package>/references/artifact-review.md` (`OpenSpec boundary`).

## Sections

A plan carries these `##` sections, in this order:

1. `Context` — repository facts the steps rely on; anchors and an optional
   `design:` pointer are allowed here.
2. `Summary` — one row for each changed file.
3. `Steps` — the numbered steps (grammar below).
4. `Acceptance` — `- A<n>. <criterion>` bullets with stable `A1`, `A2`, … identifiers.
5. `Decisions` — plan-level decisions already made.
6. `Out of scope` — what the plan does not touch.
7. `Open questions` — questions not yet answered.
8. `Verification` — the commands that prove the plan as a whole.

A plan must carry `Context`, `Summary`, `Steps`, `Acceptance`, and
`Verification`. `Decisions`, `Out of scope`, and `Open questions` are optional.
Omit them when they would carry no content, because an absent section reads as
empty. If present, they keep the semantics below. The parser enforces the
order above over the sections present. A deviation fails validation with
`section_order`.

Fenced code blocks are examples: their contents are never parsed as sections,
steps, paths, or anchors.

### Design pointer

If a plan implements a design, `## Context` carries one `design: <path> <sha256>`
line matching `<package>/skills/design-new/references/design-format.md`
(`Plan pointer`). `plan.py` validates that pointer and reports its diagnostics
(`design_malformed`, `design_drift`, `unknown_story_reference`, `uncovered_story`).

### Migration from the removed Checklist section

Plans written under the earlier contract carried a `## Checklist` section
duplicating every step ID and title, with progress ticks living there. That
section is removed: each step heading now carries its own checkbox and the
tick records progress on the heading. A plan still containing a `## Checklist`
section fails validation with `obsolete_section`; to migrate, delete the
section and move each tick onto the matching step heading.

## Steps

Each step is one independently verifiable behavior:

```markdown
1. [ ] Add flag call — one-line title.
   depends on: none
   acceptance: A1
   creates: src/extra.py
   - Contract prose naming repository-relative paths such as `src/app.py`.
   - An exact source anchor, rests on `src/app.py:1` "def greet():".
   done when: greet calls flag
   test: python3 -m unittest tests.test_app -v
```

- Every step heading carries a checkbox: `N. [ ] <title>` while the step is
  open, `N. [x] <title>` once it is done. The checkbox is necessary. A bare
  `N. <title>` heading fails validation with `missing_step_checkbox`. Its state
  is progress only: `inspect` reports it as the step's `done` flag and the
  digest ignores it. Durable step statuses in `run_state.py` and the
  caller-supplied `owed:` step list are authoritative over `[x]` ticks during
  execution and plan review.
- Step IDs are consecutive integers starting at 1. Amend IDs in place and append
  new ones; this release has no step-removal or supersession grammar.
- `depends on: <IDs|none>` — comma-separated step IDs. Cycles, self-references,
  unknown IDs, and non-numeric values are rejected before execution.
- `acceptance: <A-IDs>` — comma-separated criteria this step delivers; every
  named ID must exist in `## Acceptance` and every step names at least one.
  Every criterion listed in `## Acceptance` must be named by at least one step.
  If not, the reviewer raises a coverage gap. An amendment that adds a
  criterion must also name the step that delivers it.
- `creates: <paths>` — optional comma-separated files the step brings into
  existence. A backticked path that does not exist on disk is valid only when
  some step declares it as a creation.
- A step that removes or replaces behavior names the tests and
  test-only fixtures it deletes in its contract. Its `test:` proves the removal
  with a zero-hit search for the removed symbol, route, label or selector over
  source and tests. The step writes no absence test unless a live guard
  enforces the absence.
- `done when: <observable result>` and `test: <command|assertion>` are necessary.
  `test: none -- <reason>` (em dash accepted) records an explicit exemption.
  Name the seam in `test:` and test through the highest public surface that
  exists. If none of those surfaces reaches the behavior, name the new seam in
  the step contract. When the deliverable is contract prose, pin short
  distinctive phrases and their placement in the `test:` greps, not full
  sentences. A full-sentence pin makes every later style finding on that
  wording a plan amendment. A phrase pin keeps the verification intent and
  leaves the wording fixable within the agreed meaning. A phrase pinned by a
  line-based grep must sit contiguous on one source line. Select a pin length
  that fits, so prose wrapping never splits a pinned phrase.
- Contract bullets are free prose read by the worker; everything a worker
  needs is in its step or the common content before `## Steps`.

## Acceptance

Each `- A<n>. <criterion>` bullet states observable behavior and is verifiable
on its own. Include its proving command if one exists. If `## Context` carries
a `design:` pointer, cite `S<k>` story IDs so every story in the design is
covered.

## Prose

New plans and new amendments use ASD-STE100 for these parts: step titles,
contract bullets, `done when`, and the prose in `Context`, `Acceptance`,
`Decisions`, `Out of scope` and `Open questions`. Do not rewrite a plan that already exists or that is in the
archive.

The rules are:

- Use one word for one meaning.
- Write a condition as an explicit `if` clause.
- Do not use a stand-in verb such as "it does".

Sentence length is not limited. The wording rules do not apply to anchors
and their quoted lines, backticked spans, paths, `test:` commands and
fenced code:

- `plan.py validate` checks anchors and path spans exactly, so their wording
  is fixed.
- A `test:` command runs as written, so its wording is fixed.
- Fenced code is example text.

## Paths and anchors

- File references are repository-relative paths in backticks. Absolute paths
  (`/…`, `~/…`), escaping paths (`../…`), and symlinks that resolve outside the
  repository are rejected.
- Path-check every backticked span that contains a `/` and no whitespace. The
  span must exist on disk or appear verbatim in some step's `creates:` (exact
  string — `plugins/x` and `plugins/x/` are different tokens). Environment
  expressions such as `$AGENTS_HOME/metrics/usage.jsonl` and home paths such as
  `~/.agents` are not repository paths. Name them in prose without backticks.
- An anchor pins a claim to source:
  `` `path:line` "exact quoted line" `` or
  `` `path:line` 'exact quoted line' ``. Use the single-quoted form when the
  source line itself contains a double quote. The quote must equal the full
  stripped source line. Anchor checks accept a quote that moved to another
  line. A quote that no longer appears is drift (`anchor_missing`). A quote
  that matches several lines is `anchor_ambiguous`. A missing file is
  `anchor_source_missing`. Quotations are never rewritten by similarity.
  Plan-do repairs drift by re-pinning the quotation to the current exact
  source line under [anchor-amendment.md](anchor-amendment.md). The digest
  ignores anchor spans, so a re-pin never invalidates review.
- An anchor pins a claim about code the step does not change. A step that
  rewrites a line anchors a neighboring line it leaves alone. A step that must
  rewrite the anchored line drops the anchor and states the claim without one.
- A line that contains both `"` and `'` cannot be anchored. Anchor a
  neighboring line, or state the claim without an anchor. A cut quote reports
  `anchor_unparsable`.

## Open questions

A question is open if it can be stated precisely and is not yet answered. A
question that cannot be stated precisely is investigation, not an open question.
Record each open question as a bullet under `## Open questions` and mark it
`- [resolved] …` once answered. An unresolved question naming `step <n>` or `steps …`
(case-insensitively) blocks each named step until resolved. An unresolved
question with no step reference blocks every step not yet done until resolved.

## Digest and review

`plan_digest` is SHA-256 over the plan text with exactly two normalizations.
First, checkbox state: in a step heading or a bullet checkbox, `[x]` reads as
`[ ]`. Second, anchor spans: `` `path:line` "quote" `` reads as `` `path` ``.
Every other byte counts. So rewording a requirement, a dependency, a path,
or a test invalidates review. Ticking a step heading or re-pinning an anchor
does not invalidate it. A quotation is live evidence, not a reviewed
requirement. The anchor checks against current source prove freshness at
every preflight. So the automatic re-pin in
[anchor-amendment.md](anchor-amendment.md) needs no new review or receipt.

## Run state

Durable execution state, identity, operations and recovery are defined in
[run-state.md](run-state.md). Load the sections selected by the calling workflow.

## CLI

`plan.py` exposes read-only commands and prints JSON on stdout. An exit code of
0 is success, and 1 is invalid or blocked input. An exit code of 2 is a usage
failure or an input or output failure:

- `validate <plan> [--steps <IDs>]` — parse and validate; diagnostics carry stable codes. When `--steps` is given, the unresolved-open-question check applies to only those step IDs. Questions with no step reference still block. This matches `anchors --steps`.
- `inspect <plan>` — validation plus steps in dependency order, each with its
  `done` tick state, and the digest; the payload carries no checklist key.
- `waves <plan>` — validation, the digest, and the unfinished steps grouped in
  parallel waves by dependency order and disjoint owned paths. Each wave carries
  its step IDs (`steps`), `parallel`, and `owned_paths`.
- `select [directory]` — the sole `plans/` candidate, or the sorted candidate
  list when zero or several candidates exist. It excludes archive directories
  at both root and ticket levels. It never chooses the newest silently.
- `anchors <plan> [--steps <IDs> | --unfinished]` — exact-anchor checks for the
  given steps, unfinished `[ ]` steps when `--unfinished` is set, or all steps
  when omitted, plus the `Context` section.
- `preflight <plan> [--steps <IDs>]` — the entry check that combines the OpenSpec
  refusal, `validate`, and `anchors` in one payload under `stages`, in that
  order. A failing stage skips the stages after it.

Validation runs before any execution; a plan with diagnostics or anchor drift
is not executable.

`plan.py` and `skills/spec-list/scripts/spec-list.py` load the shared
`<package>/scripts/repository.py` helper. Install the complete package and
preserve skill symlinks. A copy of an individual skill directory does not
supply its package-level dependencies. See
`<package>/references/dispatch.md` (`Package resources`).
