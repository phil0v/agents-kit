# Repository instructions

## Priorities

Design and evaluate changes in strict priority order:

1. **Quality** — correctness, defect detection, acceptance verification, and safety gates come first; never trade away review depth or verification integrity.
2. **Speed** — reduce wall-clock latency by removing sequential turns, cold starts, and repeated work while keeping quality intact.
3. **Token efficiency** — keep prompts, references, and tool outputs compact and lazy-loaded without dropping necessary rules or evidence.

Prioritize structural and architectural changes over small incremental tweaks. Solve root bottlenecks — workflow boundaries, module ownership, orchestration loops, and data flow — first; leave micro-edits for minor gains last.

## Repository map

- `plugins/` contains the installable `code-flow`, `code-quality`, `local-guards`, and `usage-metrics` packages. It also contains `agy-agents` with the Antigravity agent forms for `code-flow`. `agy-agents` installs for Antigravity only and stays out of the marketplace. Keep package-specific changes in their package.
- Each plugin installs alone and references nothing outside its own directory. Two documented exceptions exist. First, `plugins/agy-agents` is a companion package whose Antigravity forms resolve `<package>/` against `code-flow` and work only with `code-flow` installed (maintainer decision). Second, the `code-flow` and `local-guards` usage-metrics recorder discovery (`../../usage-metrics/scripts/metrics.py`, the marketplace cache, `AGENTS_METRICS_MODULE`) is the one sanctioned optional cross-package probe. That probe is a no-op when the sibling is absent.
- `manifest.toml` at the repository root and `plugins/*/manifest.toml` hold the canonical marketplace and Pi manifest metadata and the metadata of each package for `tools/sync-manifests.py`.
- `.claude-plugin/marketplace.json` lists the packages of the `phil0v` marketplace for Claude Code and Codex. Each entry must lead to the directory of its package and carry the version and description of that package.
- `package.json` makes the whole repository one Pi package. Its `pi.skills` patterns must cover every skill directory.
- `roles/*.toml` are the harness-neutral canonical role definitions edited by hand at the repository root. `plugins/code-flow/roles/` holds the synced canonical copies. `plugins/code-flow/harnesses/codex/` holds the generated Codex harness forms that `make sync` renders from `roles/` and `plugins/code-flow/harnesses/mapping.json`. Do not edit either generated directory. `plugins/code-flow/standards/` holds the review standards; `tools/sync-standards.py` generates every file from `standards/` (do not edit them). `plugins/code-flow/references/` holds the workflow references, with hand-written dispatch notes for each harness under `references/harnesses/<id>.md`. The `claude/`, `codex/`, `empryo/`, `gigacode/`, `opencode/`, and `pi/` subdirectories of `plugins/code-flow/harnesses/`, with `plugins/code-flow/roles/` and `plugins/agy-agents/agents/`, are generated output; do not edit them. `plugins/code-flow/harnesses/mapping.json` is a hand-edited generator input. After editing the roles or the `standards/` canon, regenerate with `make sync` and include the source and generated files.
- `standards/*.md` hold the canonical review standards edited by hand at the repository root. A canon file carries both variants of a passage: `<!-- flow:X -->` holds the standalone text and `<!-- flow-alt:X -->` the workflow text that replaces it. A region without an `alt` is standalone only; an `alt` without its `flow` region is an error. Markers that sit alone on their lines make a block region that occupies whole lines; markers inside a line make an inline region. Cross-standard links use the canon path form `[name](<package>/standards/<name>.md>)`; `make sync` rewrites that form to a relative link for each target file. Edit the prose here and keep the markers; never hand-edit a generated copy.
- Generated copies exist in three places. `plugins/code-flow/standards/*.md` is the workflow render: `FLOW_HEADER`, the `## Routing` preamble, and the scope step come from the generator. `plugins/code-quality/skills/code-reviewer/references/` holds the `code-quality` standalone render (every canon file except `code-reviewer.md`, as plain sibling links). `plugins/code-quality/skills/code-reviewer/SKILL.md` is generated from `standards/code-reviewer.md`, frontmatter included. A skill keeps every file it reads inside its own directory. `docs/install.md` symlinks each skill directory alone into `~/.agents/skills/`, so a relative path that leaves the skill directory breaks there.
- `tools/` holds the repository-level generators, evaluation harness, and setup CLI:
  - `tools/sync-agents.py` syncs the canonical role copies under `plugins/code-flow/roles/`. It also renders all harness agent forms of `plugins/code-flow/harnesses/` (including `codex/`) and `plugins/agy-agents/agents/` from the canonical roles and `plugins/code-flow/harnesses/mapping.json`.
  - `tools/sync-standards.py` swaps canon regions, rewrites canon link paths, offsets workflow step numbers, and writes the generated `plugins/code-flow/standards/` and `plugins/code-quality/skills/code-reviewer/` copies.
  - `tools/sync-hooks.py` renders `hooks.json`, `hooks/claude.json`, and `hooks/codex.json` from `plugins/*/hooks.toml`. Do not edit generated hook manifests by hand.
  - `tools/sync-manifests.py` renders `.claude-plugin/marketplace.json`, root `package.json`, and every package's target JSON manifests (`.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `.antigravity-plugin/plugin.json`, `plugin.json`, `package.json`) from `manifest.toml` and `plugins/*/manifest.toml`. Do not edit generated JSON manifests by hand.
  - `tools/eval-workflows.py` runs the offline deterministic evaluation scorecard for `flow.py` and `policy-guard.py` (`make eval`).
  - `tools/agents-kit.py` provides unified diagnostics (`doctor`, run through `make doctor`), multi-harness installation (`install`), and lockstep version bumps (`bump`).
