# DevOps flow package with a local pre-deploy test gate
2026-12-01 · backlog

## Context

- The request asks for an installable `devops-flow` package that runs local `unit`, `smoke`, and `e2e` test layers as a manual pre-deploy gate.
- The request named `ecc` without defining it; `ecc` stays out of scope until clarified.
- Each skill keeps every file it reads inside its own directory so standalone symlinks in ~/.agents/skills/ work without `## Package resources`.
- The root Pi manifest glob `package.json:12` '"./plugins/*/skills/*"' covers skills in a new package under `plugins/` with no operator action.
- Every skill declares `argument-hint`, as `AGENTS.md:39` "- Always include `argument-hint` in the YAML frontmatter of every `SKILL.md`." states.
- Hook-free packages declare `targets = ["claude", "plugin", "pi"]` in their `plugins/code-quality/manifest.toml`. `make sync` renders the target JSON manifests from it, following `plugins/code-quality/plugin.json:2` '"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",'.
- The root `manifest.toml` `[marketplace].plugins` list is the source for `.claude-plugin/marketplace.json`. Each package `manifest.toml` `version` key is the only version source. `make sync` copies it into every generated manifest, and `tools/agents-kit.py bump` keeps all package versions in lockstep.
- Package runtime scripts run on system `python3` 3.9 or newer using the standard library only.

## Summary

| File | Change |
| --- | --- |
| `plugins/devops-flow/skills/deploy-gate/scripts/run_gate.py` | New self-contained gate runner script inside the `deploy-gate` skill directory |
| `plugins/devops-flow/tests/test_run_gate.py` | Behavioral tests for layer ordering, stop-on-failure, config errors, and exit codes |
| `plugins/devops-flow/skills/deploy-gate/SKILL.md` | New pre-deploy gate skill invoking its local `run_gate.py` script |
| `plugins/devops-flow/tests/test_package.py` | Packaging tests for exposed skill frontmatter and runner script presence |
| `plugins/devops-flow/manifest.toml` | New canonical package manifest source with the lockstep `version` and `targets = ["claude", "plugin", "pi"]` |
| `plugins/devops-flow/plugin.json` | Generated portable package manifest from `make sync` |
| `plugins/devops-flow/package.json` | Generated Pi package manifest from `make sync` |
| `plugins/devops-flow/.claude-plugin/plugin.json` | Generated Claude Code plugin manifest from `make sync` |
| `.claude-plugin/marketplace.json` | Generated `devops-flow` entry from `make sync` |
| `manifest.toml` | Adds `devops-flow` to `[marketplace].plugins`; `make sync` regenerates `.claude-plugin/marketplace.json` |
| `Makefile` | Adds `devops-flow` to `PACKAGES` |
| `tests/test_packages.py` | Adds `devops-flow` to the marketplace package set |
| `tests/test_skills.py` | Adds `devops-flow` to `PACKAGES` portability checks |
| `README.md` | Adds `devops-flow` package row, `deploy-gate` skill row, install commands, and package counts |
| `docs/install.md` | Adds client install commands, skills link loop entry, `skills.json` exclusion, and 5-marketplace / 6-plugin counts |
| `AGENTS.md` | Adds `devops-flow` to the `plugins/` repository map bullet |
| `package.json` | Extends root package description to mention the pre-deploy gate package |

## Steps

1. [ ] Add the gate runner script with behavioral tests
   depends on: none
   acceptance: A1, A2, A3
   creates: plugins/devops-flow/skills/deploy-gate/scripts/run_gate.py, plugins/devops-flow/tests/test_run_gate.py
   - Write `plugins/devops-flow/skills/deploy-gate/scripts/run_gate.py` using the Python 3.9+ standard library only.
   - Read `.devops-flow.json` from the directory that `--root <dir>` names. If `--root` is absent, read it from the current working directory.
   - Accept optional string command keys `unit`, `smoke`, and `e2e`; treat an omitted or empty string as unconfigured.
   - Exit 2 with a descriptive message if `.devops-flow.json` is missing, invalid JSON, not a JSON object, or contains unknown keys. Also exit 2 if it has a non-string layer value or configures zero layers.
   - Execute configured layers sequentially in the fixed order `unit`, `smoke`, `e2e` with working directory set to the target root.
   - If a layer exits non-zero, stop immediately without running later layers, print the failed layer, command, and exit code, and exit 1.
   - If all configured layers exit 0, print one status line for each executed layer and exit 0.
   - Write `plugins/devops-flow/tests/test_run_gate.py` covering execution order, first-failure stop, exit codes 0/1/2, and invalid or missing configs.
   done when: `plugins/devops-flow/tests/test_run_gate.py` passes on Python 3
   test: python3 -m unittest discover -s plugins/devops-flow/tests -v

