# code-flow: maximum quality and speed (regression gate, AST audit, review benchmark, isolated streaming worktree, code orchestrator)
2026-12-15

## Context

- The `AGENTS.md` file at the repository root defines strict priority order: quality first, speed second, token efficiency third, with structural and architectural changes ahead of incremental tweaks.
- Runtime scripts under `plugins/code-flow/` must run on system Python 3.9+ using the Python standard library only.
- Test detection and narrow check selection already exist in `plugins/code-flow/scripts/repository.py:93` "def is_test_path(rel_path):" and `plugins/code-flow/scripts/test-selector.py:85` "def select_checks(repo, paths, use_cache=True):".
- Structural diff inspection feeds reviewer prompts through `plugins/code-flow/scripts/_flow/diff_facts.py:162` "def render_diff_facts_markdown(facts):" and `plugins/code-flow/scripts/_flow/prompts.py:113` "def render_dispatch_prompt(". Current diff extraction uses regex definitions and residual `git grep` checks, without Python AST call-site or resource checks.
- Close-out lifecycle orchestration lives across `plugins/code-flow/scripts/flow.py:36` "def _add_init_arguments(parser):", `plugins/code-flow/scripts/flow.py:187` "def cmd_start(args):", `plugins/code-flow/scripts/_flow/state.py:810` "def cmd_init(args):", `plugins/code-flow/scripts/_flow/rounds.py:838` "def cmd_prepare_round(args):", and `plugins/code-flow/scripts/_flow/rounds.py:1819` "def cmd_ingest_round(args):".
- Background streaming review arguments are emitted by `plugins/code-flow/skills/plan-new/scripts/plan-step.py:742` "def cmd_finish(args):" and `plugins/code-flow/skills/spec-flow/scripts/spec-step.py:437` "def cmd_finish(args):". Both point `flow.py start` at the main repository worktree, so concurrent worker edits can cause `mutation_detected` in snapshot checks.
- Offline deterministic evaluations run through `Makefile:72` "eval:" and `tools/eval-workflows.py:582` "SCENARIOS = (". No benchmark corpus measures defect recall or precision for review helpers and reviewers.
- `plugins/code-flow/references/closeout.md` stays under the word cap verified by `plugins/code-flow/tests/test_reference_budget.py:9` "CLOSEOUT_WORD_LIMIT = 5000".
- The working tree holds local uncommitted changes in repository files, so source anchors pin current working-tree bytes.

## Summary

