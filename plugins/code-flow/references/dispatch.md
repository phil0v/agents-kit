# Dispatch bundled workflow roles

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Every skill with a `## Package resources` section restates this resolution rule. The skill uses it to locate this reference before first resolution. Change the wording in both places together. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this reference.

Read this reference using that root. It defines bundled roles, review references, and capability preflight. Resolve sibling workflow skills by their package-local paths and follow those files directly, carrying flags and authorization. An unqualified skill name can select another installed copy.

All paths in bundled role instructions and review references beginning `<package>/` resolve against this root. Supply it to every agent. These TOML files are resources. The portable plugin manifest does not register native agent roles. The forms of each harness are generated from the canonical roles and declare their own locations. Do not edit them. Each harness note under `<package>/references/harnesses/<id>.md` names the forms of its harness, or states that the harness loads none. An on-disk form establishes the expected contract. Native dispatch requires evidence of the actual loaded profile.

The interpreter rule in `<package>/references/checks.md` extends to every package-script invocation these references prescribe. This includes `role-profile.py`, `review-manifest.py`, `review-snapshot.py`, `style-gate.py`, and `run-check.py`. Resolve that interpreter once for the run; do not assume `python3` resolves to it. Name it in the dispatch prompt so no dispatched agent re-derives it.

Load each package resource only once in a conversation. If a reference is already loaded in this conversation, do not re-read it unless its file changed. A nested flow inherits the parent's loaded references. The parent's dispatch prompt of the nested close-out agent carries this note: `references already loaded in this conversation, unchanged since load: <paths>`. The nested flow's dispatch prose consumes that note. It does not re-list the reads. After a compaction resume, nothing counts as loaded. The flow reloads exactly the references it lists.

Each workflow sets one run id before its first package script call. It reuses `AGENTS_RUN_ID` if the variable is set. `wrap-up` uses the `run_id` that `flow.py init` returns. Each other workflow generates an id. The workflow passes that id in `AGENTS_RUN_ID` to each package script call of the run, because each terminal call is a new shell.

## Capability preflight

Before edits, identify the active harness and resolve the effective profile of each necessary role as described below. Read the target repository's instructions. Installation grants no permission to edit personal roles, configuration, or the target project's instructions.

The bundled harness ids are those `role-profile.py --list-harnesses` reports. `agentic` is the generic profile; the resolver always accepts it. For an unlisted harness, resolve `agentic`. For a listed harness, read `<package>/references/harnesses/<id>.md` when it exists. It carries the native dispatch API, the role-to-profile mapping, the form location when the harness has forms, and the verification evidence where one exists. A note without evidence leaves its effort mechanism unverified under Model and effort routing. Without that file, the generic adapter rule in Role resources applies. Use runtime defaults only for model or effort that the request did not specify. If a listed harness cannot match its necessary native role, use a generic agent adapter. Give it that harness's resolved concrete model and effort for values the user did not specify; `Model and effort routing` states what to do when its launch schema cannot carry the effort. Do not replace them with the `agentic` profile.

In either branch, dispatch is eligible only if the environment exposes a verified agent-delegation API. That API must start a fresh agent, select the necessary profile, apply canonical instructions and role-appropriate tools, and return the complete result. Apply an explicitly requested model or effort instead of the resolved value if the API supports it; if not, block dispatch. For `agentic`, leave runtime effort unchanged when none was requested. Verify that the effective profile is suitable for the role. Block dispatch if the API cannot select that profile or if any necessary capability is unavailable. A cost-preference routing override that the API cannot carry is not a necessary capability; `Model and effort routing` states when dispatch continues at the static form effort. Honor higher-priority dispatch constraints; if they prohibit this fallback, block dispatch. An unlisted generic Agent Skills reader must verify its actual API and profile before dispatch, and must not assume the tool names of another harness.

## Effective profiles

Run the resolver as follows (`--list-harnesses` emits `{"harnesses": [<id>, ...]}`; `--role` resolves one role or a comma-separated list in one call):

