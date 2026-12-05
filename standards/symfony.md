<!-- flow:header -->
# Symfony review

Applies to Symfony PHP applications, and the TypeScript that ships alongside them in the same repository.
<!-- /flow:header -->
<!-- flow-alt:header -->
Symfony PHP applications, and the TypeScript that ships alongside them in the same repository. Hand off: a React/Next/Vue/Nuxt frontend of its own → `frontend`; Python, Go, Rust, Java, C# → `code-reviewer`; a diff that is nothing but AI agent configuration → `agent-config`, though mixed with PHP it stays here.
<!-- /flow-alt:header -->

**Verify the project first:** `composer.json` with `symfony/symfony` or `symfony/flex`, plus `config/`, `bin/console`, or `symfony.lock`. If this gate fails, fall back to [code-reviewer](<package>/standards/code-reviewer.md>) under general routing, or stop and report that this reference applies only to Symfony projects when requested directly.

Review as a **senior Symfony developer** and **senior TypeScript developer**.

## Architecture
- **Thin Controllers:** HTTP logic only — business logic goes to services, command handlers or domain models.
- **Constructor DI only:** no `$container->get()` in production services. Use autowiring.
- **DTOs over Entities:** never expose Doctrine entities in API responses or forms.
- **Value Objects:** wrap primitives (`Email`, `Money`, `Slug`) to encapsulate validation and behavior.
- **Domain Events:** cross-cutting side effects (email, logging, sync) go in subscribers, not in the action service.
- **CQRS:** separate reads (Queries) from writes (Commands) in complex domains.

## Database & Doctrine
- **N+1:** flag loops containing `$entity->getRelation()` — use eager loading or JOIN in the repository.
- **No flush in loops:** batch, or flush after the loop completes.
- **Migrations:** additive only — no `DROP COLUMN` without a separate cleanup migration planned.
- **Locking:** pessimistic (`setLockMode(LockMode::PESSIMISTIC_WRITE)`) for critical writes; optimistic (version field) for low-contention entities.
- **Timestamps:** `PrePersist`/`PreUpdate` callbacks or `Timestampable` — never set manually in controllers or services.
- **Soft delete:** avoid on high-traffic tables (breaks unique indexes, bloats queries).

## Doctrine Collections
- **Collection operations:** prefer `filter`, `map`, `exists`, `contains`, `first`, `last`, and `slice` over `toArray()` round-trips or manual loops when behavior is equivalent. Keep explicit loops when an index, an early exit, or other required behavior cannot be expressed clearly with the Collection API.
- **Criteria selection:** use `matching()` with `Criteria` for suitable in-memory selection on an already-loaded collection. An uninitialized ORM association may execute the criteria in SQL instead; PHP and database comparisons can differ, so do not assume the same results in both modes.
- **SQL-bound filters:** put filters that must run in SQL in repository methods using parameterized QueryBuilder or DQL, such as filters on large associations or before pagination. Do not load a collection just to post-filter it or rely on `matching()` to guarantee SQL execution.
- **Mutation:** use the Collection API (for example, `add()` or `removeElement()`). If a mutation would affect traversal, collect the changes and apply them after the loop.

An equivalent simplification is 🟡 Minor; use the existing severity scale for findings with correctness or performance impact.

## Security
- **Validate all input:** Symfony Validator constraints or Form types before any processing.
- **Access control:** `#[IsGranted]`, Voters or explicit checks on every state-changing action.
- **Serialization groups:** `#[Groups]` on DTOs — never leak internal fields (`createdAt`, password hashes, internal IDs) in API responses.
- **No raw SQL string concat:** Doctrine QueryBuilder or prepared statements only.
- **Rate limiting:** required on all publicly-exposed endpoints.

## Performance & Reliability
- **Cache** an expensive DB query or external API call (Symfony Cache component) on a path the profiling rule below shows slow.
- **Never swallow exceptions** — handle it, wrap it with context (`['id' => $id]`), or re-throw; a log line alone does not handle it.
- **Iterators / batch processing** for large datasets in commands and background jobs.
- **HTTP caching:** `Cache-Control`, `ETag`, `Last-Modified` on public GET endpoints.
- **Profile before optimizing:** flag a path assumed slow without Blackfire/Profiler evidence.

## Coding Standards
- `declare(strict_types=1)` on every file; typed properties and return types everywhere.
- No public entity properties — use getters/setters.
- **Messenger handlers:** one message type per handler; handlers idempotent; pass entity IDs not entities (serialized entities go stale).
- **Dead letter transport** configured on all async transports; retry strategy set per transport.
- DTOs immutable (`readonly` properties / constructor promotion).
- Classes > 500 lines or > 10 methods → flag SRP violation.
- **Test coverage:** unit tests for domain logic and services (mocked deps) plus integration tests for repositories and full request cycles — both required.
- **Tests:** Assert every added or changed behavior through its public surface (HTTP request, console command, Messenger handler, service, or repository method), including empty-input, limit, and exception edges. Band missing coverage as 🟠 Major on a newly introduced path and 🟡 Minor on a widened path, and band a test that still passes with the change reverted as 🟡 Minor; tag findings `[tests]` and name the assertion to add. Delegate test substance, bug-fix regressions, isolation, green-suite rules, and legacy exemptions to [test quality](<package>/standards/test-quality.md>), and delegate test shape to [code style](<package>/standards/code-style.md>).

