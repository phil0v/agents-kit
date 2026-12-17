# Plan execution pause and HEAD recovery

Load this reference from `plan-do` only when the user requests a pause or `run_state.py show` reports `head_changed`.

## User pause

If the user explicitly asks to pause, stop without concluding the run:

1. Use `release` with a resume reason. Omit `watched_files` before an imminent stash or reset to prevent false drift. Include any stash commit SHA in the reason so a later pop is traceable in durable state.
2. Keep the interrupted step's status and leave unmerged worker results unmerged.
3. On resume, `claim` ownership. If a step was interrupted, use `recover` before any `start`.

## HEAD changes

On `head_changed`, load `HEAD reconciliation` in `<package>/skills/plan-new/references/run-state.md` and inspect the stored HEAD and state before further dispatch or acceptance mutations.

Look for a reachable commit after the stored HEAD. Its parent must be that HEAD, and its paths must exactly match the recorded scope. Use the exact-set predicate in `Terminal archive recovery` in `<package>/skills/plan-new/references/plan-format.md`, not containment. On a match, take the terminal path below. If there is no match, follow the shared HEAD reconciliation procedure and `Checkpoints and drift` in `<package>/skills/plan-do/SKILL.md` before continuing.

### External completion

1. Verify the scoped blobs against the run's verified hashes. Re-run the affected checks at the new HEAD.
2. Follow the shared reconciliation procedure.
3. Discharge every `pending_revalidation` obligation according to the holding step's status:
   - For a recoverable step (`running`, `blocked`, `needs-manual-check`), record the re-run checks as verified `recover` evidence.
   - For a step reset to `pending`, use the reviewed `start`/`record` path. Use the external-commit verification as the handback.
4. Save close-out as `blocked` with a reason that names the external commit as `completed externally`. Run `release`. Report which blobs the run did not verify.