| File | Change |
| --- | --- |
| `plugins/code-flow/scripts/verify-regression.py` | Mechanical disable-fail-restore verifier running narrow tests in a detached git worktree at baseline without production edits |
| `plugins/code-flow/tests/test_verify_regression.py` | Unit tests for `verify-regression.py` covering verified failure, decorative passing tests, skipped scopes, and worktree cleanup |
| `plugins/code-flow/scripts/flow.py` | `--verify-regression` on `start` and `prepare-round`; `--isolated-worktree` on `init` and `start`; `cleanup` subcommand |
| `plugins/code-flow/scripts/_flow/rounds.py` | Optional regression gate check execution, isolated worktree snapshot and diff targeting, and terminal worktree cleanup |
| `plugins/code-flow/scripts/_flow/state.py` | Persist and clean `review_worktree` state while keeping `prior_verdicts` keyed by repository-relative paths and content hashes |
| `plugins/code-flow/skills/plan-new/scripts/plan-step.py` | Optional `--verify-regression` gate in `finish` and `--isolated-worktree` in `streaming_review_argv` |
| `plugins/code-flow/skills/spec-flow/scripts/spec-step.py` | Optional `--verify-regression` gate in `finish` and `--isolated-worktree` in `streaming_review_argv` |
| `plugins/code-flow/references/checks.md` | Document optional `--verify-regression` gate behavior and exit contract |
| `plugins/code-flow/scripts/_flow/ast_audit.py` | Deterministic Python AST auditor for signature breaks, swallowed exceptions, unclosed `open()` calls, and untested public functions |
| `plugins/code-flow/scripts/_flow/diff_facts.py` | Integrate `ast_findings` into `extract_diff_facts` and bounded Markdown rendering while preserving current output keys |
| `plugins/code-flow/scripts/_flow/prompts.py` | Forward `diff_baseline` to `extract_diff_facts` when rendering reviewer dispatch prompts |
| `plugins/code-flow/tests/test_ast_audit.py` | Unit tests for AST signature mismatch, swallowed exception, resource leak, untested function detection, and clean diffs |
| `plugins/code-flow/scripts/_flow/worktree.py` | Manage detached temporary git worktrees populated with scoped working-tree files for conflict-free background review |
| `plugins/code-flow/tests/test_flow.py` | Extended tests for regression gate blocking, AST diff facts, isolated review worktree, snapshot isolation, and cache reuse |
| `plugins/code-flow/tests/test_plan_step.py` | Extended tests for `--verify-regression` and `--isolated-worktree` in `streaming_review_argv` |
| `plugins/code-flow/tests/test_spec_step.py` | Extended tests for `--verify-regression` and `--isolated-worktree` in `streaming_review_argv` |
| `tools/eval-review-quality.py` | Offline deterministic and LLM-scored benchmark runner computing defect recall, precision, and routing accuracy |
| `tools/eval_corpus/cases.json` | Sixteen-case evaluation corpus with twelve seeded defect diffs and four clean control diffs |
| `tests/test_eval_review_quality.py` | Root unit tests for corpus integrity, deterministic mode pass, and external reviewer score threshold assertions |
| `Makefile` | Add `eval-review` target and update `help` output |
| `plugins/code-flow/scripts/_flow/orchestrator.py` | Pure injectable orchestration state machines for `wrap-up` and `plan-do` execution loops |
| `plugins/code-flow/workflows/wrapup_workflow.py` | Dynamic `run_workflow` entrypoint binding Antigravity primitives to `run_wrapup_loop` |
| `plugins/code-flow/workflows/plan_do_workflow.py` | Dynamic `run_workflow` entrypoint binding Antigravity primitives to `run_plan_do_loop` |
| `plugins/code-flow/tests/test_orchestrator.py` | Mocked unit tests covering worker batches, warm session reuse, streaming review overlap, fix rounds, and blockers |
| `plugins/code-flow/references/harnesses/antigravity.md` | Document optional `run_workflow` orchestration fast-path and `--isolated-worktree` usage on Antigravity |
| `plugins/code-flow/references/closeout.md` | Document `--verify-regression` and `--isolated-worktree` without exceeding the 5,000-word budget |
| `plugins/code-flow/skills/plan-do/SKILL.md` | Document optional `--verify-regression` flag, isolated streaming review, and Antigravity code-orchestrator dispatch |
| `plugins/code-flow/skills/wrap-up/SKILL.md` | Document optional `--verify-regression`, `--isolated-worktree`, and Antigravity code-orchestrator dispatch |

## Steps

1. [x] Add mechanical disable-fail-restore regression verifier
   depends on: none
   acceptance: A1
   creates: plugins/code-flow/scripts/verify-regression.py, plugins/code-flow/tests/test_verify_regression.py
   - Implement `plugins/code-flow/scripts/verify-regression.py` as a Python 3.9+ standard-library CLI accepting `--repo`, `--baseline` (default `HEAD`), `--scope-from`, `--scope`, `--test-cmd`, and `--timeout`.
   - Partition scoped or changed files using `is_test_path` from `plugins/code-flow/scripts/repository.py`; if production changes or test changes are empty, emit JSON with `status` set to `"skipped"` and exit `0`.
   - Create a detached temporary `git worktree` at `--baseline`, materialize only the current working-tree test files (modified tracked test files and untracked test files, removing deleted test files) while leaving production files at `--baseline`, and always remove the temporary worktree and directory inside a `finally` block.
   - If `--test-cmd` is omitted, resolve narrow test commands through `select_checks` in `plugins/code-flow/scripts/test-selector.py`; execute each check inside the temporary worktree using `plugins/code-flow/scripts/run-check.py`.
   - Exit `0` with `status` equal to `"verified"` if at least one check fails without the production fix, or exit `1` with `status` equal to `"decorative_tests"` if every check passes without the production fix; record one event through `plugins/code-flow/scripts/_metrics.py`.
   - Write focused behavior tests in `plugins/code-flow/tests/test_verify_regression.py` covering real fix detection, decorative passing test rejection, missing production or test scope skip, and temporary worktree removal on failure.
   done when: `verify-regression.py` rejects decorative tests in an isolated baseline worktree and removes the worktree in every outcome.
   test: cd plugins/code-flow && python3 -m unittest tests.test_verify_regression -v