```sh
python3 "<package>/scripts/role-profile.py" --list-harnesses
python3 "<package>/scripts/role-profile.py" --harness <harness> --role worker
python3 "<package>/scripts/role-profile.py" --harness <harness> --role worker,reviewer,style-reviewer
```

For a single role, exit 0 emits `name`, `description`, `model`, `effort`, `effort_policy`, canonical `instructions`, native `tools` (when declared), `profile` (when declared in `<package>/harnesses/mapping.json`), `role_source` (`path` and `sha256`), and `routed_effort` (only when `--supported-efforts` changed a routed effort). `--round-kind` is validated only and does not change any effort. For a comma-separated `--role` list, exit 0 emits `{"profiles": {<role>: <profile>, ...}}`, applying `--provider`, `--gate-report`, and `--supported-efforts` to each matching role. Empty or duplicate role names, unknown harnesses or roles, and malformed mappings emit a JSON `error` and exit 2; stop dispatch on failure.

An optional `--provider <id>` overrides the mapping's provider selection for that one resolution without changing routing rules or persisted forms. Because native forms always render the mapping's own provider selection, a `--provider` override falls back to a generic agent adapter with the resolved concrete model and effort. `Model and effort routing` states what to do when the launch schema of that adapter cannot carry the effort.

Every listed harness (including `codex`) has an entry in `<package>/harnesses/mapping.json`; only `agentic` uses runtime-default markers directly. `model: "runtime-default"` and `effort_policy: "unsupported"` (`effort: null`) are resolver metadata, never API arguments: omit the corresponding argument and record the actual runtime profile in dispatch evidence. `effort_policy: explicit` takes a non-null `effort`. An explicitly requested effort takes precedence if the API supports it (else block).

### Model and effort routing

Role model and effort assignments route by the judgment content of the role's output:

- Where the harness pins a model and effort, `worker`, `reviewer`, `design-reviewer`, `plan-reviewer`, and `spec-reviewer` use the strong model that the mapping resolves at the resolved effort (a mapping can pin a lower `worker` effort for scoped implementation).
- Mechanical execution — `tool-runner` — stays on the cheap model at low effort where the mapping pins a model (see `<package>/harnesses/mapping.json`).
- Where the mapping sets `model: "runtime-default"`, the harness settings select the tier (for Pi, see `<package>/references/harnesses/pi.md`), giving `tool-runner` and `style-reviewer` the cheap model there.
- A native `reviewer` profile with `effort_policy: explicit` runs at its default effort (`high`) in every round kind, `post-exit-correctness` included. No routing rule lowers the `reviewer` effort.
- A native `style-reviewer` profile with `effort_policy: explicit` runs at `medium` effort by default, and `low` only when carrying a verified style-gate report (`--gate-report` with `--repo` in `role-profile.py` where `deadline_exceeded` is false, at least one file has non-empty `tools`, `uncovered` is empty, all tools exited `0` with empty `diagnostics` and no timeouts or skips, and current hashes match post-run `sha256`). Apply this only if the user did not request an effort; it never changes an agentic runtime default.
- The verified-gate `low` value above is a cost preference. When the target model's listed effort levels are known, pass them as `--supported-efforts <level>,...` (for example `high,low,max`). If the routed effort is not in that list, the resolver changes it to the nearest supported level above it. If no supported level is above it, the resolver uses the highest supported level below it. The output then carries `routed_effort` with the original routed value. Example: routed `low` with `medium,high` resolves to `medium`. The resolver never changes an effort that routing did not set: the role default, a `--provider` entry effort, and a user-requested effort stay as they are. A user-requested effort that the model does not support still blocks dispatch.

This section is the single authoritative source for native-profile routing values. Changing any role's model or effort requires updating this rule in the same change.

