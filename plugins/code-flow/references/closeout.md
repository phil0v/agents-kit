# Close-out procedure

Resolve `<package>` from the calling workflow's absolute package root. This reference owns close-out gates, limits, and execution rules; the wrap-up entrypoint owns scope selection, flags, and commit authorization.

## Engine CLI

Coordinators drive close-out through `python3 "<package>/scripts/flow.py" <command>`, which composes `review-snapshot.py`, `style-gate.py`, `review-manifest.py`, `context-pack.py`, and `role-profile.py`:

1. `init --repo <repo> --harness <id> [--prior-verdicts <json>] [--no-reuse-prior-verdicts] [--isolated-worktree]` discovers scope, classifies exclusions and lockfile checks, skips sha256-matched prior-verified files by default (`--no-reuse-prior-verdicts` disables cache reuse), resolves `profiles`, and creates `flow-state.json` and `dispositions.json`. With `--isolated-worktree`, `flow.py` snapshots and reviews scoped files in a detached temporary Git worktree so concurrent edits in the main checkout do not cause `mutation_detected`, while keeping `prior_verdicts` keyed by repository-relative paths and content hashes. A `--cached` baseline or a baseline without a commit cannot use a detached worktree. Then `init` reviews in the main checkout and reports `isolated_worktree_fallback` (`cached_baseline` or `no_baseline_commit`). `--supported-efforts <levels>` (a comma-separated list) names the effort levels that every routed model supports; `prepare-round` gives it to `role-profile.py`, which changes a routed effort that is not in the list and adds `routed_effort` to the dispatch. (`start` combines `init` and `prepare-round`, and also accepts `--verify-regression`.)
2. `prepare-round --run-dir <dir> [--lenses] [--auto-lenses] [--check <cmd>] [--auto-checks] [--async-checks] [--verify-regression]` runs or reuses `style-gate.py`, runs `<package>/scripts/verify-regression.py` under `--verify-regression` (`Regression verification` in `<package>/references/checks.md`, blocking readiness on `decorative_tests`), selects narrow checks with `test-selector.py` under `--auto-checks`, launches `--check` commands synchronously or in detached background processes under `--async-checks`, picks fast-path or balanced manifest groups, builds context packs, diff artifacts, and diff facts, and emits `dispatches[]` (`prompt_path`, `prompt_sha256`, `pre_verified_by_engine: true`, `dispatch_mode`, optional `resume_agent_id`).
3. Dispatch rendered prompts unchanged. Pass returned group JSON results through `flow.py result --run-dir <dir> (--result <json> | --results <json-list>) [--merge] [--auto-ingest]`.
4. `ingest-round --run-dir <dir>` collects any pending `--async-checks` results, captures the closing snapshot, checks mutation, `read:` coverage, and acceptance gates, verifies finding bounds, deduplicates `--lenses` siblings, updates `dispositions.json`, and returns `next`, `worker_batches`, `verified_worker_batches` (with inline code snippets), `worker_prompts[]` (compiled self-contained fix prompts), `verification_retry_dispatches`, or stop actions. `--check-wait <sec>` (default 10) sets how long it waits for async checks. For a `post-exit-correctness` or `final-style` round, it ignores `--check-wait` and waits until each async check stops. It checks for pending group results before that wait. Set the command timeout of that `ingest-round` call to more than `ASYNC_CHECK_STALE_SECONDS` (360 s in `<package>/scripts/_flow/state.py`). It returns `failed_checks` for collected checks that exited non-zero and `pending_checks` for checks still running. While checks are pending, `next` points at `collect-checks`. On clean `checks_and_ready`, it writes `verified-verdicts.json` as `{baseline_commit, verdicts}`. `init` discards cached entries whose `baseline_commit` differs from the current baseline.
5. `approve-gate` unlocks `--gate` edits. When the round held at the gate has findings or `unmet` items, `approve-gate` returns the same fix payload as an `ingest-round` `fix` or `fix_terminal` action: `action`, `worker_batches`, `verified_worker_batches`, `worker_prompts[]`, `verification_retry_dispatches`, `unmet`, and `next` for `record-fixes`. Dispatch the fixes and verification retries from that payload. When no held findings or `unmet` items exist, `approve-gate` returns `next_action: prepare_round`. `record-fixes` records dispositions, fix classifications, changed and added files (`--changed-files`; `--added` brings in a new file, or a tracked path outside the captured scope that the fix changed), and optional `--worker-seconds`, `--worker-tool-calls`, `--check-results`, `--check <cmd>`, `--auto-checks`, `--async-checks`, and `--prepare-next`. Under `--auto-checks`, `prepare-round` and `record-fixes` return `auto_checks` (`checks`, `sync_required`, `sync_argv`, `uncovered_paths`).
6. `status --run-dir <dir>` reports open-round state, retry counts, `passes_left`, `findings_open`, and `next`. `collect-checks --run-dir <dir> [--timeout <sec>]` waits for and merges pending `--async-checks`. Terminal `ingest-round` removes any active `review_worktree`; `cleanup --run-dir <dir>` removes one left behind by an abandoned `--isolated-worktree` run.