2. [x] Wire optional regression gate into flow and step drivers
   depends on: 1
   acceptance: A1
   - Add an opt-in `--verify-regression` boolean flag to `start` and `prepare-round` in `plugins/code-flow/scripts/flow.py`, and handle it inside `plugins/code-flow/scripts/_flow/rounds.py` so default behavior remains unchanged if omitted.
   - If `--verify-regression` is set, run `plugins/code-flow/scripts/verify-regression.py` on the active scope, store its verdict in the round check results, and block readiness if `status` equals `"decorative_tests"`.
   - Add `--verify-regression` to `finish` in `plugins/code-flow/skills/plan-new/scripts/plan-step.py` and `finish` in `plugins/code-flow/skills/spec-flow/scripts/spec-step.py`; if enabled and `verify-regression.py` returns `"decorative_tests"`, return exit code `1` with blocker diagnostics before recording completion or ticking `[x]`.
   - Document `--verify-regression` and its check semantics in `plugins/code-flow/references/checks.md`.
   - Extend `plugins/code-flow/tests/test_flow.py`, `plugins/code-flow/tests/test_plan_step.py`, and `plugins/code-flow/tests/test_spec_step.py` to test both pass and block paths when callers enable `--verify-regression` and verify default omission preserves prior behavior.
   done when: Enabling `--verify-regression` blocks decorative tests across `flow.py`, `plan-step.py`, and `spec-step.py` while default runs keep prior behavior.
   test: cd plugins/code-flow && python3 -m unittest tests.test_plan_step tests.test_spec_step tests.test_flow -v

3. [x] Add deterministic Python AST diff auditor to diff_facts
   depends on: none
   acceptance: A2
   creates: plugins/code-flow/scripts/_flow/ast_audit.py, plugins/code-flow/tests/test_ast_audit.py
   - Implement `plugins/code-flow/scripts/_flow/ast_audit.py` using Python 3.9+ standard-library `ast` to compare baseline source from `git show <baseline>:<path>` against current working-tree `.py` files across four deterministic checks.
   - Check 1 detects changed function or method signatures whose mandatory positional arity increased or whose positional or keyword parameter contract narrowed, locates Python call sites across the repository through `git grep` plus AST parsing, and flags incompatible calls.
   - Check 2 detects bare `except:` or `except Exception:` handlers whose body contains only `pass` or `...` on added or changed lines; Check 3 detects `open(...)` calls on added or changed lines that sit outside `with` or `async with` and are not returned directly.
   - Check 4 identifies added or modified public top-level functions (names not starting with `_`) that have zero references in repository test files identified through `is_test_path`.
   - Update `extract_diff_facts` in `plugins/code-flow/scripts/_flow/diff_facts.py` to accept optional `baseline='HEAD'`, add bounded `ast_findings` while keeping prior keys unchanged, format them in `render_diff_facts_markdown` (at most 15 items), and pass the active `diff_baseline` from `plugins/code-flow/scripts/_flow/prompts.py`.
   - Write unit tests in `plugins/code-flow/tests/test_ast_audit.py` and extend `plugins/code-flow/tests/test_flow.py` to verify all four AST finding categories and clean-diff absence of false positives.
   done when: `extract_diff_facts` and rendered reviewer prompts include deterministic AST findings for Python diffs without breaking prior fields.
   test: cd plugins/code-flow && python3 -m unittest tests.test_ast_audit tests.test_flow -v