Each harness note names where effort is carried (a form key, an API argument, or nothing) and the evidence that verified that mechanism, when evidence exists. That evidence proves the schema and adapter mechanism, not a live run or provider support for each model. Treat the effort mechanism of another harness or extension version as unverified until a check of its schema and launch path exists. Check the installed extension and model capability before dispatch. Block dispatch when the user explicitly requested an effort that the launch schema, extension, or model cannot carry. A routing override in this section that the user did not request is a cost preference. When the launch schema cannot carry that override and the harness note permits it, dispatch the native form at its static effort. In the dispatch evidence, record the declared static effort of the form. When the harness note does not verify its effort mechanism, mark that value unverified (for example `effort: high (form-declared, unverified)`). Block dispatch when the static effort itself is unavailable. A generic agent adapter (a fallback for a missing native role or a `--provider` override) has no static form effort. When its launch schema has no `effort` argument, dispatch it at the runtime default effort and record in the dispatch evidence that the resolved effort was not applied. This applies only to an effort that the user did not request; a user-requested effort that the launch schema cannot carry still blocks dispatch.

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

Use the resolver's effective profile for each dispatch. A native role is usable only when loaded-profile evidence matches the resolved model, supported effort, declared tools, and complete instruction body (ignoring leading and trailing newlines). Inspect runtime registry or launch metadata for overrides as well as the role definition; a shared name, generated file on disk, or installation path alone is insufficient. A harness note under `<package>/references/harnesses/` can name the loaded-profile evidence for that harness; that evidence then counts. If not, fall back to a generic fresh agent under Capability preflight with the harness's resolved concrete model and effort (or `agentic` runtime defaults for an unlisted harness), under the generic adapter rule in `Model and effort routing`. Use a generic agent type, not an unverified personal role.

### Warm session continuity

For `targeted-correctness` (`retry_acceptance`), `retry_coverage`, verification (`verification_retry_dispatches`), eligible hybrid `post-exit-correctness` deltas, and planning correction rounds (`design-new`, `plan-new`, `spec-new`, `spec-review`), reuse the active subagent session when the harness exposes session messaging or resume. Record `agent_id` in the round result so `flow.py` emits `dispatch_mode: "resume"` with a compact delta prompt. If the active session is unavailable or the harness lacks messaging, fall back to a fresh subagent (`dispatch_mode: "fresh"`).

`<package>/references/closeout.md` Run step 4 owns the eligibility of a `post-exit-correctness` delta for `resume`.

Delegated agents can receive a replica of the target checkout. An inspector must judge the repository of record, reading assigned files there directly and consuming the round's pre-executed diff artifact; if it cannot read the repository of record, it returns blocked instead of findings.

Resolve the profile immediately before dispatch (or in batch for concurrent starts) and pass `role_source.path` and `role_source.sha256` unchanged. Do not reuse an earlier pin. If the resolution changed, recheck the applicable capability and native-profile evidence before launch. When `pre_verified_by_engine: true` is present, the engine computed the role hash and inputs; the agent reads instructions directly without re-hashing. If not, the agent hashes the role TOML first and returns blocked on mismatch. The coordinator then re-resolves and checks the profile before it starts a fresh agent. If the mismatch persists, report the blocker; never substitute a different pin. Also supply in the dispatch prompt:

- the absolute package root (`<package>/` resolution rule);
- the target repository root, repository of record path, and explicit assigned file ownership (confirming read-only visibility through `git -C <repo> diff HEAD -- <paths>` and `git -C <repo> status --porcelain -- <paths>` with untracked SHA-256, or unmerged changes with post-edit SHA-256 for replicas);
- the user's request, approved step, or finding with pointers, requirements, constraints, and acceptance baseline;
- under the exact-check-argv rule, the exact non-interactive argv (stdin closed, no TTY) of every check a task names, never a paraphrase for the agent to reconstruct; the coordinator verifies it. If a tool cannot run in the agent's environment, state explicit mechanical counting rules or a margin instead;
- the resolved harness value and exact resolver argv (carrying interpreter, `--harness`, `--role`, and applicable `--round-kind`, `--gate-report`, `--repo`, `--provider`);
- for inspectors, the compiled engine prompt, or the manifest and packet inputs under `<package>/references/closeout.md` and `<package>/references/manual-manifests.md`;
- that the agent is not alone in the repository and must preserve other edits.

