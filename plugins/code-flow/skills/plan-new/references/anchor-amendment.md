# Automatic anchor re-pin contract

Load only for an automatic anchor re-pin inside an authorized plan-do run,
including resume. The run keeps its ordinary ownership, authorization,
revision, validation and current-verification gates. A re-pin edits only the
plan text. It never mutates durable state, never changes the accepted digest
or the review receipt, and never asks the user.

## Preconditions

The preconditions are three. No step is `running`. The accepted plan has a
review and matches the displayed digest. `pending_revalidation` is empty.
Resolve HEAD changes and current verification first.

## Provenance

Attribute every drifted anchor to this run's own verified completed steps by
inspecting all of:

- the completed-step contract and handback;
- its verified changed-file set and relevant scoped diff;
- recorded checkpoint hashes and current source;
- the exact original quotation at the verified source revision or an available
  recorded checkpoint.

A matching path or completion checkbox alone proves nothing. If you cannot
recover the original source from the verified revision or a checkpoint,
provenance is unavailable.

## Re-pin

Copy the replacement quotation verbatim from the current stripped source line
at the anchor's path. The line must be unique in that file. Update the line
number to that line. Edit only anchor spans; keep the claim text, criteria,
step contracts and structure unchanged. The digest ignores anchor spans, so
the accepted digest and the clean review receipt stay valid without an
amendment. Never rewrite a quotation by similarity, and never give an old
claim new semantics. A unique exact match that moved already passes anchor
checks and needs no re-pin.

## Blocked drift

Unexplained external edits even on the same path, an ambiguous current line,
and missing provenance never re-pin. A changed prerequisite, dependency,
expected behavior, or accepted criterion of a step not yet done never re-pins
either. Unexplained drift stops for inspection under the recovery rules that
apply. Changed requirements go through plan-revise and its user-authorization
gate.
Unresolved revalidation, ownership conflicts, stale revisions and failed
validation or review also block dispatch under those rules.

## Resumption

After a re-pin, rerun `plan.py preflight` over Context and the affected
steps. The anchor checks must be clean and the accepted digest must be
unchanged. Resume
the lowest-numbered eligible step under the original commit authorization. A
failed preflight leaves execution blocked under the recovery rules that apply.