4. [x] Add isolated read-only git worktree support for background streaming review
   depends on: 2
   acceptance: A3
   creates: plugins/code-flow/scripts/_flow/worktree.py
   - Implement `plugins/code-flow/scripts/_flow/worktree.py` to create a temporary detached `git worktree` at `baseline`, copy scoped working-tree files (tracked edits and untracked files) and remove scoped deletions in that temporary worktree, and remove both worktree registration and directory cleanly on cleanup.
   - Add `--isolated-worktree` to `init` and `start`, plus a `cleanup --run-dir <dir>` subcommand in `plugins/code-flow/scripts/flow.py`; persist `review_worktree` in `plugins/code-flow/scripts/_flow/state.py` while hashing `prior_verdicts` cache entries by canonical repository-relative paths and content SHA-256 hashes.
   - Update `plugins/code-flow/scripts/_flow/rounds.py` so that, if `review_worktree` is active, snapshot capture, diff generation, context-pack generation, and dispatched reviewer file targets use the isolated worktree, and clean up `review_worktree` on terminal `ingest-round` with no operator action.
   - Update `streaming_review_argv` emission in `plugins/code-flow/skills/plan-new/scripts/plan-step.py` and `plugins/code-flow/skills/spec-flow/scripts/spec-step.py` to pass `--isolated-worktree` so concurrent step edits in the main repository cannot trigger `mutation_detected` in background review runs and final `wrap-up` reuses clean cached verdicts.
   - Extend `plugins/code-flow/tests/test_flow.py`, `plugins/code-flow/tests/test_plan_step.py`, and `plugins/code-flow/tests/test_spec_step.py` to simulate main-tree file mutations during an active isolated review round and verify snapshot isolation, cache reuse, and automatic cleanup.
   done when: Parallel main-tree edits never fail an isolated streaming review with `mutation_detected` and terminal `ingest-round` removes the temporary worktree.
   test: cd plugins/code-flow && python3 -m unittest tests.test_flow tests.test_plan_step tests.test_spec_step -v

5. [x] Add review-quality benchmark corpus and eval-review target
   depends on: 1, 3
   acceptance: A4
   creates: tools/eval-review-quality.py, tools/eval_corpus/cases.json, tests/test_eval_review_quality.py
   - Author `tools/eval_corpus/cases.json` containing 16 self-contained evaluation cases: 12 seeded defect diffs (signature arity mismatch, swallowed exception, unclosed file handle, subprocess shell injection, SQL string interpolation, path traversal, TOCTOU race pattern, ignored return error, off-by-one boundary, missing authorization check, decorative passing test, stale removed symbol ref) and 4 clean control diffs.
   - Implement `tools/eval-review-quality.py` supporting `--mode deterministic` (runs `extract_diff_facts`, `ast_audit`, `context-pack.py` signal routing, and `verify-regression.py` in isolated temp git repos and measures recall, precision, and routing accuracy) and `--mode score-results --results <path> --min-recall <float> --min-precision <float>` for scoring external reviewer JSON output against expected findings.
   - Add an `eval-review` target in `Makefile` running `$(PYTHON) tools/eval-review-quality.py --mode deterministic` and document it in the `help` target output without altering `eval:`.
   - Add root tests in `tests/test_eval_review_quality.py` verifying corpus schema completeness, deterministic recall and precision thresholds, and `score-results` scoring behavior on synthetic passing and failing reviewer payloads.
   done when: `make eval-review` executes offline across all 16 corpus cases and exits `0` with measured precision, recall, and signal-routing metrics.
   test: python3 -m unittest tests.test_eval_review_quality -v && make eval-review

