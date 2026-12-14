# Dispatch bundled workflow roles

## Package resources

Resolve this package root from the absolute filesystem path used to load the workflow `SKILL.md`. The file is under `skills/<skill>/SKILL.md`, so the package root is two directories above its containing skill directory. Resolve symlinks first. Every skill with a `## Package resources` section restates this resolution rule. The skill uses it to locate this reference before first resolution. Change the wording in both places together. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this reference.

Read this reference using that root. It defines bundled roles, review references, and capability preflight. Resolve sibling workflow skills by their package-local paths and follow those files directly, carrying flags and authorization. An unqualified skill name can select another installed copy.

All paths in bundled role instructions and review references beginning `<package>/` resolve against this root. Supply it to every agent. These TOML files are resources. The portable plugin manifest does not register native agent roles. The forms of each harness are generated from the canonical roles and declare their own locations. Do not edit them. Each harness note under `<package>/references/harnesses/<id>.md` names the forms of its harness, or states that the harness loads none. An on-disk form establishes the expected contract. Native dispatch requires evidence of the actual loaded profile.

The interpreter rule in `<package>/references/checks.md` extends to every package-script invocation these references prescribe. This includes the `role-profile.py`, `review-manifest.py`, `review-snapshot.py`, `style-gate.py`, and `run-check.py` scripts. Resolve that interpreter once for the run; do not assume `python3` resolves to it. Name it in the dispatch prompt so no dispatched agent re-derives it.

Load each package resource only once in a conversation. If a reference is already loaded in this conversation, do not re-read it unless its file changed. A nested flow inherits the parent's loaded references. The parent's dispatch prompt of the nested close-out agent carries this note: `references already loaded in this conversation, unchanged since load: <paths>`. The nested flow's dispatch prose consumes that note. It does not re-list the reads. After a compaction resume, nothing counts as loaded. The flow reloads exactly the references it lists.

Each workflow sets one run id before its first package script call. It reuses `AGENTS_RUN_ID` if the variable is set. `wrap-up` uses the `run_id` that `flow.py init` returns. Each other workflow generates an id. The workflow passes that id in `AGENTS_RUN_ID` to each package script call of the run, because each terminal call is a new shell.

## Capability preflight

Before edits, identify the active harness and resolve the effective profile of each necessary role as described below. Read the target repository's instructions. Installation grants no permission to edit personal roles, configuration, or the target project's instructions.

The bundled harness ids are those `role-profile.py --list-harnesses` reports. `agentic` is the generic profile; the resolver always accepts it. For an unlisted harness, resolve `agentic`. For a listed harness, read `<package>/references/harnesses/<id>.md` when it exists. It carries the native dispatch API, the role-to-profile mapping, the form location when the harness has forms, and the verification evidence where one exists. A note without evidence leaves its effort mechanism unverified under Model and effort routing. Without that file, the generic adapter rule in Role resources applies. Use runtime defaults only for model or effort that the request did not specify. If a listed harness cannot match its necessary native role, use a generic agent adapter. Give it that harness's resolved concrete model and effort for values the user did not specify. Do not replace them with the `agentic` profile. In either branch, dispatch is eligible only if the environment exposes a verified agent-delegation API. That API must start a fresh agent and select the necessary profile. It must apply canonical instructions and role-appropriate tools and return the complete result. Apply an explicitly requested model or effort instead of the resolved value if the API supports it. If the API cannot apply a requested value, block dispatch. For the `agentic` profile, if no effort was requested, leave runtime effort unchanged. Verify that the effective profile is suitable for the role. Block dispatch if the API cannot select that profile or if any necessary capability is unavailable. Honor higher-priority dispatch constraints. If they prohibit this fallback, block dispatch. An unlisted generic Agent Skills reader must verify its actual API and profile before dispatch. Skill discovery and readable package resources alone do not establish execution support. A reader without an adapter must not assume the tool names of another harness.

## Effective profiles

Run the resolver as follows. The first command lists the accepted harness ids; the others resolve one role name or a comma-separated list of unique role names from the table:

```sh
python3 "<package>/scripts/role-profile.py" --list-harnesses
python3 "<package>/scripts/role-profile.py" --harness <harness> --role worker
python3 "<package>/scripts/role-profile.py" --harness <harness> --role worker,reviewer,style-reviewer
```

