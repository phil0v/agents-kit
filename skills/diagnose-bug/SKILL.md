---
name: diagnose-bug
description: Find the cause of a bug from a failing feedback loop, fix it, and lock it with a regression test. Use when the user reports a failing test, an exception or stack trace, a wrong output, a crash, or a measured slowdown, or invokes `diagnose-bug` directly.
argument-hint: "[<symptom-or-report>]"
metadata:
  credits: mattpocock/skills (MIT)
---

# Diagnose-bug

Find the cause of one bug, fix it, and prove the fix. Do the phases in order. Do not start a phase until the previous phase meets its completion criterion. In every phase, redact each secret before you show output.

## 1. Feedback loop

1. Build one command that drives the bug path and asserts the exact symptom that the user reports. If the request names no symptom, ask for it and stop. Finish with `blocked: <reason>` and the question.
2. The command must be able to fail, and it must fail on the bug. Make it deterministic, fast, and runnable by an agent without a person.
3. Do not read code to find a theory before this command exists.
4. Use the first loop type that works, in this order: failing test, HTTP script, CLI invocation with a fixture, headless browser script, trace replay. Then: throwaway harness, property or fuzz loop, bisection harness, differential loop.
5. If you cannot build a loop, stop. Ask the user for a reproducing environment, a redacted artifact, or permission for temporary instrumentation. Finish with `blocked: <reason>` and the question.

Complete when: the command exists and you have shown its first failing run.

## 2. Reproduce and minimise

1. Confirm that the failure is the symptom of the user, not a different failure.
2. Remove inputs one at a time. Run the command after each cut. Keep a cut only if the command still fails with the same symptom.

Complete when: the command shows the symptom of the user, and each remaining input is necessary for the failure.

## 3. Hypothesise

1. Write three to five falsifiable hypotheses. Rank them by likelihood. For each, state the observation that refutes it.
2. Show the list to the user. Do not wait for a reply.

Complete when: the ranked list is shown.

## 4. Instrument

1. Change one variable per probe.
2. Use a debugger only in a non-interactive mode, batch or scripted. If no non-interactive mode is available, add targeted logs tagged `[DEBUG-<id>]`.
3. For a performance regression, measure first. Fix only after a measurement shows the cause.
4. If the probes refute all hypotheses, go back to Phase 3 and write new hypotheses. Do a maximum of two extra hypothesis rounds. If the last round refutes all hypotheses, finish with `blocked: <reason>`.

Complete when: each probe has confirmed or refuted one hypothesis, and one hypothesis is confirmed.

## 5. Fix

1. Write the regression test before the fix, at a seam that reproduces the real call pattern. Use the test standards of the repository for the test substance.
2. If no correct seam exists, record that as a finding and name it in the outcome.
3. Apply the fix.
4. If the regression test or the command from Phase 1 still fails with the fix, revert the fix and go back to Phase 3 with the new evidence. This counts as one extra hypothesis round under the limit of Phase 4. If no extra round is left, finish with `blocked: <reason>`.

Complete when: the regression test fails without the fix and passes with it, or the missing seam is recorded, or you went back to Phase 3.

## 6. Cleanup

Do each item on this checklist. If the command from Phase 1 fails, apply step 4 of Phase 5.

- [ ] The command from Phase 1 passes.
- [ ] The regression test passes, or Phase 5 recorded the missing seam.
- [ ] All instrumentation, including each `[DEBUG-<id>]` log, is removed.
- [ ] All prototypes and throwaway harnesses are deleted.

Complete when: all items are done.

## Report

Name the confirmed hypothesis in the handback. Name it in a commit message only if a commit is authorized. Finish with one of these lines:

- `diagnosed: <cause> — fixed <test>`
- `diagnosed: <cause> — no seam for a regression test`
- `blocked: <reason>`