6. [x] Add code-driven workflow orchestrator for wrap-up and plan-do
   depends on: 4
   acceptance: A5
   creates: plugins/code-flow/scripts/_flow/orchestrator.py, plugins/code-flow/workflows/wrapup_workflow.py, plugins/code-flow/workflows/plan_do_workflow.py, plugins/code-flow/tests/test_orchestrator.py
   - Implement `plugins/code-flow/scripts/_flow/orchestrator.py` with pure, callback-driven functions `run_wrapup_loop` and `run_plan_do_loop` accepting injected `run_agent` and `run_parallel` async or sync adapters so all transitions run without LLM coordinator glue turns.
   - In `run_wrapup_loop`, invoke `flow.py start --auto-checks --async-checks` (forwarding optional `--verify-regression` and `--isolated-worktree`), fan out reviewer groups in parallel waves, ingest results through `flow.py result` and `ingest-round`, launch worker fix batches for `worker_prompts` using warm resume or fresh dispatch according to engine instructions, record fixes with `record-fixes --prepare-next`, and stop on readiness, blocker, or pass exhaustion.
   - In `run_plan_do_loop`, drive `plan-step.py next --batch-small`, dispatch ready steps in parallel waves while tracking active worker sessions, call `plan-step.py finish`, spawn background `streaming_review` through `streaming_review_argv` with `--isolated-worktree`, wait cleanly or surface findings, and finish through `plan-step.py wrapup-prep` plus `run_wrapup_loop`.
   - Implement thin `run_workflow` entrypoint scripts `plugins/code-flow/workflows/wrapup_workflow.py` and `plugins/code-flow/workflows/plan_do_workflow.py` binding Antigravity `agent`, `parallel`, `phase`, and `log` primitives to `orchestrator.py`.
   - Write `plugins/code-flow/tests/test_orchestrator.py` with mock agent adapters testing multi-wave plan steps, warm worker resume, background streaming review overlap, fix-and-verify round transitions, and blocker escalation.
   done when: Both `run_wrapup_loop` and `run_plan_do_loop` drive end-to-end mocked workflows cleanly with zero coordinator LLM loop logic inside the engine.
   test: cd plugins/code-flow && python3 -m unittest tests.test_orchestrator -v

7. [x] Document workflow fast-path and controls across skills and harness notes
   depends on: 5, 6
   acceptance: A5, A6
   - Update `plugins/code-flow/references/harnesses/antigravity.md` to explain when Antigravity dispatches `run_workflow` with `plugins/code-flow/workflows/wrapup_workflow.py` or `plugins/code-flow/workflows/plan_do_workflow.py` while keeping CLI steps unchanged on other harnesses.
   - Update `plugins/code-flow/skills/wrap-up/SKILL.md`, `plugins/code-flow/skills/plan-do/SKILL.md`, and `plugins/code-flow/references/closeout.md` to document `--verify-regression`, `--isolated-worktree` background streaming review, and the Antigravity code-orchestrator dispatch option.
   - Keep prose concise in ASD-STE100 and ensure `plugins/code-flow/references/closeout.md` remains at or below `5000` words according to `plugins/code-flow/tests/test_reference_budget.py`.
   - Verify all documentation links, STE100 compliance, and Python lint across the repository.
   done when: Skill docs, close-out reference, and Antigravity harness guide reflect the new controls and pass link, STE100, lint, and word-budget checks.
   test: make links && make ste100 && make lint && cd plugins/code-flow && python3 -m unittest tests.test_reference_budget -v

## Acceptance