`--list-harnesses` takes no `--harness` or `--role`. It exits 0 and emits `{"harnesses": [<id>, ...]}` in lexical order. Replace `<harness>` with the active harness id. For an unlisted harness, resolve `agentic` to get the canonical instructions. For a single role, exit 0 emits a JSON object containing `name`, `description`, `model`, `effort`, `effort_policy`, canonical `instructions`, and native `tools` when declared. It also contains `role_source` with the absolute TOML `path` and `sha256` of the bytes parsed. For a comma-separated `--role` list, exit 0 resolves each role in one call in input order and emits `{"profiles": {<role>: <profile>, ...}}`. The resolver applies `--provider`, `--gate-report`, and `--round-kind` to each matching role in the batch. Empty or duplicate role names, unknown harnesses or roles, and malformed package mappings emit a JSON `error` and exit 2. Stop dispatch on failure.

An optional `--provider <id>` overrides the mapping's provider selection for that one resolution. It is never persisted into forms or state. The named provider table supplies the resolved model and, when an entry declares it, the effort. The `effort_policy`, tool lists, and instruction bodies stay role-owned. An unknown provider id or a mapping without `providers` fails with that same JSON `error` and exit 2. Provider selection never changes the routing rules. The `### Model and effort routing` conditionals still apply on top of the provider-resolved profile. The entry model and any entry effort come from the selected table. Native forms always render the mapping's own provider selection. So a dispatch resolved under a different provider cannot match native loaded-profile evidence. It follows the Capability preflight fallback: a generic agent adapter with the resolved concrete model and effort.

Every listed harness (including `codex`) has an entry in `<package>/harnesses/mapping.json` and takes its model and effort policy from that entry. Only `agentic` uses runtime-default markers directly without a mapping entry. Instruction bodies always come from `<package>/roles/*.toml`. In an `agentic` profile, `model: "runtime-default"` and `effort_policy: "unsupported"` mark runtime-resolved values. They do not claim a selected model or effort. These markers are resolver metadata, not API arguments. `effort_policy: explicit` requires the non-null `effort` value. `effort_policy: unsupported` requires `effort: null`. Generated native forms omit that effort. A mapping entry can mark its roles with the runtime-default markers. The dispatch then leaves model and effort to the profile's settings resolution unless the request pinned them. A provider table can also supply concrete models. At dispatch, an explicitly requested effort takes precedence. Pass it only if the API supports it; if not, block. When no effort was requested, omit the API effort argument for an unsupported profile and use the verified runtime default. Never pass a runtime marker as an API argument. Record the actual runtime profile in dispatch evidence. The generator consumes this same resolver.

### Model and effort routing

Role model and effort assignments route by the judgment content of the role's output:

- Where the harness pins a model and effort, `worker`, `reviewer`, `design-reviewer`, `plan-reviewer`, and `spec-reviewer` use the strong model that the mapping resolves. They run at the resolved effort. A mapping can pin a lower `worker` effort for scoped implementation. The reviewer post-exit rule below applies on top.
- Mechanical execution — `tool-runner` — stays on the cheap model at low effort in mapped harnesses (see `<package>/harnesses/mapping.json`). Its output is executed check evidence, not judgment.
- A native `reviewer` profile with `effort_policy: explicit` runs at `high` effort by default. If the user did not request an effort, a `reviewer` dispatch for a `post-exit-correctness` round resolves to `medium` effort on the same resolved model. `initial-correctness` keeps `high` effort, and a `targeted-correctness` retry dispatch keeps `high` effort with budget 20.
- A native `style-reviewer` profile with `effort_policy: explicit` runs at `medium` effort by default. It runs at `low` effort only on dispatches that carry a verified style-gate report (`--gate-report` with `--repo` in `<package>/scripts/role-profile.py`). A verified report, as `<package>/references/closeout.md` (`Pre-round style gate`) defines it, meets every condition in the sentences that follow. It has `deadline_exceeded: false`. At least one file has executed gate tools (`tools` non-empty). Every file has empty `uncovered`; tool-less files with `tools: []` and `uncovered: []` can appear alongside gated files. Every tool exits `0` with empty `diagnostics` and no `timed_out` or `skipped` outcome. Current disk bytes or symlink targets match each file's post-run `sha256`. So in-run exit-`0` formatter mutations with `mutated: true` stay verified without rerunning. Apply this gate preference only if the user did not request an effort. It never changes an agentic runtime default.