Run `flow.py` and `run-check` `next.argv` unchanged (substituting `<check argv>`). Stop actions, invalidations, `init`, and an `approve-gate` with no held findings or `unmet` items omit `next`. After `fix_terminal`, `record-fixes` returns `checks_and_ready` so affected checks close the run without another `prepare-round`. On Antigravity with `run_workflow`, `<package>/workflows/wrapup_workflow.py` and `<package>/workflows/plan_do_workflow.py` execute this loop in code (`Code-driven workflow fast-path` in `<package>/references/harnesses/antigravity.md`); other harnesses run these CLI steps directly.

## Inspection groups and gates

Before each round, `flow.py` partitions reviewable paths into groups up to 24 files and 3,000 added and deleted lines (or 60 files when changed lines stay at or below 500; isolated single files over 3,000 lines get one group), pairing tests with implementations and balancing line weights across groups. Scopes within those caps use the single-group fast path.

Excluded path sets never enter review scope or counts:

- **Terminal-evidence paths**: `plans/archive/`, ticket archive subdirectories under `plans/`, and `openspec/changes/archive/`. Verify byte-identity against pre-archive sources or archive receipts; an unverifiable archive move is a blocker.
- **Generated paths**: built-in lockfiles in `<package>/references/checks.md`, `flake.lock`, and `## Generated paths` patterns. Run matching lockfile checks or record missing checks as a limitation.
- If exclusions empty `round_scope`, complete mechanical checks and skip review dispatch.

`flow.py` enforces snapshot integrity (`review-snapshot.py`): any in-scope mutation, HEAD change, or capture error during an active round invalidates that round without increasing pass limits. Stop if two consecutive captures fail or limits run out.

`ingest-round` enforces exact `read:` coverage and acceptance status gates (one replacement retry for each group through warm `resume` when `agent_id` exists, else `fresh`). An unresolved coverage or acceptance gap stops the run, except the final-style limitation in Run step 4.

Reviewers return one status from the table below for each criterion in scope (`flow.py` embeds this table verbatim in dispatch prompts):

| status | method | owner | source |
| --- | --- | --- | --- |
| `proven by test` | `test-inspection` | reviewer | Test file, case and relevant assertion covering the criterion; no execution claimed. |
| `met, untested` | `mechanical`, `manual` | reviewer or coordinator | Implementation file:line plus a named validation, its result, and the documentation or metadata it establishes. |
| `unmet` | `test-inspection`, `mechanical`, `manual` | reviewer or coordinator | Contradicting implementation, or a missing behavioral regression case and the assertion needed. |
| `not reached` | `manual` | reviewer | Assigned scope and the criterion portion implemented elsewhere. |
| `blocked` | `unavailable` | reviewer or coordinator | Necessary evidence or decision that is missing or unreadable. |
| `proven by test` | `executed-test` | coordinator | Inspected case plus matching command, scope and revision, exit status and saved log. Added by the coordinator; never returned by a reviewer. |

Rules for criteria:
- Do not invent tests for documentation-only, metadata, or behavior-removal criteria (`met, untested` or mechanical deletion + passing suite suffices). Executable behavior changes still need regression tests.
- Reviewers are read-only; only the coordinator records `executed-test` by joining inspected tests with fresh passing `run-check` logs.
- An unmet criterion counts as a Major finding. Missing evidence gets one targeted retry; needed user decisions stop the run.
- When callers pass an acceptance baseline, initial rounds carry caller verification duty (`post-exit-correctness` re-verifies only if wrap-up edits code or OpenSpec artifacts after Round 1).

## Round evidence

Apply evidence-by-reference in `<package>/references/dispatch.md` (`path`, `sha256`, `lines`), keeping inline text concise and referencing `dispositions.json` and compiled prompt packets. Gates inspect referenced files, never prose summaries.

## Shared run artifacts

Use one repository-external run directory across the close-out (`mktemp -d`), export `AGENTS_RUN_ID`, and store manifests, snapshots, gate reports, check results, and `TMPDIR` logs there until final reporting finishes.

## Streaming review

`plan-step.py finish` and `spec-step.py finish` return `streaming_review_ready` and `streaming_review_argv`. `streaming_review_ready` lists the changed files that no step left to run or task owns. A streaming review is optional. It starts the review of stable files early. It does not replace the wrap-up review.