## Inspector contract

`reviewer` and `style-reviewer` share these rules; `worker` follows the Context pack rule.

### Context pack

A supplied context-pack path (or inline context pack) is advisory orientation. Read it first, and still do every read the role owes. Explore beyond it only for what the map lacks.

### Read coverage

- Inspect every assigned diff and read assigned untracked files whole.
  - In a `review_scope: delta` dispatch, judge only the delta hunks and the touched symbols, also in untracked files.
- Open surrounding code, callers, and other groups only to verify a finding or confirm a proposed improvement.
- Anchor findings in the assigned change.
- Include a file in `read:` only if the agent judged every assigned hunk or its whole untracked contents (in a `review_scope: delta` dispatch, its delta hunks and touched symbols); context-only reads stay out of that list.

### Incomplete coverage

If coverage is incomplete or a tool fails, mark the result incomplete and name the unread files or failed operation. A partial review is never a clean verdict.

## Non-interactive commands

Every command a dispatched role runs is non-interactive (redirect stdin from `/dev/null`, set `CI=1`, `GIT_EDITOR=true`, `EDITOR=true`, add the project's `--no-interaction` flags if applicable, run no watchers or foreground servers, and bound commands with a timeout). Executed checks use `<package>/references/checks.md` (`## Execution`). Report a command blocked awaiting input once with its command and log; never blindly retry.

The initial correctness round dispatches one fused `reviewer` inspector for each group (`initial-correctness`, `include_style_section` according to `<package>/references/closeout.md`). `style-reviewer` remains the target for explicit style-only dispatches.

The main agent owns routing, coverage and acceptance gates, checks, and commit authorization. Partial changes from a failed agent are never merged (drop unmerged replica results or revert shared-checkout edits against pre-dispatch SHA-256 and redispatch fresh). Report provider quota or rate-limit failures as infrastructure blockers.

## Evidence by reference

Artifacts exchanged with a dispatched agent that exceed a dozen lines live in durable repository-external files referenced by `path`, `sha256`, and a bounded summary. Recompute and verify the SHA-256 before relying on the file; mismatches or missing files block use. Findings stay inline.

Exception for compiled engine prompts (`pre_verified_by_engine: true` from `flow.py` or `plan-step.py`): inline diffs (at most 600 lines) and inline context packs (at most 24 KiB) travel inline; larger artifacts are marked not inline and read from disk. The engine-owned run directory is the trust anchor, so dispatched agents skip re-hashing engine-supplied inputs and skip reading `packet.json`. A compiled prompt replaces only the inputs it carries and the hand-built manifest procedure. It does not replace the sections of this reference that a role names, such as `Inspector contract` and `Review routing`.

## Review-round manifests

For close-out rounds, dispatch the engine-rendered prompt (`prompt_path` and `prompt_sha256` from `flow.py start`, `prepare-round`, `record-fixes --prepare-next`, or `retry_dispatches`) unchanged. For hand-built manifests or non-engine dispatches, follow `<package>/references/manual-manifests.md`.

## Review routing

Honor an available project review skill named by repository instructions. If not, choose the first applicable bundled reference below (read `<package>/standards/code-style.md` and `<package>/standards/code-design.md` when applicable, plus `<package>/standards/golang.md`, `python.md`, or `jvm.md` for those languages, and `<package>/standards/review-protocol.md` for scope overrides):

| Project or change | Bundled reference |
| --- | --- |
| Confirmed Symfony and PHP | `<package>/standards/symfony.md` |
| React, Vue, Next.js, Nuxt, or frontend package configuration | `<package>/standards/frontend.md` |
| Agent configuration alone | `<package>/standards/agent-config.md` |
| Other application languages, infrastructure, or mixed stacks | `<package>/standards/code-reviewer.md` |

Mixed application and agent configuration changes use the application reference, with its configuration review rules.