This section is the single authoritative source for native-profile routing values. This includes the conditionals' values: style-reviewer default `medium`, gated `low`; reviewer default `high`, post-exit `medium`. Each preference applies only to native profiles whose policy is `explicit`. It applies only if the user did not request an effort. Neither conditional changes an agentic runtime default or the resolved model. Role instructions and the resolver reference this rule rather than restating its rationale. Changing any role's model or effort requires an update to this rule in the same change. The routing rationale lives in exactly this one place.

Each harness note names where effort is carried — a form key, an API argument, or nothing. It also names the evidence that verified that mechanism, when evidence exists. The evidence verifies the schema and adapter mechanism, not a live run or provider support for each model. Check the installed extension and model capability before dispatch. An unavailable selected effort is a blocker. Treat another harness or extension version's effort mechanism as unverified until a check of its schema and launch path exists.

## Role resources

| Responsibility | Resource |
| --- | --- |
| Implementation and fixes | `<package>/roles/worker.toml` |
| Independent style and simplification review | `<package>/roles/style-reviewer.toml` |
| Independent correctness and acceptance review | `<package>/roles/reviewer.toml` |
| Check execution | `<package>/roles/tool-runner.toml` |
| Independent design review | `<package>/roles/design-reviewer.toml` |
| Plan inspection when needed | `<package>/roles/plan-reviewer.toml` |
| Independent OpenSpec change-artifact review | `<package>/roles/spec-reviewer.toml` |

For each dispatch, use the resolver's effective profile. The table indexes canonical instruction resources. It does not override harness model mappings. A configured native role is usable only under one condition. Its actual loaded-profile evidence must match the resolved model, supported effort, declared tools, and complete instruction body. Normalize only leading and trailing newlines of the body. Inspect runtime registry or launch metadata for overrides as well as the role definition. A shared name, generated file on disk, or installation path alone is insufficient. If native-role evidence is insufficient, follow Capability preflight for fallback eligibility.

When the selected profile requires a generic agent, create a fresh one. Use the profile that Capability preflight selected. For a listed harness fallback, use that harness's resolved concrete model and effort. For an unlisted harness, use the `agentic` profile and leave unrequested runtime defaults unchanged. Never pass `runtime-default` or a null marker as a model or effort API argument. Omit the corresponding argument and record the actual effective runtime profile. Launch through the API the harness note names. When no note exists, launch through the API verified under Capability preflight. Use a generic agent type, not an unverified personal role.

Delegated agents can receive a replica or copy of the target checkout. An isolated replica can lag the live worktree. So an inspector dispatched for a review or verification round must judge the repository of record. It reads its assigned files there directly. It consumes the round's pre-executed diff artifact as the diff source instead of re-deriving the diff from the replica. If the harness cannot share the live checkout, the dispatch states both requirements explicitly. An inspector that cannot read the repository of record returns that blocker instead of findings. A verdict reported from replica content is an incomplete return under the coverage gate. It is not a completed inspection, even when its artifact hash verifies.

The dispatch prompt names the repository of record (the path the coordinator reads). It requires the agent to confirm read-only, before reporting completion, that its assigned edits are visible there. For tracked files, staged and unstaged alike, it runs `git -C <repository-of-record> diff HEAD -- <assigned paths>`. It also runs `git -C <repository-of-record> status --porcelain -- <assigned paths>` with each untracked file's SHA-256. So a newly added path is never reported as invisible. An agent that shares the coordinator's checkout does this direct confirmation itself. An agent whose edits land in a replica or isolated copy cannot do it. That agent completes by reporting its edits as unmerged changes, with the post-edit SHA-256 of every changed file. The coordinator then merges and hash-verifies them.

Resolve the profile again immediately before dispatch. A batch resolution can cover agents that start together. Use its `role_source.path` and `role_source.sha256` unchanged as the reference to `instructions`. Do not reuse an earlier pin or calculate the hash separately from profile resolution. If the resolution changed, recheck the applicable capability and native-profile evidence before launch. This fresh resolution does not reload unchanged reference documents.

The agent hashes the role TOML and reads the `instructions` from those same bytes before starting. If the hash does not match or the file cannot be read, return blocked without using the file. The coordinator re-resolves the profile and checks it before starting a fresh agent. If the mismatch persists, report the blocker; do not substitute a different pin. The reference is followed by:

- the absolute package root and the rule resolving `<package>/` paths against it;
- the target repository root and explicit assigned file ownership;
- the repository of record path. The agent must confirm that its assigned edits, tracked and untracked alike, are visible there before reporting;
- the user's request, approved step, or finding as supplied, with its pointers, requirements, constraints, and acceptance baseline;
- that every task that names a check carries the exact check argv (the exact-check-argv rule), which the coordinator will verify. It is never a paraphrase that the dispatched agent must reconstruct into a runnable command. The argv is in its non-interactive form — stdin closed, no TTY prompt — so the dispatched agent never invents the transformation. The dispatched role can be unable to execute a check or gate that the coordinator will apply. Examples are an isolated checkout without Docker, or a missing linter or formatter binary. In that case, the dispatch constraints state its mechanical counting rules or an explicit margin. One margin is staying at least one below the configured limit. This replaces leaving the worker to estimate;
- the resolved harness value with the exact resolver argv. That argv carries the resolved interpreter, the `--harness` value for the active harness, and the role. It carries the applicable `--round-kind` or `--gate-report` and `--repo` flags. It carries the applicable `--provider` when the dispatch resolves a provider table. So a dispatched agent consumes the resolved routing from its prompt. It does not re-run the resolver with its own harness name;
- for inspectors, the validated review-round manifest path and the assigned group ID under Review-round manifests below. If the harness cannot share the file, carry the complete rendered group packet instead. On the single-group no-manifest fast path defined in `<package>/references/closeout.md` (`Inspection groups and gates` and `Engine CLI`), carry the inline inputs instead: assigned files, complete scoped file list, exact diff command, scoped untracked files, constraint paths, and acceptance checklist. For hand-built reviewer dispatches, include the chosen review reference;
- that the agent is not alone in the repository and must preserve other edits.

A context-pack path supplied with a dispatch or through a review manifest follows the context-pack rule under Inspector contract below.

## Inspector contract

The `reviewer` and `style-reviewer` profiles share the rules in this section. Their canonical instructions point here and keep only their own deltas. The `worker` profile follows the Context pack rule.

### Context pack

A supplied context-pack path, from the dispatch or the rendered group packet, is advisory orientation. Read the context-pack first, and still do every read the role owes. A context-pack accelerates discovery and never replaces such a read. Explore beyond the context-pack only for what the map lacks.

### Read coverage

- Inspect every assigned diff and read assigned untracked files whole.
- Open surrounding code, callers, and other groups only to verify a finding or to confirm a proposed improvement.
- Anchor findings in the assigned change.
- Include a file in `read:` only if the agent judged every assigned hunk or its whole untracked contents.
- Context-only reads stay out of that list.

### Incomplete coverage

If coverage is incomplete or a tool fails, mark the result incomplete and name the unread files or failed operation. A partial review is never a clean verdict.

## Non-interactive commands

Every command a dispatched role runs is non-interactive. This covers manifest `validate` and `render`, artifact reads, plan reads, anchor verification, and checks. For executed checks, `<package>/references/checks.md` (`## Execution`) owns the wrapper that enforces this rule.

- Redirect stdin from the null device.
- Set a non-interactive environment with `CI=1`, `GIT_EDITOR=true`, `EDITOR=true`, and the project's `--no-interaction` flags if applicable.
- Do not run watchers, attach modes, or foreground servers.
- Bound each command with a timeout.
- If a command still blocks awaiting input, report it blocked once with its command and log.
- A blocked command is never blindly retried.

The initial correctness round dispatches one fused inspector for each group under the round rule owned by `<package>/references/closeout.md` Run step 1. That dispatch uses the `reviewer` profile with `initial-correctness`. So the model and effort routing above applies unchanged. The final round dispatches its fused inspectors under the same profile and the round rule owned by `<package>/references/closeout.md` Run step 4. The `style-reviewer` profile remains the routing target for a style-only dispatch that a workflow explicitly orders.

The main agent owns routing, coverage and acceptance gates, checks, and commit authorization. A worker works within its scope directly and leaves recursive dispatch and close-out to the caller. Inspectors remain independent and read-only. Pass blockers to the caller. A missing tool or incomplete return is not success. A failed agent can still return mergeable-looking partial output. Partial changes from a failed agent are never merged. Discard follows the landing mode. Results reported as unmerged changes are dropped unapplied. Edits already applied in a shared checkout are reverted against the assigned paths' SHA-256, captured before the dispatch. The coordinator then redispatches the complete task fresh. Provider quota or rate-limit failures are reported as infrastructure blockers rather than task failures.

