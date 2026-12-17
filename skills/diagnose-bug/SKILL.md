---
name: diagnose-bug
description: Find the cause of a bug from a failing feedback loop, fix it, and lock it with a regression test. Use when the user reports a failing test, an exception or stack trace, a wrong output, a crash, or a measured slowdown, or invokes `diagnose-bug` directly. Not for new features, refactors without a defect, or review-only requests.
argument-hint: "[<symptom-or-report>]"
---

# Diagnose-bug

Find the cause of one bug, fix it, and prove the fix. Do the phases in order. Do not start a phase until the previous phase meets its completion criterion. In every phase, redact each secret before you show output, preserve unrelated uncommitted edits, and commit only when explicitly asked.

## 1. Feedback loop

1. Build one command that drives the bug path and asserts the exact symptom that the user reports. If the request names no symptom, ask for it and stop. Finish with `blocked: <reason>` and the question.
2. Make the command deterministic, non-interactive, bounded by a timeout, and runnable by an agent without a person. It must fail on the bug and be able to pass after the fix.
3. Read entrypoints, build files, test configs, or stack-trace paths only to assemble the command. Wait until the failing command exists before reading implementation internals to guess the cause.
4. Use the first loop type that works. Try them in this order: failing test, HTTP script, CLI invocation with a fixture, headless browser script, trace replay. Then: throwaway harness, property or fuzz loop, bisection harness, differential loop.
5. If you cannot build a loop, stop. Ask the user for a reproducing environment, a redacted artifact, or permission for temporary instrumentation. Finish with `blocked: <reason>` and the question.

Complete when: the command exists and you have shown its first failing run.

## 2. Reproduce and minimize

1. Confirm that the failure matches the reported symptom, not an unrelated error such as missing setup or a bad fixture. If it fails for another reason, fix the harness or stop and finish with `blocked: <reason>`.
2. If the failing input is already minimal, skip reduction. Else remove inputs one at a time, running the command after each cut, and keep a cut only if the same symptom still fails. Stop after at most 5 cuts.

Complete when: the command shows the reported symptom, and the input is minimal or reached the cut limit.

## 3. Hypothesize

1. Write one to five falsifiable hypotheses ranked by likelihood. Write at least two when the failure output does not directly name the cause. For each hypothesis, state the observation that refutes it.
2. Show the list to the user. Do not wait for a reply.

Complete when: the ranked list is shown.

## 4. Instrument

1. Change one variable for each probe, keeping each probe non-interactive and bounded by a timeout.
2. Use a debugger only in a non-interactive batch or scripted mode. If none is available, add targeted logs tagged `[DEBUG-<id>]`.
3. For a performance regression, measure first. Fix only after a measurement shows the cause.
4. Stop probing as soon as one hypothesis is unambiguously confirmed.
5. If probes refute all hypotheses, return to Phase 3 with the new observations. Allow at most 2 extra hypothesis rounds (3 rounds total). If the third round refutes all hypotheses, finish with `blocked: <reason>`.

Complete when: one hypothesis is confirmed. If all allowed rounds are exhausted, step 5 applies.

## 5. Fix

1. Write the regression test before the fix, at a seam that reproduces the real call pattern. Use the test standards of the repository for the test substance.
2. If no correct seam exists, record that as a finding and name it in the outcome.
3. Apply the fix.
4. Run the command from Phase 1, the regression test, and the narrow test suite covering the modified files.
5. If any of them fails, revert only your own fix edits (preserving the regression test if valid and unrelated worktree edits) and return to Phase 3 with the failure output. That counts as one extra hypothesis round under Phase 4's limit. If no extra round is left, finish with `blocked: <reason>`.

Complete when: the regression test fails without the fix and passes with it (or the missing seam is recorded), and the Phase 1 command and affected tests pass.

## 6. Cleanup

Do each item on this checklist in order. If the Phase 1 command, regression test, or affected suite fails after cleanup, apply step 5 of Phase 5.

- [ ] Remove all instrumentation and verify mechanically with `git grep -n --untracked '\[DEBUG-'` that zero `[DEBUG-<id>]` markers remain.
- [ ] Delete all prototypes and throwaway harnesses.
- [ ] Re-run and pass the command from Phase 1 after cleanup.
- [ ] Re-run and pass the regression test (or confirm Phase 5 recorded the missing seam) and affected tests after cleanup.

Complete when: you ticked all items.

## Report

Name the confirmed hypothesis in the handback. Name it in a commit message only if the caller authorizes a commit. Finish with one of these lines:

- `diagnosed: <cause> — fixed <test>`
- `diagnosed: <cause> — no seam for a regression test`
- `blocked: <reason>`