## API Platform (if used)
- Use DTOs as `ApiResource` — never raw Doctrine entities.
- Disable unused default operations explicitly; don't rely on `security` to hide them.
- Different validation groups for `create` vs `update`.

## Frontend / API Contract
- All collection endpoints **must paginate** — no unbounded result sets.
- Consistent error response shape: `{ "error": string, "violations": [...] }`.
- CORS: `nelmio/cors-bundle` with explicit origins — no wildcards in production.
- SPA fallback: catch-all route renders the frontend entry point for non-`/api/` paths.

## Comments

<!-- flow:comments -->
Comment noise is a reportable finding that takes 🔵 Style here, judged against the `## Comments` section of the [review protocol](<package>/standards/review-protocol.md>). When the calling workflow separates the style pass from correctness review, leave comments and [code style](<package>/standards/code-style.md>) to that pass.
<!-- /flow:comments -->
<!-- flow-alt:comments -->
Comment, naming, test-shape, and import findings belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here.
<!-- /flow-alt:comments -->

## Scope guardrails

Scope and cutoffs follow the [review protocol](<package>/standards/review-protocol.md>).

- Skip generated and vendored trees: lockfiles, `vendor/`, `node_modules/`, `var/`, compiled assets, Doctrine proxies.

## Execution

<!-- flow:scope -->Follow the [review protocol](<package>/standards/review-protocol.md>) for scope, repository state, read-only execution, evidence, acceptance, and result coverage.<!-- /flow:scope -->

**Step 1 — Architectural summary**

2–3 sentences: what changed, which layers are affected (controller / service / entity / migration / frontend / config), risk level (low / medium / high).

**Step 2 — Verify in context**

Follow the `## Verify in context` section of the [review protocol](<package>/standards/review-protocol.md>).

Before reporting a missing `#[IsGranted]`, check `config/packages/security.yaml`: an `access_control` rule already covering the path makes its absence a deliberate "any authenticated user", not a finding — report only when the endpoint needs narrower access than that rule grants, or touches another user's data with no ownership check. An empty search result is not evidence of absence: before concluding a REMOVED behavior is gone or that no caller exists, rerun the pattern through a second mechanism — a terminal `grep -rn` over `src` and `tests` — before relying on the negative.
**Step 3 — Numbered findings**

Number only what is actionable and has real impact.

🔴 **Critical** — security vulnerability, data loss risk, broken behavior; fix before merge. 🟠 **Major** — real bug risk, potential future bug, bad practice; fix before merge unless explicitly accepted. <!-- flow:band-style -->🔵 **Style** — style, naming, comments, test shape, imports per [code style](<package>/standards/code-style.md>); report with a concrete suggested correction while remaining read-only. <!-- /flow:band-style --><!-- flow-alt:band-style -->Style, naming, comments, test shape, and imports belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here. <!-- /flow-alt:band-style -->🟡 **Minor** — improvement, small optimization; address if easy. 🟢 **Trivial** — formatting nit; omit if noisy.

<!-- flow:verdict-line -->
Open with a verdict line — `1 Critical, 3 Major, 1 Style, 2 Minor` — then the findings.
<!-- /flow:verdict-line -->
<!-- flow-alt:verdict-line -->
Use the verdict and return format in `<package>/harnesses/codex/reviewer.toml` (`Critical`, `Major`, and `Minor` counts only).
<!-- /flow-alt:verdict-line -->

**Rules:**
- TypeScript findings continue the PHP numbering, never restart.
- Number, cite, and close findings per the `## Findings format` section of the [review protocol](<package>/standards/review-protocol.md>).

## Conventions

- Thin controllers — HTTP logic only; business logic goes to services, command handlers or domain models.
- Constructor DI only — no `$container->get()` in production services.
- DTOs over entities — never expose Doctrine entities in API responses or forms; wrap primitives in value objects.
- `declare(strict_types=1)` on every file; typed properties and return types everywhere.
- No public entity properties — getters/setters only; DTOs immutable (`readonly` properties / constructor promotion).
- Messenger handlers: one message type per handler, idempotent, pass entity IDs not entities.
- No raw SQL string concat — Doctrine QueryBuilder or prepared statements only.
- Validate all input via Validator constraints or Form types; `#[IsGranted]` or Voters on every state-changing action.
- Classes > 500 lines or > 10 methods → flag SRP violation.
- Every behavior the change adds or alters gets a test through its public surface — a request, a command, a handler, a service or repository method — its edges included; a test that passes with the change reverted proves nothing.
- All collection endpoints paginate; consistent error shape `{ "error": string, "violations": [...] }`.