2. [ ] Add the deploy-gate skill and package tests
   depends on: 1
   acceptance: A4, A5
   creates: plugins/devops-flow/skills/deploy-gate/SKILL.md, plugins/devops-flow/tests/test_package.py
   - Write `plugins/devops-flow/skills/deploy-gate/SKILL.md` with `name: deploy-gate`, trigger-explicit `description`, and `argument-hint: "[<project-root>]"`.
   - Resolve `run_gate.py` inside the skill's own `scripts` subdirectory relative to `SKILL.md` so ~/.agents/skills/deploy-gate symlinks stay self-contained without `## Package resources`.
   - Run `plugins/devops-flow/skills/deploy-gate/scripts/run_gate.py` with `--root` set to `<project-root>` when supplied. If `<project-root>` is not supplied, use the working directory.
   - If `.devops-flow.json` is missing or invalid (exit 2), stop and report the missing or invalid file and expected `{ "unit": "...", "smoke": "...", "e2e": "..." }` schema without creating files.
   - If a layer fails (exit 1), stop and report the failed layer, command, and exit status.
   - If all layers pass (exit 0), report the status of each layer and state that deployment remains manual.
   - Write `plugins/devops-flow/tests/test_package.py` verifying the exposed skill set, frontmatter keys, and runner script path.
   done when: the `devops-flow` package test suite passes and `plugins/devops-flow/skills/deploy-gate/SKILL.md` references nothing outside its own skill directory
   test: python3 -m unittest discover -s plugins/devops-flow/tests -v

3. [ ] Register devops-flow in manifests and packaging suites
   depends on: 1, 2
   acceptance: A6
   creates: plugins/devops-flow/manifest.toml, plugins/devops-flow/plugin.json, plugins/devops-flow/package.json, plugins/devops-flow/.claude-plugin/plugin.json
   - Create `plugins/devops-flow/manifest.toml` with `name = "devops-flow"`, `license = "MIT"`, `targets = ["claude", "plugin", "pi"]`, and one description. Set its `version` key to the lockstep version that the root `manifest.toml` and the other package `manifest.toml` files declare. Read it from `manifest.toml` at execution time.
   - Add `"devops-flow"` to `[marketplace].plugins` in the root `manifest.toml`.
   - Run `make sync` to render `plugins/devops-flow/plugin.json`, `plugins/devops-flow/package.json`, `plugins/devops-flow/.claude-plugin/plugin.json`, and the `devops-flow` entry of `.claude-plugin/marketplace.json`. Do not edit the generated JSON by hand. Run `make sync-check` to confirm the output is current.
   - Add `devops-flow` to `PACKAGES` in `Makefile`, to the expected marketplace package set in `tests/test_packages.py`, and to `PACKAGES` in `tests/test_skills.py`.
   done when: `make test-package PACKAGE=devops-flow`, `make manifests`, and `make test-root` pass
   test: make test-package PACKAGE=devops-flow && make test-root

4. [ ] Update repository documentation and map
   depends on: 3
   acceptance: A7
   - In `README.md`, add `devops-flow` to the packages table, `deploy-gate` to the skills table, and the client install commands. Also update the layout count (five marketplace packages plus `agy-agents`).
   - In `docs/install.md`, add `devops-flow` to the intro marketplace list (five marketplace packages; six Antigravity plugins including `agy-agents`). Also add the client install and validate commands, the ~/.agents/skills/ link loop, and the ~/.gemini/config/skills.json `exclude` list (`"deploy-gate"`).
   - Add `devops-flow` to the `plugins/` bullet in `AGENTS.md` and mention the pre-deploy gate package in the root `package.json` description.
   done when: `make links` and `make manifests` pass and the package and plugin counts match across `README.md`, `docs/install.md`, and `AGENTS.md`
   test: make links && make manifests

## Acceptance

- A1. `run_gate.py` executes configured layers in the fixed order `unit`, `smoke`, `e2e` and stops at the first non-zero exit with status 1.
- A2. Missing, malformed, empty, or unknown-key `.devops-flow.json` configurations exit 2 with the reason named.
- A3. When every configured layer exits 0, `run_gate.py` prints one status line for each executed layer and exits 0.
- A4. `deploy-gate` invokes its skill-local `run_gate.py` without leaving the skill directory, creates no files, and performs no deploy step.
- A5. On missing or invalid `.devops-flow.json`, `deploy-gate` stops and reports the file path and expected schema.
- A6. `plugins/devops-flow/manifest.toml` declares the lockstep version that `manifest.toml` carries. `make sync` renders the generated JSON manifests with no hand edit, and `make sync-check` passes. The package passes `Makefile`, `tests/test_packages.py`, `tests/test_skills.py`, and `tests/test_skill_closure.py`.
- A7. `README.md`, `docs/install.md` (including `skills.json` exclusions and 5-marketplace / 6-plugin counts), `AGENTS.md`, and `package.json` document `devops-flow` and pass `make links`.

## Decisions

- Ship `devops-flow` as an installable hook-free marketplace package. `plugins/devops-flow/manifest.toml` is the canonical source; `make sync` renders `plugins/devops-flow/plugin.json`, `plugins/devops-flow/package.json`, and `plugins/devops-flow/.claude-plugin/plugin.json` from it.
- Keep `plugins/devops-flow/skills/deploy-gate/scripts/run_gate.py` inside the `deploy-gate` skill directory so standalone skill symlinks stay self-contained.
- Gate only; deployment remains manual.
- Read layer commands solely from `.devops-flow.json` at the target project root. At least one layer among `unit`, `smoke`, and `e2e` must be configured.
- Run layers sequentially in one Python 3.9+ standard-library process without subagent dispatch or usage-metrics hooks in the initial version.

## Out of scope

- Executing deployments, releases, or CI pipeline integrations.
- Integrating the undefined `ecc` test source.
- Parallel layer execution, timeouts for each layer, or working directories for each layer.

## Open questions

- [ ] What is the `ecc` test source named in the original request? Resolve before planning external test-source support.

## Verification

```sh
make check
```
