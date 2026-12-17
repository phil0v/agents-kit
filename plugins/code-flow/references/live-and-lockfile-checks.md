# Necessary live and lockfile checks

Resolve `<package>` from the calling workflow's absolute package root. Load this reference when a change names live acceptance checks or touches generated lockfiles.

## Necessary live checks

1. Before edits, record each named live check's exact command, checkout, project setup recipe and readiness probe, and isolation requirements. Do the project's safe read-only readiness assessment early. Use previous readiness evidence when its checkout, environment, and other relevant facts have not changed.
2. Report **ready** if the prerequisites are present. Report **setup in scope** if an authorized, bounded recipe already on file can supply them safely. Report **unavailable** if neither is true. Name the unmet prerequisites. An unavailable named check blocks apply. In preflight-only mode, report the assessment without provisioning or starting services.
3. During apply, assign one owner to any setup in scope. The owner can provision in parallel with independent implementation. Wait for readiness before work that needs those resources. Start only authorized, isolated, disposable resources. Do not guess credentials or fixtures or modify shared state. Use `<package>/references/checks.md` (`Execution`) for applicable checks. Clean up owned resources when no longer needed, including when the run stops.
4. Readiness, partial checks, and stubbed checks do not satisfy live acceptance. Run step checks at the step that names them, including regression checks before a fix. Give the final gate the exact live acceptance command, checkout, and readiness record. Run final acceptance under `<package>/references/checks.md` (`Execution`) and the once-only rule in `<package>/references/checks.md` (`Reuse within a run`). Do not weaken the check. If final acceptance does not pass, stop and report its status.

## Lockfile consistency checks

A lockfile excluded from review under the generated-path exclusion rule in `<package>/references/closeout.md` maps to its package manager's own lockfile-consistency argv in the table below. The coordinator selects and executes it like any other selected check under `<package>/references/checks.md` (`Execution` and `Reuse within a run`). Offline execution depends on the tool: a noted argv consults the registry or cache on a miss instead. A generated path the table does not cover has no consistency command. The coordinator records the exclusion and the path hash as a reported limitation instead.

| Lockfile | Consistency argv | Notes |
| --- | --- | --- |
| `composer.lock` | `composer validate --no-check-publish` | |
| `package-lock.json` | `npm install --package-lock-only --dry-run --no-audit --no-fund` | consults the registry or cache on a miss |
| `yarn.lock` | `yarn install --immutable` | consults the registry or cache on a miss |
| `pnpm-lock.yaml` | `pnpm install --frozen-lockfile` | consults the registry or store on a miss |
| `bun.lockb` | `bun install --dry-run` | consults the registry or cache on a miss |
| `Cargo.lock` | `cargo metadata --locked --offline` | |
| `go.sum` | `go mod verify` | |
| `poetry.lock` | `poetry check --lock` | |
| `Pipfile.lock` | `pipenv verify` | |
| `uv.lock` | `uv lock --check --offline` | |
