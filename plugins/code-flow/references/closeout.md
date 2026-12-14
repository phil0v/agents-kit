# Close-out procedure

Resolve `<package>` from the calling workflow's absolute package root. This reference owns the inspection and fix algorithm. Each rule is stated once, and other sections cite it. The wrap-up entrypoint owns scope selection, flags, and commit authorization. Load this reference when close-out starts. Complete its gates before the entrypoint's commit and report steps.

## Engine CLI

Coordinators drive the close-out state machine through `<package>/scripts/flow.py` (`python3 "<package>/scripts/flow.py" <command>`). It composes `review-snapshot.py`, `style-gate.py`, `review-manifest.py`, `context-pack.py`, and `role-profile.py` in one run directory:

1. `init --repo <repo> --harness <id>` discovers or reads scope, partitions exclusions and lockfile checks, and writes `flow-state.json` and `dispositions.json`.
2. `prepare-round --run-dir <dir>` runs or reuses the pre-round style gate, chooses the fast path or validated manifest, builds context packs and diff artifacts, captures the opening snapshot, and returns `dispatches[]` with `prompt_path` and `prompt_sha256` (a rendered Markdown dispatch prompt for each group).
   - `record-fixes` adds fix-changed files to a cumulative set. A `post-exit-correctness` or `final-style` round scopes to that set, the last recorded files, and added paths, carrying criteria bound outside that scope as evidence. `--changed-since-last` sets an exact scope; `--full-scope` keeps the full scope. `initial-correctness` always uses the full scope.
3. Dispatch each group with its rendered prompt unchanged. As each result returns, write its JSON to the path named in `next.commands` and run that `flow.py result --run-dir <dir> --result @<result path> [--merge]` argv unchanged. `result` stores the group result and reports `pending`; `--merge` folds a targeted retry's acceptance and `read:` into the stored result. A result without `dispatch_seconds` gets `received_at - dispatched_at`; the coordinator can still supply `dispatch_seconds` explicitly.
4. `ingest-round --run-dir <dir>` reads the stored results (refusing while any group is pending), captures the closing snapshot, checks `read:` coverage and acceptance gates, updates `dispositions.json`, and returns the next action (`fix`, `fix_terminal`, `ask_gate_approval`, `checks_and_ready`, `retry_acceptance`, or a stop or retry action). `retry_acceptance` returns `retry_dispatches[]` with rendered prompts (`targeted-correctness`, gap criteria only, budget 20 tool calls).
5. `approve-gate` (for `--gate`) and `record-fixes` (after worker fixes) update durable state before the next `prepare-round` or final checks.
6. `status --run-dir <dir>` is the single gate view. It returns `round_open`, `invalidated`, `pending_results`, `pending_retries`, `retry_mode`, `coverage_retries`, `acceptance_retries`, `passes_left`, `findings_open`, `summary`, and `next`.

Non-stop action outputs carry `next` (stop and invalidation actions, `init`, and `approve-gate` omit `next`). For open rounds, `next` carries `commands[]` (one for each group still owing a result, with a ready `argv` and `template`) and `then` (the next engine argv). `record-fixes`, `checks_and_ready`, and `ask_gate_approval` carry a single `next` (`run-check` carries `--run-id`). Run `flow.py` argvs unchanged; for `run-check` argvs, substitute the selected check command for `<check argv>`. After `fix_terminal`, `record-fixes` returns `checks_and_ready`; run affected checks and skip `prepare-round`.

## Inspection groups and gates

Before each round, assign every file in review scope to one group: at most 24 files and 3,000 added and deleted lines in each group, counting scoped untracked files by full line count. Groups fill in path order across directories. A file exceeding the line limit gets its own group. Keep related implementation and tests together when limits permit. Name binary files for inspection or as a limitation. Recompute groups when fixes add paths or exceed a limit.

The single-group fast path applies when post-exclusion `round_scope` fits within those limits. Initial, fix-added, and step 4 rounds use the fast path until merged post-exclusion `round_scope` exceeds those limits; qualifying scopes route to one unpartitioned group under the same coverage, acceptance, mutation, and step 4 skip rules.