- A1. `plugins/code-flow/scripts/verify-regression.py` detects passing tests whose bug fix is absent at `<baseline>` as `decorative_tests` (exit `1`), passes real regression fixes as `verified` (exit `0`), skips missing test or production scopes cleanly, always deletes its temporary worktree, and gates `flow.py`, `plan-step.py`, and `spec-step.py` when `--verify-regression` is enabled. Proved by `cd plugins/code-flow && python3 -m unittest tests.test_verify_regression tests.test_plan_step tests.test_spec_step tests.test_flow -v`.
- A2. `plugins/code-flow/scripts/_flow/ast_audit.py` and `plugins/code-flow/scripts/_flow/diff_facts.py` surface broken Python call-site arities, swallowed broad exceptions, unclosed `open()` handles, and untested added or modified public functions inside `extract_diff_facts` and rendered reviewer prompts. Proved by `cd plugins/code-flow && python3 -m unittest tests.test_ast_audit tests.test_flow -v`.
- A3. `flow.py` with `--isolated-worktree` isolates snapshot capture, diff generation, and reviewer reads from concurrent main-worktree edits, prevents false `mutation_detected` stops during background `streaming_review` runs, reuses clean cached verdicts in final `wrap-up`, and deletes its temporary worktree on terminal close-out or `flow.py cleanup`. Proved by `cd plugins/code-flow && python3 -m unittest tests.test_flow tests.test_plan_step tests.test_spec_step -v`.
- A4. `tools/eval-review-quality.py` runs deterministically offline across the 16-case corpus in `tools/eval_corpus/cases.json` through `make eval-review` and exposes `--mode score-results` for reviewer quality regression checks. Proved by `python3 -m unittest tests.test_eval_review_quality -v && make eval-review`.
- A5. `plugins/code-flow/scripts/_flow/orchestrator.py` and `plugins/code-flow/workflows/wrapup_workflow.py` / `plugins/code-flow/workflows/plan_do_workflow.py` drive multi-wave `plan-do` and `wrap-up` transitions in code without LLM coordinator hops, with Antigravity dispatch documented in harness and skill docs. Proved by `cd plugins/code-flow && python3 -m unittest tests.test_orchestrator -v`.
- A6. All modified Markdown files, Python files, and manifests pass `make links`, `make ste100`, `make lint`, `make sync-check`, and `tests.test_reference_budget`. Proved by `make links && make ste100 && make lint && make sync-check`.

## Decisions

- Make `--verify-regression` opt-in on `flow.py`, `plan-step.py`, and `spec-step.py` instead of mandatory on every run, because simple synthetic scopes without separate test files or multi-language projects can need custom test commands.
- Enable `--isolated-worktree` by default on `streaming_review_argv` in `plan-step.py` and `spec-step.py`, while keeping plain `wrap-up` runs in the main worktree unless callers pass `--isolated-worktree`, because streaming reviews always overlap ongoing edits.
- Limit deterministic AST auditing in `ast_audit.py` to Python standard-library `ast` in the first increment so runtime zero-dependency Python 3.9+ constraints stay preserved; multi-language AST support stays future work.
- Decouple `orchestrator.py` from `run_workflow` runtime globals using injected async or sync callbacks so unit tests exercise every loop transition deterministically without a live Antigravity runtime.
- Store the review-quality corpus as self-contained diffs and fixtures in `tools/eval_corpus/cases.json` rather than live API calls so `make eval-review` remains offline and deterministic.

## Out of scope

- Resolving or modifying prior unrelated working-tree changes in `plugins/code-flow/references/harnesses/gigacode.md`, `plugins/code-flow/references/harnesses/delta.md`, `plugins/code-flow/harnesses/mapping.json`, `plugins/code-flow/scripts/_role_profiles.py`, `docs/install.md`, or `docs/examples/`.
- Running live network LLM benchmarks inside `make check` or `make eval` with no explicit request.
- Writing language-specific AST parsers outside Python `ast` in this change.

## Verification

```sh
make test-root
make eval
make eval-review
make lint manifests links sync-check ste100
cd plugins/code-flow && python3 -m unittest tests.test_verify_regression tests.test_ast_audit tests.test_orchestrator tests.test_repo_facts_and_selector tests.test_spec_step tests.test_plan_step tests.test_style_gate tests.test_flow tests.test_reference_budget -v
```