## Evidence by reference

An artifact exchanged with a dispatched agent — dispatch input or agent return — that exceeds the bound never travels inline. The bound is a short summary, on the order of a dozen lines. A larger artifact lives in a repository-external or temporary file. A reference to it names its path, the SHA-256 of its content, and a bounded summary. The summary states what the artifact establishes. The location must be durable. It outlives the producing turn or terminal invocation and stays readable by the receiving agent. Never use a thread-local scratch directory. Before relying on the artifact, the receiver recomputes the hash from the referenced file and compares it. A mismatch, a missing file, or an unreadable file is unavailable evidence. It blocks the use it was meant to support. This covers handbacks, check logs, diffs, manifests, coverage lists, and finding evidence excerpts.

Findings themselves stay inline. Identifier, file:line, severity and cost, and suggested replacement are the payload of a review result. They are not evidence bulk and are never moved into a referenced file.

## Review-round manifests

For close-out rounds, the engine-rendered prompt (`prompt_path` and `prompt_sha256` from `prepare-round` or `retry_dispatches`) is the dispatch text. The coordinator changes nothing in it; inspectors resolve the applicable review reference through `Review routing` below unless named in constraints or the packet.

When a workflow builds a review-round manifest by hand, it writes the manifest to a temporary file outside the repository worktree. It validates the manifest with `python3 "<package>/scripts/review-manifest.py" validate --repo "<repository>" --manifest <path>` before any inspector dispatch. Review-round dispatch concurrency follows the wave rule owned by `<package>/references/closeout.md` Run step 1. That step fixes the wave size and the retain-and-retry fallback. It also gates close at round level, not at wave level. This reference sets no separate review-round concurrency cap. Dispatching the round's inspectors means dispatching them under that rule.

For hand-built manifest dispatches, each inspector prompt still carries the user's request, approved step or finding, the chosen review reference, constraints, authorization, model, and effort, and the canonical developer instructions by reference under Role resources. The manifest supplies the complete original and current scope, group ownership, exact diff commands, scoped untracked files, and constraint paths. It also supplies the acceptance routing appropriate to the round kind. If a harness cannot share the temporary file, render the group packet with `render --manifest <path> --group <id>`. Include the complete packet inline. Validate the inline packet by re-running `render` and comparing byte-for-byte before dispatch. A missing, unreadable, invalid, or mismatched manifest or packet blocks the dispatch. No one guesses a scope. Only the coordinating workflow writes or rewrites a manifest. If a fix needs another path, the worker reports the path and its reason. The coordinator then regenerates and revalidates the manifest before the next dispatch. Remove the manifest after its round.

### Inspector manifest procedure

An inspector that receives a rendered group packet path verifies its SHA-256 against the dispatch prompt and reads the packet. It runs `python3 "<package>/scripts/review-manifest.py" validate --repo "<repository>" --manifest <path>` and `python3 "<package>/scripts/review-manifest.py" render --manifest <path> --group <id>` only when it receives a manifest path without a packet. A `flow.py` rendered packet carries `assigned_paths`, `diff_argv`, `diff_artifact`, and `acceptance` (or, for retries, references `packet_path`), while a `review-manifest.py render` packet carries `original_diff`, `current_diff`, `criteria`, scoped untracked files, and constraint paths. The manifest remains the source of the complete scope. If an inline `review-manifest.py` packet replaces the file, it must match the `render` output for the named group byte-for-byte. If a manifest or packet is missing, unreadable, invalid, or mismatched, the inspector returns blocked. It never guesses a scope. Manifest validation is inspection input, not a project check. The role's read-only rules still apply to the repository.

The scope invariants are owned by `review-manifest.py validate`, the only form inspectors run, as their single source. It enforces the `round_scope`, `added_paths`, and `scoped_untracked` containment rules. It also enforces the `excluded` invariants. An `excluded` path stays within `original_scope` and out of `round_scope` and `scoped_untracked`. No `added_paths` entry is also excluded. When a fix round leads to another, carry prior rounds' added paths into the next manifest's `original_scope`. Alternatively, keep them as `added_paths` again. Never silently drop them. The common failure mode is building `original_scope` as "previous original plus new files" while also listing the new files as `added_paths`. That double-counts them and fails validation.

## Artifact verifier contract