A calling workflow can owe a pre-close-out verification pass over the scoped change (its caller verification duty, distinct from step 4's post-exit verification duty). When close-out receives an acceptance baseline, that duty rides the fused initial round and completes with it, so the calling workflow records that round as its verification pass. If wrap-up edits code after Round 1, attach the duty to the post-fix verification round; it satisfies the duty when all affected acceptance criteria verify clean against the baseline and no `openspec` change artifacts changed after Round 1. The calling workflow repeats its verification pass only when `openspec` change artifacts changed after Round 1 or an OpenSpec artifact check stays unverified.

Two scoped path sets never enter review scope:

- **Terminal-evidence paths**: archived plans under `plans/archive/`, ticket-grouping archive directories under `plans`, and archived spec artifacts under `openspec/changes/archive/` in an `openspec` repository.
- **Generated paths**: built-in lockfiles in the consistency table of `<package>/references/checks.md`, `flake.lock`, and paths declared by `## Generated paths` sections in repository instruction files (discovered in the same order `<package>/references/checks.md` reads `## Checks`).

`flow.py init` keeps excluded paths in `original_scope` and `excluded`, omitting them from `round_scope`, groups, `scoped_untracked`, the pre-round style gate, and fast-path counts. No reviewer reads or reports findings against them. Instead, the coordinator verifies each excluded path mechanically and records the result in round evidence:

- A terminal-evidence path passes when its archived body is byte-identical to its pre-archive source in the same scoped diff or matches the recorded archive receipt; an unverifiable archive move is a blocker with evidence, not a review finding.
- A generated path runs its lockfile consistency check under `<package>/references/checks.md` when one exists; if none exists, record the exclusion and path hash as a reported limitation.
- When exclusions empty the scope, record the mechanical verification for each path and dispatch no inspection round; the coverage gate passes vacuously, while checks and commit gates stay unchanged.

Each group gets a fresh agent dispatched with its rendered prompt from `prepare-round`. Agents can read across groups to check dependencies, while findings and `read:` stay anchored in the assigned group. Dispatch concurrency and rate-limit retries follow the Run section. One correctness reviewer pass spans all reviewer groups, so the three-pass limit is independent of group count; the final style pass never counts against that limit.

`flow.py` owns snapshot capture and comparison (`review-snapshot.py`) across each round's unfiltered non-terminal-evidence scope and reports `invalidated` in `flow.py status`. Capture errors, scope mismatches, unsupported file types, and unreadable inputs remain blockers.

A mutation mismatch invalidates the affected inspection evidence. When a mismatch occurs:

- Pause reconciliation and edits.
- Report the concurrent mutation and changed paths without guessing its writer.
- Establish stable inputs before the re-review of affected groups and dependencies.

A HEAD change or unbounded impact invalidates the whole round; establish a fresh baseline with two consecutive unchanged captures, then apply the same gate to the replacement inspection. Mutation invalidation preserves the review-pass and replacement-call limits, and exhausted limits stop the run. Apply this gate to every inspection round, including final style and post-exit verification. Out-of-scope mutations do not invalidate inspection evidence.

`flow.py ingest-round` normalizes repository-relative paths and enforces the `read:` coverage gate on every round, rejecting missing, unexpected, absent, or malformed `read:` lists even on a clean verdict. `flow.py status` tracks `coverage_retries`, `acceptance_retries`, `pending_retries`, and `retry_mode` for each group's one replacement call; if a gap or explicit blocker survives that retry, stop and report the gap.

Reviewers return one acceptance status for each checklist item in their review scope. This section owns the status spellings, `method`, and verification `source` (`reviewer.toml` points here). The initial pass covers every criterion; follow-up rounds carry forward prior evidence for unaffected criteria and reassess criteria that changed files could affect. Consolidate evidence across groups and rounds before marking a criterion met; when groups split a criterion, each states the part it covers. An unmet item is a Major finding for the fix loop and blocks clean close-out. For blocked or not-reached items:

- Missing evidence gets one targeted reviewer retry with that evidence; stop if still uncovered.
- A needed user decision stops the run immediately with that question.
- An item every assigned group marks `not reached` gets one targeted reviewer retry with the necessary context; stop if still uncovered.

| status | method | owner | source |
| --- | --- | --- | --- |
| `proven by test` | `test-inspection` | reviewer | Test file, case and relevant assertion covering the criterion; no execution claimed. |
| `met, untested` | `mechanical`, `manual` | reviewer or coordinator | Implementation file:line plus a named validation, its result, and the documentation or metadata it establishes. |
| `unmet` | `test-inspection`, `mechanical`, `manual` | reviewer or coordinator | Contradicting implementation, or a missing behavioral regression case and the assertion needed. |
| `not reached` | `manual` | reviewer | Assigned scope and the criterion portion implemented elsewhere. |
| `blocked` | `unavailable` | reviewer or coordinator | Necessary evidence or decision that is missing or unreadable. |
| `proven by test` | `executed-test` | coordinator | Inspected case plus matching command, scope and revision, exit status and saved log. Added by the coordinator; never returned by a reviewer. |

Keep `met, untested` distinct from `proven by test`. Documentation-only and trivial metadata criteria can pass by mechanical validation or documented manual inspection even when test tooling exists; do not invent artificial tests for them. Changed observable executable behavior still needs regression coverage under the applicable review rules; manual or mechanical evidence does not waive missing coverage. When rules exempt unavailable test tooling, report the limitation without claiming a test pass. Unavailable evidence keeps the item blocked.

Reviewers stay read-only and never run checks. A reviewer's `proven by test` (`method: test-inspection`) establishes coverage only; the coordinator alone reports `method: executed-test` by joining the inspected case to a matching executed passing check over the current inputs, recording command, exit status, and saved log. Stale results, unrun commands, unrelated passing suites, failed checks, and timeouts never support a passing-test claim.

Run outstanding checks after the inspection round. A check writing no scoped path, index entry, or HEAD change can run during inspection; formatters, fixers, and generators writing scoped paths must not, and a tripped mutation gate still invalidates the round. Edits wait for the round's gates. Acceptance and coverage retries stay in the current round with HEAD, the index, and scoped paths unchanged.

## Round evidence

Round evidence applies the evidence-by-reference contract in `<package>/references/dispatch.md`: coverage lists, finding evidence excerpts, fix verification output beyond the bound, and pre-executed diff artifacts travel as referenced files anchored by path, SHA-256, and line count. `flow.py` maintains the `dispositions.json` ledger in the shared run directory (id, severity, file:line, root cause, fix classification, disposition, round index) and references it by path and SHA-256 in rendered prompts. Coverage and acceptance gates apply to referenced content, never to summaries. Inline text carries only findings and dispositions; conversation reports under Run stay unchanged alongside the ledger.

## Shared run artifacts

`flow.py init` creates or uses one repository-external run directory accessible to the coordinator and delegated agents (for example, `mktemp -d /tmp/code-flow-wrap-up.XXXXXXXX`). Reuse `AGENTS_RUN_ID` when set, or generate one at close-out start, and export it for every script call (`flow.py`, `run-check.py`, and underlying scripts) regardless of `usage-metrics`. Store manifests, snapshots, style-gate reports, check results, and check logs there, and set `TMPDIR` to it for `run-check.py`. Each receiver verifies path and SHA-256 before relying on an artifact (falling back to a validated bounded inline packet or reporting unavailable evidence). Remove temporary artifacts only after all rounds and reports finish.

## Gate

Under `--gate` the run reviews without fixing or executing project tools. Dispatch the step 1 inspection round without running the style gate, formatters, linters, or project checks. Supply no gate report. The style reviewers inspect every rule family. Verify each finding and stated root cause against code and constraints, then present every surviving finding with severity, location, and root cause. Ask the user for a fix decision. Before approval, keep worktree bytes and the index untouched; do not delegate fixes, stage files, or enter a fix loop. A declined gate ends the run with the findings reported unedited and nothing committed. After approval, run the normal mutating pre-round style gate and its fix loop, then continue the standard run from fix delegation for surviving review findings. These edits invalidate affected review evidence and need the normal follow-up checks and review. Approval covers the fixes; recorded authorization still governs the commit.

## Pre-round style gate

`flow.py prepare-round` runs or reuses `style-gate.py` over non-excluded scoped paths on disk (`os.path.lexists`, omitting deleted or renamed-away paths), deferring execution under `--gate` until approval. Zero paths on disk skips `style-gate.py` and classifies the round as documentation-only. A `.style-gate.json` `"tools"` config at the repository root replaces same-named discovered tools; exit 2, malformed config, deadline exhaustion, tool timeout, or launch failure is a blocker reported with evidence. Report every `uncovered` entry as a limitation.

For explicitly authorized diagnostic runs only (never before `--gate` approval), `--check-only` selects non-writing formatter checks and disables Ruff and golangci-lint fixes. A Go formatting diff is a diagnostic even on exit 0; unexpected mutations under `--check-only` are blockers, and a failed check, formatting diff, timeout, or unexpected mutation never establishes clean coverage.

Without `--gate`, or after approval, record exit-`0` formatter mutations in the report as mechanical edits (not review findings); their post-format `sha256` stays valid without rerunning. Delegate lint diagnostics to `worker` with the report excerpt and exact check argv (`<package>/references/dispatch.md`), then rerun the gate and affected checks until the gate exits 0 (consuming no review pass or replacement call). Stop with evidence if no in-scope edit can fix a diagnostic.

A gate report is clean and reusable when `deadline_exceeded` is `false`, `gate_fingerprint` matches `--fingerprint`, current bytes or symlink targets (`os.readlink`) match each post-run `sha256`, every file has `uncovered: []`, and every tool has `exit_status: 0`, empty `diagnostics`, `timed_out: false`, and `skipped: false` (all-`tools: []` reports qualify). It is also a verified gate report (`--gate-report` in `role-profile.py` and prompt attachment) when at least one file has non-empty `tools` (tool-less files with `tools: []` stay valid alongside gated files). In-run exit-`0` formatter mutations (`mutated: true`) stay valid; any hash mismatch or later edit invalidates the report. With a verified report, skip only `rule_family_coverage` families (`RULE_FAMILY_COVERAGE` in `style-gate.py`) covered by clean tools; without one, every family stays in scope.

After exclusions, a round is documentation-only when the clean gate report has no path with a configured tool (no file-extension or naming heuristic substitutes for it). Recompute this for each round. A documentation-only round omits the style section (`include_style_section` false), records final style as reused in round evidence and the close-out report, keeps correctness, acceptance, and verification unchanged, and follows `<package>/references/checks.md` for checks. Under `--gate`, Round 1 carries no report and keeps the style section; omission applies first after approval's gate run.

## Pre-round checks

Split the narrow tier (Selection item 2 of `<package>/references/checks.md`). Checks that write a scoped path, an index entry, or HEAD, and their `worker` fixes, run before `flow.py prepare-round`; rerun affected checks before `prepare-round`. Start read-only narrow checks in background terminals with Run step 1 inspector dispatch, collect results before step 3, and route failures to step 2 fix delegation. Under `--gate`, defer narrow checks until approval. Other checks keep Run step 3 timing.

## Run

1. Dispatch one review round over the scoped change.
   - Use one fused inspector for each group under the `reviewer` profile (`round_kind` set to `initial-correctness`), with the style section active (`include_style_section` true) unless the round is documentation-only under Pre-round style gate. Model-and-effort routing in `<package>/references/dispatch.md` applies unchanged.
   - Run `flow.py prepare-round` (see `Engine CLI` and `Inspection groups and gates`) to build the manifest or fast-path inputs, context packs, pre-executed diff artifacts, and rendered prompts.
   - Verify the `prompt_sha256` of each group in the round with one command before the first dispatch. Dispatch each group with its rendered prompt (`prompt_path`) unchanged. Inspectors resolve the applicable review reference through `<package>/references/dispatch.md` (`Review routing`) unless named in constraints or the packet.
   - A missing necessary review resource stops the run.
   - The fused inspector judges every assigned hunk once and returns one report with two clearly separated sections.
     - The correctness section carries Critical, Major, and Minor verdict counts, findings (severity, repository-relative `file:line`, what breaks, triggering input or path, root cause, suggested fix), and the acceptance checklist (`status`, `method`, `source` from `<package>/roles/reviewer.toml`).
     - The style section appears unless Pre-round style gate's documentation-only classification omits it; each item uses `<package>/roles/style-reviewer.toml`'s format.
     - One `read:` list serves both sections. Each group's one replacement call in a round covers gaps from both sections together.
   - Start groups in order and start the next group when a call returns, keeping at most `wave_size` (4) inspectors running at one time. Keep at most six agents in flight: the coordinator plus at most five subthreads (worker, reviewer, scout, and tool-runner). On a rate-limited or failed call, keep each completed result, reduce `wave_size` by one, and retry only failed or incomplete calls within the replacement allowance. Do not increase `wave_size` again in that run. A `wave_size` of one that is still rate-limited is an infrastructure blocker: stop, report the provider error, and wait for a new user instruction. Waves are not rounds; coverage, acceptance, and mutation gates close at round level.
   - Budget rules: a fused initial round counts as one correctness reviewer pass against the three-pass limit; its style section seeds the final style pass's changed-since-last-style-pass scope; a documentation-only round completes no style pass and records reuse under Pre-round style gate.
   - Return each result through `flow.py result` (the `next.commands` argv) as it returns; `ingest-round` runs when `pending` is empty. `retry_acceptance` dispatches the `retry_dispatches` prompts; return those through `result --merge`.
   - Wait for every result, and pass the coverage and acceptance gates for every agent before editing.

Every script invocation in close-out carries the `AGENTS_RUN_ID` exported under Shared run artifacts. Never depend on `usage-metrics` being installed.

2. Verify each finding and its stated root cause against the code and constraints.
   - The root cause is the decision, rule, or pattern that produced the finding, not just the reported symptom.
   - Correct a wrong root cause or supply a missing one before delegation. Decline any finding that does not survive verification, with its reason.
   - Delegate every surviving Critical, Major, and Minor finding to `worker`. Send its root cause and exact task-named check argv (`<package>/references/dispatch.md`). Also send the formatter or linter checks left uncovered by the verified gate report over touched files.
   - Combine findings that share a root cause into one task, and keep independent causes separate. Preserve each finding's disposition. Eliminate each cause rather than patch its symptom.
- Each surviving fix returns with a `mechanical` or `semantic` classification, as `<package>/roles/worker.toml` defines it. Record that classification with its disposition in `dispositions.json` to drive step 4's mechanical narrowing.
- `ingest-round` returns the starting partition in `worker_batches`. After root-cause verification, merge two batches if they name one root cause. Send disjoint batches to parallel workers under step 1's dispatch rule.
- This reference owns the `disable-fail-restore` standard (`<package>/roles/worker.toml` defers here):
   - For each behavioral regression test a fix adds or reworks, disable the fix, observe the test fail for the expected reason, and restore the fix.
   - Skip `disable-fail-restore` when the fix adds or reworks no behavioral regression test. If the live sequence is genuinely undemonstrable, state that in one line instead of claiming verification.
- If a fix legitimately rewords prose pinned by an exact-sentence or fragment test assertion, update that pin in the same worker task and report `"pin updated"`. An unreported broken pin is a finding against the fix batch.
- When a fix needs another path, pass it through `flow.py record-fixes` with its reason so `flow.py prepare-round` recomputes merged post-exclusion `round_scope`, groups, fast-path eligibility, diffs, and acceptance routing. Include the path in affected checks, and exclude and preserve unrelated paths and edits.

3. Run the checks that `<package>/references/checks.md` selects for the final scoped changes, from the relevant repository root.
   - Discover and execute them following that reference.
   - Reuse a still-valid passing result recorded in this run instead of rerunning it. Rerun only checks whose evidence is missing, stale, or invalidated.
   - Keep long output in a temporary log, and record exit status.
   - Delegate failures caused by the change to `worker`, and rerun affected checks.
   - A failure whose cause cannot be resolved within scope stops the run with the evidence.
   - Fix loops rerun only the checks covering the fixed files, under the Selection rule in `<package>/references/checks.md`.
   - The full-suite and integration tier follows the once-only rule in `<package>/references/checks.md`. See Selection item 1 in `<package>/references/checks.md` for which runs leave out the full-suite and integration tier.
   - If no checks exist, report that limitation.
   - Affected checks can run concurrently with inspection dispatch or next-round manifest preparation; the full-suite and integration tier still runs once at the last readiness gate.

4. After step 3, run the verification round according to the mode (`flow.py init --mode`):
   - `fast`: after step 2's fixes and step 3's checks, skip the verification round unless a closed round recorded a Critical finding or an unmet acceptance criterion (`record-fixes` returns `checks_and_ready`). Name the skipped verification round as a limitation in the close-out report. If a Critical finding was fixed or an acceptance criterion was unmet, continue with one `standard` verification round.
   - `standard` (default): dispatch one verification round (`round_kind` `post-exit-correctness`) over the fix delta (`diff_kind` `fix-delta`, `include_style_section` false) under the `reviewer` profile with the rendered prompt from `flow.py prepare-round` unchanged. It confirms every fix eliminated its stated root cause, checks changed files for regressions, retains prior review evidence for untouched files, and reassesses affected acceptance criteria. A new Critical or Major finding sends the run back to step 2 while correctness passes remain. If no Critical or Major finding and no unmet criterion stay open, `flow.py ingest-round` returns `fix_terminal` (or `checks_and_ready` if no findings stay open); route surviving `<package>/standards/code-design.md`, `<package>/standards/code-style.md`, and Minor findings to step 5.
   - `thorough`: dispatch one fused final round (`round_kind` `post-exit-correctness`, `include_style_section` true unless skipped below) over the files changed since the first style-review round and their directly affected dependencies, and each fused fallback round over files changed since the last completed pass and their directly affected dependencies. The fused inspector returns one report with the verification section first and the style section second, sharing one `read:` list. The routing conditional in `<package>/references/dispatch.md` keys on `post-exit-correctness`; `final-style` and its validation stay untouched. The final style pass never counts against the correctness budget, and style findings, coverage, and acceptance evidence for untouched files carry forward. On non-documentation rounds where files changed but the last style pass's findings were all carried or declined without edits, record style as reused and carry no style edits from the initial final round (fallback rounds and style fixes that changed files keep the style pass active unless documentation-only). On a documentation-only scope under Pre-round style gate, `prepare-round` sets `include_style_section` false; record reuse in round evidence and the close-out report.
   - Pass limit and fallback: each verification or fallback round counts as one correctness reviewer pass against the three-pass limit. The last pass stays reserved for verification; route its findings through step 5 without another fix round. New Critical or Major findings send the run back to step 2 while correctness passes remain. Close verification immediately only when no Critical, Major, `<package>/standards/code-design.md`, `<package>/standards/code-style.md`, or Minor findings stay open.
   - Skip and narrowing rules: skip the verification round and reuse prior coverage and findings if Round 1 needed no fixes or no files changed since the last completed pass. If a completed correctness pass returns only Minor or code-style findings and every acceptance criterion is met, `flow.py ingest-round` returns `fix_terminal`; delegate those fixes under step 2, run affected checks, and close with no further review round (in standard Round 1 and `thorough` mode, a Major, Critical, `code-design.md` finding, or unmet criterion keeps verification; `fast` follows its Critical or unmet rule above). Narrow the verification or fallback round file by file from step 2's `mechanical` or `semantic` classifications, passing surviving semantic paths to `flow.py prepare-round --changed-since-last`. Drop any file whose only changes since the last completed pass are `mechanical`, verified by hash equality against the gate report's post-format `sha256` or tool log hash; its passing rerun of affected checks closes verification (record in round evidence and the acceptance table with method `mechanical`). A missing classification, hash mismatch, or `semantic` change keeps the file in scope. When narrowing empties the scope, dispatch no round.
   - Gates and dispositions: pass the coverage gate and acceptance gate for every agent before dispositioning or exiting to step 5. Verify each finding and its root cause against the code and constraints, declining unsupported ones with a reason, without delegating edits before step 5. A surviving `<package>/standards/code-design.md` breach is a necessary fix for step 5; an unresolved or declined breach prevents a clean close-out and the commit. Route supported `<package>/standards/code-style.md` improvements and surviving Minor findings to step 5, carrying declined or unfixable ones into the report. A coverage or agent-result gap surviving the round's replacement call stops the run; if confined to the style section of a returned `thorough` result, record it as a reported limitation naming the unread files or failed operation. A dispatch that cannot start or returns no result stops the run.

5. Exit the verification or fallback round through one branch.
   - Evaluate the unresolved Critical or Major stop gate first. An unresolved Critical or Major finding ends the run with root-cause evidence telling why it exists and why it cannot be resolved within the agreed scope. It prevents a clean close-out and the commit, with no further edits.
   - If no surviving `<package>/standards/code-design.md`, supported `<package>/standards/code-style.md`, or Minor findings stay open, skip combined exit fixes and step 6.
   - If not, delegate surviving `<package>/standards/code-design.md`, supported `<package>/standards/code-style.md`, and Minor fixes in one combined `worker` pass under step 2's rules, and record each fix's `mechanical` or `semantic` classification with its finding disposition in `dispositions.json`.
   - Run the affected checks once under step 3's rules. A failed check whose cause cannot be resolved within scope stops the run with the evidence.
   - An unresolved or declined `<package>/standards/code-design.md` breach prevents a clean close-out and the commit. Carry any declined or unfixable `<package>/standards/code-style.md` or Minor finding into the report.
   - In `standard` and `fast` modes, those combined exit fixes and affected checks close the run (`record-fixes` returns `checks_and_ready`); skip step 6. In `thorough` mode, continue to step 6.

6. Apply this step when step 5's combined exit fixes changed files.
   - Applies in `thorough` mode only. In `standard` and `fast` modes, step 5 closes the run.
   - Apply step 4's `mechanical` hash-verified exclusion rule to the files changed by the combined exit fixes.
   - Skip step 6 if the combined exit fixes changed no files. Also skip it if that rule excludes every changed file and the affected checks pass. Step 4's verification pass and each excluded file's recorded check evidence then close post-exit verification.
   - If not, keep every file with any `semantic` change, missing classification, or hash mismatch in scope. Review only those files and their directly affected dependencies.
   - Dispatch one fresh grouped `reviewer` round (`post-exit-correctness`) over those files through `flow.py prepare-round` after combined exit fixes and affected checks pass. On non-documentation scopes, `prepare-round` keeps `include_style_section` true; record style as reused and carry no style edits from this correctness-only verification round.
   - Verify each finding and its stated root cause against the code and constraints as in step 2. Decline findings that do not survive verification, with their reason. Record dispositions in `dispositions.json`.
   - Any surviving Critical or Major finding, or any unresolved or declined `<package>/standards/code-design.md` breach, ends the run. Report its root cause. It blocks a clean close-out and commit with no further edits.
   - Delegate surviving `<package>/standards/code-design.md` and Minor fixes to `worker` under step 2's rules. Rerun the affected checks. If any `<package>/standards/code-design.md` breach remains unresolved or declined, or if the terminal check rerun fails, stop with the evidence and block close-out and commit. If not, those fixes and checks are terminal with no further review round.

The coordinator prints one report for each inspection round (first correctness, verification, final style, and post-exit verification). Print this round summary in the conversation before the next round or the close-out report:

- Round number and kind.
- Scope and group count.
- Verdict counts of the round (Critical, Major, and Minor).
- Findings found, declined, and fixed with root causes.
- Acceptance-criteria movement.
- Check results.
- Next step.

A round that stops the run still prints its summary ahead of the stop report.

Dispatch every role using the effective profile selected through `<package>/references/dispatch.md`. If delegation or that profile's model or supported effort is unavailable, stop. Report which necessary implementation or independent inspection could not run.

A blocked, failed, or incomplete result is not a pass. Use the round's one replacement call for each group to supply missing context, recover a failed call, or fill all reported coverage, list, and acceptance gaps together. If it still falls short, stop and report the gap. Keep HEAD, the index, and scoped paths unchanged while an inspection is running.