1. When `streaming_review_ready` is not empty, run `streaming_review_argv` unchanged. It runs `flow.py start --no-commit` on a separate run directory and returns `dispatches[]`. When `HEAD` resolves to a baseline commit, the argv adds `--isolated-worktree`, which copies scoped files into a detached temporary Git worktree so concurrent edits in the main checkout do not trigger `mutation_detected`.
2. Dispatch each prompt in `dispatches[]` unchanged in the background. Pass the results through `flow.py result` and run `flow.py ingest-round` on that run directory, as `Engine CLI` specifies. Terminal `ingest-round` deletes the temporary worktree and writes `verified-verdicts.json` keyed by repository-relative paths and content SHA-256 hashes so wrap-up reuses clean cached verdicts for unchanged files.
3. Before you run `wrapup-prep`, fix each verified finding through `worker` and record it with `flow.py record-fixes` on that run directory. Never commit from a streaming run.
4. Wrap-up still reviews its full scope again from the start (reusing valid `verified-verdicts.json` entries by default). Put each declined or open streaming finding in the final report with its rationale. If a streaming review is not complete when `wrapup-prep` starts, abandon it and run `flow.py cleanup --run-dir <dir>` to delete its temporary worktree. Wrap-up covers its files.

## Gate

Under `--gate`, inspect first with no gate report, no formatters or linters, and no project checks. Verify findings against code, present them to the user, and wait for fix approval. If declined, stop unedited. On approval, run the mutating style gate and fix loop, then proceed from Run step 2.

## Pre-round style gate

`prepare-round` runs or reuses `style-gate.py` over non-excluded paths on disk (deferring under `--gate` until approval; skipping when zero paths exist). Exit 2, invalid `.style-gate.json`, timeouts, or `--check-only` mutations block the run. Report every `uncovered` entry as a limitation. Record exit-0 formatter mutations as mechanical edits rather than review findings; they stay valid without rerunning. Fix lint diagnostics through `worker` and rerun the gate before inspection; stop with evidence if no in-scope edit can fix a diagnostic.

After a clean style gate, `prepare-round` runs `make sync-check` through `run-check.py` when the repository `Makefile` declares a `sync-check` target. The result goes into `check_results`. A non-zero exit or a timeout returns `fix_style_gate` with a `sync-check` diagnostic and dispatches no reviewer. Fix it through `worker` (for example `make sync`), then run `prepare-round` again. Under `--gate`, the sync check waits for approval with the style gate.

A gate report is clean and reusable when `deadline_exceeded` is `false`, `gate_fingerprint` matches, current disk hashes match `sha256`, `uncovered` is empty, and all tools exited `0` cleanly. When at least one file has non-empty `tools`, the report is verified (`--gate-report`) and waives `RULE_FAMILY_COVERAGE` families covered cleanly. A clean all-`tools: []` report classifies the round as documentation-only and sets `include_style_section: false`.

## Pre-round checks

Run scoped write checks and their `worker` fixes before `prepare-round`. Start read-only narrow checks concurrently with Round 1 (`--check-results` or collected before Run step 3). Under `--gate`, defer narrow checks until approval.

## Run

1. **Initial round (`initial-correctness`)**:
   - Dispatch fused inspectors using rendered `prepare-round` prompts unchanged (after verifying `prompt_sha256`), active `include_style_section` unless documentation-only, and routing rules in `<package>/references/dispatch.md`.
   - Cap concurrency at `wave_size` (4) inspectors and at most 5 subthreads (6 total agents). On rate limits, retain completed results, reduce `wave_size` by 1 (never increase again), and retry incomplete calls within the 1-retry limit; stop if `wave_size` reaches 1 and still fails.
   - Return results through `flow.py result` and wait for coverage and acceptance gates before editing. Initial round consumes 1 of 3 correctness passes and seeds final-style scope.

2. **Verify findings and delegate fixes**:
   - Verify each finding and stated root cause against code and constraints (`verification_retry_dispatches` challenges `unverified_findings` first); decline unsupported findings with reasons.
   - Delegate surviving Critical, Major, and Minor fixes using `worker_prompts[]` (or `verified_worker_batches`, merging batches sharing a root cause and running disjoint batches concurrently up to the subthread cap) with exact check argvs and uncovered gate tools. Record dispositions, `mechanical` or `semantic` classifications, and added paths in `record-fixes`.
   - Follow **`disable-fail-restore`** for every added or reworked behavioral regression test: disable the fix, observe expected failure, restore and verify pass (or note cleanly if undemonstrable). Update prose pins (`"pin updated"`) or delete obsolete pinned tests (`test deleted`) in the same batch.

