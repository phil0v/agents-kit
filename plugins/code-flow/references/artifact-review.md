# Artifact review and planning boundaries

Resolve `<package>` from the calling workflow's absolute package root. This reference defines the shared verifier contract, OpenSpec change review rules, correction-round gates, and the OpenSpec boundary for planning workflows.

## Artifact verifier contract

The `design-reviewer`, `plan-reviewer`, and `spec-reviewer` profiles verify planning artifacts. All three share the rules in this section. Their canonical instructions name the finding format and point here.

Verify the file anchors that support each finding against the source. Treat cited line numbers as hints that can have drifted. Judge if the referenced code supports the artifact's claims.

Return actionable findings, one on each line, in the finding format the role names.

Close with exactly one final verdict line. If you complete the requested review with no actionable findings, return `verdict: clean` with no finding line before it. Return `verdict: needs revision` if actionable findings remain. The skipped-source lines of `OpenSpec change review` can precede the verdict line; they are not findings. The receipt rules of the planning workflows consume that exact line.

### OpenSpec change review

In the first round, check the whole impact map, not only the files named in the tasks. Check that each test of removed behavior carries a delete mark, not an inversion into an absence test. Trace each changed requirement to its implementation and affected consumers, tests, and maintained documentation copies. Check that each proposed test can reach the intended red assertion. Check that the acceptance fixture distinguishes the new behavior from the baseline. For rollout or rollback, follow the real entry point through every operation it can run. This includes writes to tables not named in the task and automatic triggers. Check that planned preconditions, comparisons, and post-run checks cover those effects. Missing coverage is a finding, not permission to expand the implementation scope.

The first round also compares the change against the architecture of the repository. Read four sources before the comparison. First, read the code that the change touches and the repository instructions. Second, read the main specs of the touched capabilities. Third, read the architecture survey report `docs/architecture-survey.md`. Fourth, read the design of each other active change. An active change is a directory directly under the OpenSpec changes directory, outside the archive, that holds a tasks file and no x-draft metadata. This is the definition that `<package>/skills/spec-flow/scripts/spec-preflight.py` applies.

Build the comparison set from the design under review. The set has four items: new or moved components, dependency direction, owners of state and data, and published contracts. Compare each item against the four sources. Judge each item with the sections of `<package>/standards/code-design.md` that apply to the touched code.

Map each violation to Consistency. A violation is a reversal, an ownership move, a layer bypass, or a contract break with no stated rationale. A conflict with the design of another active change is a violation that names that change.

In a correction round, repeat the comparison for each decision that the corrections changed.

Before every spec-reviewer dispatch, the author runs the claim sweep after strict validation:

```bash
python3 <package>/skills/spec-new/scripts/claim-sweep.py --repo <repository> --change <change directory> --report "${TMPDIR:-/tmp}/claim-sweep-report.json"
```

Add `--check-fixtures` when the tasks create test files or fixtures. A nonzero exit blocks the dispatch. The report path must stay outside the repository of record, the change directory, and each root; `claim-sweep.py` rejects a report path inside them. Keep the report in a temporary directory. Delete the report after the review round closes. Record the report path and its SHA-256 with the validation evidence. The dispatch payload carries the report path and its SHA-256 for the current artifact revision. Rerun the sweep after every artifact correction.

The reviewer opens the report and computes its SHA-256. The reviewer also recomputes the SHA-256 of each artifact in the report's `artifact_sha256` map. Each key is a file path relative to the change directory. Return `blocked`, not a finding round, in each of these conditions:

- The report is missing.
- The report SHA-256 differs from the dispatch.
- An artifact hash differs from the current file.
- The report's `summary.unconfirmed` is not 0.
- The change directory holds a `proposal.md`, `design.md`, `tasks.md`, or `specs/**/*.md` file that is not a key in `artifact_sha256`.

Treat a source that is absent or empty as skipped. After the findings and before the verdict line, add one `- skipped source: <name>` line for each skipped source.

### Artifact standards

Judge each artifact of an OpenSpec change against the standard that governs its kind. The author applies the rule on the first write; the reviewer verifies it; a violation is a finding under the angle the rule names. The project's schema instructions keep ownership of artifact format; standards add quality rules only.

- Spec deltas — ISO/IEC/IEEE 29148 (requirements engineering): an obligatory requirement states `SHALL` or `MUST`; each requirement is one atomic, verifiable statement. A violation is a finding under Schema.
- Design — ISO/IEC/IEEE 42010 (architecture description): the design names the components and their interactions, and each decision carries its rationale. A violation is a finding under Consistency.
- Proposal and tasks — ISO/IEC/IEEE 12207 (lifecycle processes): the proposal carries the impact analysis of the change. Each task is one atomic unit. Both keep the change traceable. A violation is a finding under Tasks.
- Scenarios — ISO/IEC/IEEE 29119 (software testing): each `GIVEN/WHEN/THEN` scenario states acceptance criteria that verify its requirement. A violation is a finding under Coverage.

## Correction rounds

A planning workflow that reviews an artifact corrects it and requests a follow-up review. Rerun the workflow's consistency checks immediately after every correction edit, before the next edit or the follow-up dispatch. The consistency checks are the artifact validator and the cross-reference sweeps that the workflow names, such as strict validation with the claim sweep, `plan.py preflight`, or `design.py validate`. Repair every new diagnostic and every stale cross-reference before you continue. Allow at most two correction rounds. When the limit is exhausted with converging findings, present the findings that remain and a proposed ruling for each to the user. Converging means the latest review round introduced no new finding category. The user's explicit approval authorizes one further correction round at a time. The workflow can repeat this for each approval while findings keep converging. If unresolved findings remain in the other case, leave the artifact as an explicitly unready draft with no clean review receipt. A workflow that extends this gate states only its delta in its `SKILL.md`.

## OpenSpec boundary

`<package>/skills/plan-new/scripts/plan.py` and `<package>/skills/plan-new/scripts/run_state.py` refuse OpenSpec projects — a repository whose root contains an `openspec/` directory — with the `openspec_project` diagnostic. Use the native OpenSpec workflow or `<package>/skills/spec-flow/SKILL.md` there. A plan skill does not start either.