- `plugins/code-flow/scripts/` holds the workflow runtime scripts, including `flow.py` (the stateful close-out engine CLI: `init`, `prepare-round`, `ingest-round`, `approve-gate`, `record-fixes`, `status`) the shared render module `native_agent_forms.py`. It also holds `native_install.py`, the shared installer preflight module.
- `plugins/local-guards/scripts/` holds `policy-guard.py` (backed by `_policy/`), the unified `PreToolUse` policy engine. It enforces `git push` denial, `refs/backup/*` branch backups, destructive recursive `rm` checks, protected paths, and built-in and custom secret patterns in one process. It also enforces ordered `[[rules]]` from `$AGENTS_HOME/guards.toml` and `.agents-guards.toml` in that process.
- `skills/` holds the standalone `research`, `diagnose-bug`, `retro`, and `review-fix` skills. Package skills stay in their packages.
- `docs/install.md` is the installation runbook.
- Root tests are in `tests/`. Each plugin has its own `tests/`, except `plugins/agy-agents`, which has no test directory.

## Change and validation rules

- Read the nearest applicable `AGENTS.md` before changing files. Use the narrowest relevant source of truth; do not copy shared guidance into package files.
- Run tests only for affected roots: `make test-root` for the root suite, `make test-package PACKAGE=<name>` for one package. `make check` runs every suite, ruff, shellcheck, the manifest and link checks, the sync check, and `claude plugin validate` when the CLI is installed. The `lint` target skips shellcheck when that binary is not installed. Run `make eval` to verify workflow and policy-guard behavior with `tools/eval-workflows.py`, and `make doctor` to run `tools/agents-kit.py doctor`.
- Use the newest available Python 3 interpreter for Python commands. Install test dependencies from the repository root with `python3 -m pip install -r requirements.txt` only when needed.
- Package runtime scripts must run on the system `python3` (3.9+). They use the standard library only, or a vendored fallback committed inside the owning package (`tomllib` through each package's `_tomli`). A runtime pip install is not permitted. Test capability skips cover optional test-only dependencies. They do not cover the needs of runtime scripts.
- For script or hook changes, add or update focused tests. For generated-file sources (`roles/*.toml`, `plugins/code-flow/harnesses/mapping.json`, `standards/*.md`, `plugins/*/hooks.toml`, `manifest.toml`, or `plugins/*/manifest.toml`), run `make sync` and include the output; `make sync-check` fails when generated output is stale.
- Every new test verifies observable behavior or a packaging interface. Script and hook execution, manifests, frontmatter, symlink layout, generated artifacts, and link resolution are such interfaces. Shipped prose is not a test surface. Do not pin its wording, section inventory, or ordering. Do not assert that a phrase is absent. Do not assert the contents of other test files. Do not add a fixture that only the test asserting it reads. Before you add a test, check the affected root for coverage that is already present and extend it rather than duplicate.
- After you implement a plan or change, delete tests that pin shipped prose. Pinned prose covers wording, section inventory, ordering, and the presence or the absence of a phrase. Also delete tests that assert other test files' contents or no longer verify current behavior. Delete fixtures used only by removed tests. Preserve tests of observable behavior, packaging interfaces, and safety invariants. CLI output and synthetic plan and task inputs consumed by scripts are behavior, not shipped prose.
- For documentation-only changes, verify referenced paths and links and review the rendered Markdown. For manifest changes, validate the affected JSON files.
- Keep documentation concise, in English, and use descriptive headings and language-tagged code fences. Use lowercase, hyphenated skill and directory names; preserve established filenames such as `SKILL.md` and `plugin.json`.
- Follow ASD-STE100 (Simplified Technical English) strictly for prose in skills, instruction files, and docs. Do not impose line-length limits.
- Keep skills compact. Use short, direct instructions. State the necessary steps, approvals, stop conditions, and exceptions in `SKILL.md`. For shared procedures, point to the exact reference section instead of repeating it. Remove repetition, not requirements.
- Always include `argument-hint` in the YAML frontmatter of every `SKILL.md`.
- Keep scripts portable. Do not add credentials, machine-specific paths, private data, or unrelated changes.

## Contribution conventions

- Keep each change focused. Use concise imperative commit subjects, optionally prefixed by scope.
- Describe user-facing or maintainer-facing behavior and validation in pull requests; link related issues when relevant.
