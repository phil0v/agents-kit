# Cross-review skill for code-flow
2026-11-04 · backlog

## Context

- `wrap-up --gate` runs read-only review with the active harness's configured role models, and `code-flow` has no skill to fan one scoped diff out across user-named models.
- `plugins/code-flow/references/dispatch.md` defines bundled `reviewer` preflight and model selection for each call: if the active harness cannot select a requested model, dispatch stops as blocked.
- Package manifests and `package.json` discover skills from each package's `skills` directory with no operator action, while `plugins/code-flow/tests/test_package.py`, `README.md`, and `docs/install.md` list exposed skills explicitly.

## Summary

| File | Change |
| --- | --- |
| `plugins/code-flow/skills/cross-review/SKILL.md` | New skill: resolves scope and `--models`, dispatches one bundled `reviewer` for each model, and reports the findings of each model read-only |
| `plugins/code-flow/tests/test_package.py` | Adds `"cross-review"` to the exposed workflow skill set |
| `README.md` | Adds `cross-review` to the skills table |
| `docs/install.md` | Adds `"cross-review"` to the Antigravity `skills.json` exclusion list and updates the `code-flow` skill count |

## Steps

1. [ ] Write the cross-review skill
   depends on: none
   acceptance: A1, A2
   creates: plugins/code-flow/skills/cross-review/SKILL.md
   - Declare YAML frontmatter with `name: cross-review`, a trigger-explicit `description`, and `argument-hint: "[<scope>] --models=<model>[,<model>...]"`.
   - Include a `## Package resources` section. That section resolves symlinks on `SKILL.md` first, or uses loader resource-URI metadata if only a URI is supplied, and stops if that metadata is unavailable. It reads `plugins/code-flow/references/dispatch.md` through `<package>`, with no parent-directory (`..`) Markdown links that escape the skill symlink.
   - Trigger only on explicit requests to cross-review a scope across named models; route close-out, fixes, and default-model reviews to `wrap-up` and `wrap-up --gate`.
   - Accept an optional scope resolved with the same rules as `plugins/code-flow/skills/wrap-up/SKILL.md`. `--models=<m1>,<m2>,...` is necessary, with at least one non-empty model name; stop on any other flag.
   - Run capability preflight. Then dispatch one read-only bundled `reviewer` for each named model, following `plugins/code-flow/references/dispatch.md`. Stop and report if the active harness cannot select a requested model.
   - Capture before-and-after snapshots with `plugins/code-flow/scripts/review-snapshot.py`, as `plugins/code-flow/references/closeout.md` directs. Stop with the mutated path named if repository state changes.
   - Report findings grouped by model (severity, file, line, category tag, and the verdict of each model). Stay read-only.
   done when: `plugins/code-flow/skills/cross-review/SKILL.md` passes frontmatter, `argument-hint`, and skill-closure checks in the root test suite
   test: make test-root

2. [ ] Register cross-review in the code-flow package test suite
   depends on: 1
   acceptance: A3
   - Anchor `plugins/code-flow/tests/test_package.py:58` "def test_only_requested_workflows_are_exposed(self):" and add `"cross-review"` to the expected skill set in `test_only_requested_workflows_are_exposed`.
   done when: `plugins/code-flow/tests/test_package.py` verifies `cross-review` discovery and frontmatter metadata and the `code-flow` suite passes
   test: make test-package PACKAGE=code-flow

3. [ ] List cross-review in repository documentation
   depends on: 2
   acceptance: A3
   - Add a `cross-review` row to the skills table in `README.md`.
   - Add `"cross-review"` to the ~/.gemini/config/skills.json `exclude` list in `docs/install.md`. Then update the `code-flow` skill count in `docs/install.md` from 12 to 13.
   done when: `README.md` and `docs/install.md` list `cross-review` accurately and documentation link checks pass
   test: make links

## Acceptance

- A1. `plugins/code-flow/skills/cross-review/SKILL.md` accepts an optional scope plus `--models=<model>[,<model>...]`, dispatches one bundled `reviewer` for each named model with preflight model-selection enforcement, and returns findings grouped by model.
- A2. `plugins/code-flow/skills/cross-review/SKILL.md` declares `argument-hint` and symlink-safe `## Package resources`, enforces the read-only snapshot guard, and edits or commits nothing.
- A3. `plugins/code-flow/tests/test_package.py`, `README.md`, and `docs/install.md` include `cross-review`, and root and `code-flow` checks pass.

## Out of scope

- Automated fixes, disposition merging across models, close-out, and commits (`wrap-up` owns those).
- Standalone non-delegated review without named models (`code-reviewer` and `wrap-up --gate` own those).

## Verification

```sh
make test-root
make test-package PACKAGE=code-flow
make links
```
