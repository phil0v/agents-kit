Read `<package>/standards/review-protocol.md` before this reference. Resolve `<package>` from the dispatch context.

## Routing

Backends in Python, Go, Java, Kotlin, Node, TypeScript, PHP (non-Symfony), and mixed languages; UI code outside React and Vue, and `package.json`. General security audits (OWASP Top 10, secrets, auth) and infrastructure as code (Terraform, Docker, Kubernetes, CI and CD) when no narrower skill applies. Hand off confirmed React, Next.js, Vue, or Nuxt to `frontend`. Its gate: `package.json` with `react`, `next`, `vue`, or `nuxt`, plus `.tsx`, `.jsx`, or `.vue` files. Hand off confirmed Symfony (`composer.json` with `symfony/symfony` or `symfony/flex`, plus `config/`, `bin/console`, or `symfony.lock`) to `symfony`. Hand off a pure AI agent-configuration diff to `agent-config`; a diff mixed with code stays here.

## Review categories

| Category | Tag | Critical when | Major when | Minor when | Standard |
|---|---|---|---|---|---|
| Correctness | `[correctness]` | a reachable production path returns a wrong result, loses or corrupts data, or crashes the process | a wrong result or an unhandled crash on an input the code accepts — an edge, a boundary, a concurrent caller | a wrong result only on an input the boundary already rejects | this row |
| Security | `[security]` | injection, auth bypass, secret exposure or deserialization of untrusted input reachable from outside | the same reachable only by an authenticated or internal caller | a hardening gap with no reachable exploit | this row and [code design](code-design.md)'s Security section; OWASP Top 10, hardcoded or logged secrets, crypto and key management, API authentication and authorization |
| Performance | `[performance]` | unbounded growth of memory, connections or disk under normal load | N+1 or O(n²) on a path the change or its tests show as hot, blocking input or output in an async context | the same cost on a path neither the change nor its tests show as hot | this row |
| Reliability | `[reliability]` | a duplicate side effect from a redelivered or re-issued call that corrupts state | a retried network call without idempotency; a non-idempotent webhook handler, message consumer, or scheduled job; an outbound call with no timeout | a production config value outside its documented range with no failing path shown | this row |
| Infrastructure & config | `[infrastructure-&-config]` | a container running as root with a secret mounted, a CI step printing or committing a secret | a missing resource limit, health probe or restart policy, an image not pinned as [code design](code-design.md)'s Simplicity section requires, Terraform state untracked | a hardening gap | this row |
| Tests | `[tests]` | — | added or changed behavior without a public-surface test; handled edge or error with no case; guard or bug fix with no test failing without it. Also a test that cannot fail on its named behavior, or a flaky construct (timing, ordering, shared mutable state). | an untested path the change only widened, a test that still passes with the change reverted | this row and [test quality](test-quality.md); the finding names the assertion to add or the test to delete |
| Design | `[architecture], [isolation], [concurrency], [errors], [simplicity], [data], [api], [resilience], [observability], [go], [python], [jvm], [smells]` | the band line opening the code-design section the tag names | that band line | that band line | [code design](code-design.md), read when it is not already preloaded |
| Acceptance | `[acceptance]` | — | an unmet plan criterion, as `<package>/roles/reviewer.toml` traces it. Also added behavior outside supplied criteria or plan steps, naming the code location and exceeded scope. | — | `<package>/roles/reviewer.toml` |

A Correctness, Performance, or Reliability breach named in [code design](code-design.md)'s Concurrency section takes `[concurrency]` and the higher of that row's band and the Concurrency band. A Security or Resilience breach takes the higher of that row's band and the matching [code design](code-design.md) section band.

A comment, naming, test-shape, or import finding belongs to [code style](code-style.md) and `style-reviewer`, never raised here. A test's substance belongs to [test quality](test-quality.md) and is raised here.

## Scope guardrails

Scope and cutoffs follow the [review protocol](review-protocol.md).

- Skip generated and vendored trees: lockfiles, `node_modules/`, `vendor/`, compiled and minified assets, `.pb.go`, OpenAPI and protobuf output, migration snapshots.
- Prompt files are source. In a mixed diff, review them against [agent configuration review](agent-config.md)'s `## Review categories` and `## Bands`. Tag each finding with its matching agent-config category.

## Execution

**Step 1 — Resolve scope**

Follow the scope and comparison rules in `<package>/standards/review-protocol.md`.

**Step 2 — Architectural summary**

2–3 sentences: what changed, which layers are affected, risk level (low / medium / high).

**Step 3 — Verify in context**

Follow the `## Verify in context` section of the [review protocol](review-protocol.md).

**Step 4 — Numbered findings**

Number only what is actionable and has real impact.

Severity is the band column the finding's category row gives. For the Design row, use the band line opening the tagged code-design section. A finding matching no cell is 🟡 Minor (code-design owns its own rule). Omit 🟢 Trivial nits.

**Rules:**
- Format findings according to the `## Findings format` section of the [review protocol](review-protocol.md).