The `design-reviewer`, `plan-reviewer`, and `spec-reviewer` profiles verify planning artifacts. All three share the rules in this section. Their canonical instructions name the finding format and point here.

Verify the file anchors that support each finding against the source. Treat cited line numbers as hints that can have drifted. Judge if the referenced code supports the artifact's claims.

Return actionable findings, one on each line, in the finding format the role names.

Close with exactly one final verdict line. If you complete the requested review with no actionable findings, return `verdict: clean` with no finding line before it. Return `verdict: needs revision` if actionable findings remain. The skipped-source lines of `OpenSpec change review` can precede the verdict line; they are not findings. The receipt rules of the planning workflows consume that exact line.

### OpenSpec change review

In the first round, check the whole impact map, not only the files named in the tasks. Trace each changed requirement to its implementation and affected consumers, tests, and maintained documentation copies. Check that each proposed test can reach the intended red assertion. Check that the acceptance fixture distinguishes the new behavior from the baseline. For rollout or rollback, follow the real entry point through every operation it can run. This includes writes to tables not named in the task and automatic triggers. Check that planned preconditions, comparisons, and post-run checks cover those effects. Missing coverage is a finding, not permission to expand the implementation scope.

The first round also compares the change against the architecture of the repository. Read four sources before the comparison. First, read the code that the change touches and the repository instructions. Second, read the main specs of the touched capabilities. Third, read the architecture survey report `docs/architecture-survey.md`. Fourth, read the design of each other active change. An active change is a directory directly under the OpenSpec changes directory, outside the archive, that holds a tasks file and no x-draft metadata. This is the definition that `<package>/skills/spec-flow/scripts/spec-preflight.py` applies.

Build the comparison set from the design under review. The set has four items: new or moved components, dependency direction, owners of state and data, and published contracts. Compare each item against the four sources. Judge each item with the sections of `<package>/standards/code-design.md` that apply to the touched code.

Map each violation to Consistency. A violation is a reversal, an ownership move, a layer bypass, or a contract break with no stated rationale. A conflict with the design of another active change is a violation that names that change.

In a correction round, repeat the comparison for each decision that the corrections changed.

Before every spec-reviewer dispatch, the author runs the claim sweep after strict validation:

```bash
python3 <package>/skills/spec-new/scripts/claim-sweep.py --repo <repository> --change <change directory> --report <path>
```

Add `--check-fixtures` when the tasks create test files or fixtures. A nonzero exit blocks the dispatch. Record the report path and its SHA-256 with the validation evidence. The dispatch payload carries the report path and its SHA-256 for the current artifact revision. Rerun the sweep after every artifact correction.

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

A planning workflow that reviews an artifact corrects it and requests a follow-up review. Allow at most two correction rounds. When the limit is exhausted with converging findings, present the findings that remain and a proposed ruling for each to the user. Converging means the latest review round introduced no new finding category. The user's explicit approval authorizes one further correction round at a time. The workflow can repeat this for each approval while findings keep converging. If unresolved findings remain in the other case, leave the artifact as an explicitly unready draft with no clean review receipt. A workflow that extends this gate states only its delta in its `SKILL.md`.

## OpenSpec boundary

`<package>/skills/plan-new/scripts/plan.py` and `<package>/skills/plan-new/scripts/run_state.py` refuse OpenSpec projects — a repository whose root contains an `openspec/` directory — with the `openspec_project` diagnostic. Use the native OpenSpec workflow or `<package>/skills/spec-flow/SKILL.md` there. A plan skill does not start either.

## Review routing

Honor the available project review skill that the repository instructions explicitly name. If not, choose the first applicable bundled reference below. A necessary project-specific integration that is unavailable is a blocker. It is not permission to replace its rules silently.

| Project or change | Bundled reference |
|---|---|
| Confirmed Symfony and PHP | `<package>/standards/symfony.md` |
| React, Vue, Next.js, Nuxt, or frontend package configuration | `<package>/standards/frontend.md` |
| Agent configuration alone | `<package>/standards/agent-config.md` |
| Other application languages, infrastructure, or mixed stacks | `<package>/standards/code-reviewer.md` |

Mixed application and agent configuration changes use the application reference, with its configuration review rules. Read `<package>/standards/code-style.md` and `<package>/standards/code-design.md` as each role requires. Read `<package>/standards/golang.md` for Go and `<package>/standards/python.md` for Python. Review scope and workflow-specific overrides are in `<package>/standards/review-protocol.md`.
