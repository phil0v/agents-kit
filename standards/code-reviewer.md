<!-- flow:frontmatter -->
---
name: code-reviewer
description: Elite code reviewer for security, performance, and production reliability. Use for Python, Go, PHP (non-Symfony), multi-language, config/infrastructure, and general security audits. Specialized rule sets for React/Next.js/Vue/Nuxt, Symfony/PHP, and AI agent configuration are included as references. Use PROACTIVELY for code quality assurance.
argument-hint: "[target-branch]"
---

Read the [review protocol](<package>/standards/review-protocol.md>), [code design](<package>/standards/code-design.md>), and [code style](<package>/standards/code-style.md>), and resolve the diff route in `## Routing` first. Relative links resolve from this file.

<!-- /flow:frontmatter -->
<!-- flow:routing -->
## Routing

Backends in Python, Go, Node, TypeScript, PHP (non-Symfony), and mixed languages; UI code outside React and Vue, and `package.json`. General security audits (OWASP Top 10, secrets, auth) and infrastructure as code (Terraform, Docker, Kubernetes, CI and CD) when no narrower reference applies. Route by the diff, verify-first:

| Diff | Reference |
|---|---|
| Confirmed React, Next.js, Vue, or Nuxt (`package.json` with `react`, `next`, `vue`, or `nuxt`, plus `.tsx`, `.jsx`, or `.vue` files). This covers its CSS, `package.json`, build config, and frontend CI | [frontend review](<package>/standards/frontend.md>) |
| Confirmed Symfony PHP (`composer.json` with `symfony/symfony` or `symfony/flex`, plus `config/`, `bin/console` or `symfony.lock`) | [Symfony review](<package>/standards/symfony.md>) |
| Nothing but AI agent configuration | [agent configuration review](<package>/standards/agent-config.md>) |

Review a diff matching a reference's verification gate against that reference's body. Under general routing, a diff failing a reference's gate falls through to this document. If the caller requested a specific reference and the project fails its gate, stop and report it out of route. A diff mixing agent configuration with application code stays here: review prompt files against [agent configuration review](<package>/standards/agent-config.md>)'s categories, banded by its `## Bands` section.

Read [test quality](<package>/standards/test-quality.md>) when the diff includes application code, infrastructure or config code, or tests. Skip reading it only on pure AI agent-configuration diffs routed to [agent configuration review](<package>/standards/agent-config.md>) with no test files.
<!-- /flow:routing -->
<!-- flow-alt:routing -->
Backends in Python, Go, Node, TypeScript, PHP (non-Symfony), and mixed languages; UI code outside React and Vue, and `package.json`. General security audits (OWASP Top 10, secrets, auth) and infrastructure as code (Terraform, Docker, Kubernetes, CI and CD) when no narrower skill applies. Hand off confirmed React, Next.js, Vue, or Nuxt to `frontend`. Its gate: `package.json` with `react`, `next`, `vue`, or `nuxt`, plus `.tsx`, `.jsx`, or `.vue` files. Hand off confirmed Symfony (`composer.json` with `symfony/symfony` or `symfony/flex`, plus `config/`, `bin/console`, or `symfony.lock`) to `symfony`. Hand off a pure AI agent-configuration diff to `agent-config`; a diff mixed with code stays here.
<!-- /flow-alt:routing -->

## Review categories