3. **Checks**:
   - Run selected checks in `<package>/references/checks.md` from repository root, reusing cached passing results on unchanged inputs and keeping full suites once at the last readiness gate.

4. **Verification and final round**:
   - Skip if Round 1 had zero findings or if mechanical hash-verified narrowing empties scope.
   - Unchanged-file skip: a `fix-changed` round removes each file that the last closed round reviewed (or skipped by this rule) when all of these are true. The file content hash equals its hash in the fix base of that round. No finding on the file is open (`fixed` and `declined` are closed). No finding of that round names the file. No `--added` path of this call and no unevaluated acceptance criterion pins the file. `prepare-round` reports the removed files in `unchanged_skipped`. A finding whose `file` is not a scoped path cancels the skip. If the skip would empty the scope, the round keeps every file.
   - `fast`: skip verification unless a Critical finding or unmet criterion occurred (then run one `standard` pass).
   - `standard`: dispatch one `post-exit-correctness` delta pass (`include_style_section: false`). When the prior round had zero Critical and zero `code-design` findings, every prior Major finding names `standard`, at most 2 files changed in the fix delta, and one prior group holds a recorded `agent_id` (without `--lenses`), `flow.py` emits `dispatch_mode: "resume"` with a compact delta prompt (`resume_agent_id`). In any other case, it starts a fresh reviewer (`dispatch_mode: "fresh"`). Clean or minor-only outcomes return `fix_terminal` or `checks_and_ready` to step 5; new Critical or Major findings return to step 2 while correctness passes remain (3-pass max).
   - `standard` skip: `prepare-round` returns `checks_and_ready` with `verification_skipped` (`reason: "mechanical-only, AST-equal"`, `round`, `files`, `changed_lines`) and dispatches no reviewer when all of these are true. The prior round had no Critical or Major finding and no unmet or unevaluated criterion. Every finding of the round is `fixed` and `mechanical`. `record-fixes` recorded no `--added` path. Each fix-delta file is a Python file that exists in the fix base and parses to an equal AST. The delta has at most 40 added and deleted lines and did not change after `record-fixes`. At least one fresh post-fix check result exists, and all fresh results have exit status 0. Post-fix check results must reach the engine through `prepare-round --check` or `--check-results`, or `record-fixes --check`. Results given to `record-fixes --check-results` do not count. A caller-supplied result is fresh only when its `started_ns` from `run-check.py` is later than the `record-fixes` call and the last fix edit. `--async-checks`, a pending gate, or a new `--added` path keeps the round. Report the skip as a limitation.
   - Delta-only review: each `fast` or `standard` fix-delta dispatch has `review_scope`. With `delta`, the prompt gives the fix diff, the touched symbols, and their bounded callers, and the reviewer does not read the assigned files whole. The engine sets `whole-file` with a `reason` when the delta is larger than the inline diff limit, is not text, adds, deletes, or renames a path, changes a symlink, or is empty.
   - Failed delta checks: when a synchronous `--check` of a `post-exit-correctness` or `final-style` round fails or times out, `prepare-round` dispatches no reviewer. When an `--async-checks` result of that round fails, `ingest-round` discards the review result of that round, records no finding, and marks the round invalidated. Both return `fix_failed_checks` with `failed_checks` and a `next` that runs `prepare-round`. Fix the failure through `worker`, then run that `next`. The next round reviews the check fix together with the earlier fix delta.
   - `thorough`: dispatch one fresh fused `post-exit-correctness` pass (`dispatch_mode: "fresh"`, `include_style_section: true` unless reused or documentation-only), reusing unaffected style evidence where unchanged.
   - A coverage or acceptance gap surviving the replacement retry stops the run; if confined to the style section of a returned `thorough` result, record it as a limitation naming the unread files or failed operation. A dispatch that cannot start or returns no result stops the run.

5. **Combined exit fixes**:
   - Unresolved Critical or Major findings stop the run and block commit.
   - If `code-design.md`, `code-style.md`, or Minor findings stay open, fix them in one `worker` pass, record `dispositions.json`, and rerun affected checks. Any unresolved `code-design.md` breach blocks commit. In `standard` and `fast` modes, step 5 closes the run.

6. **Post-exit verification (`thorough` only)**:
   - Skip if step 5 changed no files or changed only hash-verified `mechanical` files with passing checks.
   - If semantic changes remain, run one `post-exit-correctness` round over changed files and dependencies. Unresolved Critical, Major, or `code-design.md` findings block commit; delegate surviving Minor fixes and checks as terminal.

Print one concise summary after every inspection round (round number and kind, scope and groups, verdict counts, findings fixed and declined with root causes, acceptance movement, checks, and next step). Keep HEAD, index, and scoped paths unchanged during active inspections.