| Category | Tag | Critical when | Major when | Minor when | Standard |
|---|---|---|---|---|---|
| Correctness | `[correctness]` | a reachable production path returns a wrong result, loses or corrupts data, or crashes the process | a wrong result or an unhandled crash on an input the code accepts — an edge, a boundary, a concurrent caller | a wrong result only on an input the boundary already rejects | this row |
| Security | `[security]` | injection, auth bypass, secret exposure or deserialization of untrusted input reachable from outside | the same reachable only by an authenticated or internal caller | a hardening gap with no reachable exploit | this row and [code design](<package>/standards/code-design.md>)'s Security section; OWASP Top 10, hardcoded or logged secrets, crypto and key management, API authentication and authorization |
| Performance | `[performance]` | unbounded growth of memory, connections or disk under normal load | N+1 or O(n²) on a path the change or its tests show as hot, blocking input or output in an async context | the same cost on a path neither the change nor its tests show as hot | this row |
| Reliability | `[reliability]` | a duplicate side effect from a redelivered or re-issued call that corrupts state | a retried network call without idempotency; a non-idempotent webhook handler, message consumer, or scheduled job; an outbound call with no timeout | a production config value outside its documented range with no failing path shown | this row |
| Infrastructure & config | `[infrastructure-&-config]` | a container running as root with a secret mounted, a CI step printing or committing a secret | a missing resource limit, health probe or restart policy, an image not pinned as [code design](<package>/standards/code-design.md>)'s Simplicity section requires, Terraform state untracked | a hardening gap | this row |
| Tests | `[tests]` | — | added or changed behavior without a public-surface test; handled edge or error with no case; guard or bug fix with no test failing without it. Also a test that cannot fail on its named behavior, or a flaky construct (timing, ordering, shared mutable state). | an untested path the change only widened, a test that still passes with the change reverted | this row and [test quality](<package>/standards/test-quality.md>); the finding names the assertion to add |
| Design | `[architecture], [isolation], [concurrency], [errors], [simplicity], [data], [api], [resilience], [observability], [go], [python], [smells]` | the band line opening the code-design section the tag names | that band line | that band line | [code design](<package>/standards/code-design.md>), read when it is not already preloaded |
<!-- flow:acceptance -->
| Acceptance | `[acceptance]` | — | an unmet plan criterion, as the [review protocol](<package>/standards/review-protocol.md>) traces it. Also added behavior outside supplied criteria or plan steps, naming the code location and exceeded scope. | — | [review protocol](<package>/standards/review-protocol.md>) |
<!-- /flow:acceptance -->
<!-- flow-alt:acceptance -->
| Acceptance | `[acceptance]` | — | an unmet plan criterion, as `<package>/roles/reviewer.toml` traces it. Also added behavior outside supplied criteria or plan steps, naming the code location and exceeded scope. | — | `<package>/roles/reviewer.toml` |
<!-- /flow-alt:acceptance -->

A Correctness, Performance, or Reliability breach named in [code design](<package>/standards/code-design.md>)'s Concurrency section takes `[concurrency]` and the higher of that row's band and the Concurrency band. A Security or Resilience breach takes the higher of that row's band and the matching [code design](<package>/standards/code-design.md>) section band.

<!-- flow:comment-routing -->
A comment, naming, test-shape or import finding follows [code style](<package>/standards/code-style.md>) and takes 🔵 Style; a test's substance follows [test quality](<package>/standards/test-quality.md>) and takes its section's band. When the calling workflow separates the style pass from correctness review, leave style to that pass and keep test quality with correctness.
<!-- /flow:comment-routing -->
<!-- flow-alt:comment-routing -->
A comment, naming, test-shape, or import finding belongs to [code style](<package>/standards/code-style.md>) and `style-reviewer`, never raised here. A test's substance belongs to [test quality](<package>/standards/test-quality.md>) and is raised here.
<!-- /flow-alt:comment-routing -->

## Scope guardrails

Scope and cutoffs follow the [review protocol](<package>/standards/review-protocol.md>).

<!-- flow:skip -->
- Run `scripts/review-scope.py` as the [review protocol](<package>/standards/review-protocol.md>) directs. `scripts/review-scope-defaults.json` holds its `exclude` and `secret_paths` patterns, which mark files `excluded` and `blocked`.
- Run `scripts/standards-slice.py` in the code-reviewer skill directory (matching `scripts/review-scope.py`) with `--repo <path>`. Pass only the regular `reviewable` files present in the `scripts/review-scope.py` output. It selects relevant references and slices budgeted sections. Omit deleted entries (including the deleted path of a rename) and never pass `excluded` or `blocked` paths. Skip `scripts/standards-slice.py` when no present regular `reviewable` files remain.
<!-- /flow:skip -->
<!-- flow-alt:skip -->
- Skip generated and vendored trees: lockfiles, `node_modules/`, `vendor/`, compiled and minified assets, `.pb.go`, OpenAPI and protobuf output, migration snapshots.
<!-- /flow-alt:skip -->
- Prompt files are source. In a mixed diff, review them against [agent configuration review](<package>/standards/agent-config.md>)'s `## Review categories` and `## Bands`. Tag each finding with its matching agent-config category.

## Execution

<!-- flow:scope -->Follow the [review protocol](<package>/standards/review-protocol.md>) for scope, repository state, read-only execution, evidence, acceptance, and result coverage.<!-- /flow:scope -->

**Step 1 — Architectural summary**

2–3 sentences: what changed, which layers are affected, risk level (low / medium / high).

**Step 2 — Verify in context**

Follow the `## Verify in context` section of the [review protocol](<package>/standards/review-protocol.md>).

**Step 3 — Numbered findings**

Number only what is actionable and has real impact.

Severity is the band column the finding's category row gives. For the Design row, use the band line opening the tagged code-design section. A finding matching no cell is 🟡 Minor (code-design owns its own rule). Omit 🟢 Trivial nits.

**Rules:**
- Format findings according to the `## Findings format` section of the [review protocol](<package>/standards/review-protocol.md>).
