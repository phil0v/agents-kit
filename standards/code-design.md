# Code design

`DESIGN-CODE-DESIGN-1` Scope is the lines the change touches; untouched code stays untouched.

`DESIGN-CODE-DESIGN-2` Each section's opening band line is its band; no matching clause is Minor. Style rules belong in code-style.

## Architecture

`DESIGN-ARCHITECTURE-1` Critical: interpolated text reachable from input at a sink. Major: wrong-way dependency, skipped layer, unvalidated boundary input, fail-open auth or config default, float used for money. Minor: bucket package, one-caller abstraction.

- `DESIGN-ARCHITECTURE-2` Dependencies point one way, toward the domain
- `DESIGN-ARCHITECTURE-3` An interface is declared where it is used
- `DESIGN-ARCHITECTURE-4` A layer talks to the layer below it, not past it
- `DESIGN-ARCHITECTURE-5` Modules are cut by feature, not by technical kind
- `DESIGN-ARCHITECTURE-6` An abstraction earns its place with the second caller
- `DESIGN-ARCHITECTURE-7` Two or three short functions live in the file that calls them
- `DESIGN-ARCHITECTURE-8` Unexported by default; exported only for a real caller
- `DESIGN-ARCHITECTURE-9` A published contract changes by addition; removal or rename waits for zero callers
- `DESIGN-ARCHITECTURE-10` A field arrives with its reader
- `DESIGN-ARCHITECTURE-11` No circular dependencies: the shared part moves down
- `DESIGN-ARCHITECTURE-12` State has one owner; everything else derives it or receives it
- `DESIGN-ARCHITECTURE-13` A value two paths both need has one definition both read
- `DESIGN-ARCHITECTURE-14` Dependencies arrive through the constructor as values
- `DESIGN-ARCHITECTURE-15` Validate at the boundary; code inside trusts its own types
- `DESIGN-ARCHITECTURE-16` Nothing crosses a sink as interpolated text; the sink's own tool parameterizes or escapes SQL, shell, HTML and URLs
- `DESIGN-ARCHITECTURE-17` Make illegal states unrepresentable: replace interdependent boolean flags with one explicit state enum or discriminated union and a validated transition table
- `DESIGN-ARCHITECTURE-18` Store and transmit timestamps in UTC with an explicit zone. Measure timeouts or durations with a monotonic clock. Never use floating-point numbers for money, balances, or exact rates — use integer minor units or fixed-point `Decimal`.
- `DESIGN-ARCHITECTURE-19` Fail closed on authorization checks, feature flags, and missing or invalid configuration. Deny access or fall back to the safest minimum instead of permitting by default.
- `DESIGN-ARCHITECTURE-20` Define partial-failure semantics explicitly for batch operations: all-or-nothing in a transaction or item-level error reporting. Never leave half-applied state silently.

## Isolation

`DESIGN-ISOLATION-1` Critical: a transaction nested or opened inside a repository on a write path. Critical: an irreversible external side effect inside an open database transaction before commit. Major: forced outside change, unowned opened resource, or side effect below the edge. Major: hidden mutation of caller-owned input, leaked internal mutable state, or side effect inside a read, query, or validator function. Minor: more than four collaborators. A breach that the Concurrency section names takes `[concurrency]` and the higher of the two bands.

- `DESIGN-ISOLATION-2` A module hides its internals behind a narrow contract
- `DESIGN-ISOLATION-3` A change inside a module never forces a change outside it
- `DESIGN-ISOLATION-4` Few collaborators: more than four collaborators is holding work that belongs to whoever owns the data
- `DESIGN-ISOLATION-5` A component owns what it opens: files, connections and goroutines are closed by whoever created them
- `DESIGN-ISOLATION-6` A transaction spans one use case, never inside a repository and never nested
- `DESIGN-ISOLATION-7` Side effects stay at the edges of the system
- `DESIGN-ISOLATION-8` A timeout, budget or margin is derived from the whole unit it bounds
- `DESIGN-ISOLATION-9` Never mutate caller-owned collections, objects, or configs unless mutation is the explicit contract, and never return internal mutable state by reference
- `DESIGN-ISOLATION-10` Separate commands from queries: read, lookup, calculation, and validation functions (`get*`, `find*`, `is*`, `validate*`) cause no side effects.
- `DESIGN-ISOLATION-11` Never execute irreversible external side effects (webhooks, emails, queue publishes, external API calls) inside an open database transaction before commit. Use a transactional outbox or run them after commit with idempotency.

## Concurrency

`DESIGN-CONCURRENCY-1` Critical: a race or lost write that corrupts shared state on a write path. The breach is of `DESIGN-CONCURRENCY-2` to `DESIGN-CONCURRENCY-4`, `DESIGN-CONCURRENCY-8`, or `DESIGN-CONCURRENCY-10`. Major: such a breach off a write path, or a blocking thread mutex held across input, output, or an await. Major: an async lock held across an unserialized await. Major: an unreleased lock or permit on any path, locks taken in different orders, or an unbounded lock wait. Major: a distributed lock without expiry or fencing token, unbounded fan-out or work queue, or pool shutdown that skips waiting for workers. Minor: any other breach here. Idempotency of retried and redelivered work is the review skill's `[reliability]` row.

- `DESIGN-CONCURRENCY-2` Race conditions: shared mutable state that concurrent callers reach (threads, goroutines, requests, workers, processes) has one synchronization owner. Use a lock, an atomic, a channel, or the database.
- `DESIGN-CONCURRENCY-3` A check-then-act or read-modify-write on shared state is one atomic step. Use a lock over both parts, compare-and-swap, a conditional write or upsert, a unique constraint, or a row lock. Never make a separate read and write.
- `DESIGN-CONCURRENCY-4` Atomic operations cover one value: two values that must change together share one lock, never two atomics. A compare-and-swap loop retries on failure and reads the value again.
- `DESIGN-CONCURRENCY-5` Mutex and semaphore: a blocking thread mutex covers memory work only. No input, output, network call, `await`, or caller-supplied callback runs while held. An async lock spans an `await` only when it serializes that awaited resource.
- `DESIGN-CONCURRENCY-6` A lock or semaphore permit is released on every path, errors and panics included: `defer`, `finally`, `with` or `using` directly after the acquire.
- `DESIGN-CONCURRENCY-7` Deadlocks: code that holds more than one lock takes them in one fixed order on every path. Every lock wait has a bound: a timeout, a try-lock, or a cancelled context. The use case that owns a transaction retries a database deadlock or serialization error a bounded number of times.
- `DESIGN-CONCURRENCY-8` Optimistic concurrency: an update carries the read version or timestamp in its `WHERE` clause or `If-Match` header. It checks the affected-row count or 412 response. If that check shows a conflict, it retries with a bound or returns a conflict error. It never overwrites in silence.
- `DESIGN-CONCURRENCY-9` Pessimistic concurrency: take a row lock (`SELECT ... FOR UPDATE`) or transaction-scoped advisory lock inside the writing transaction, on the fewest rows. Use `NOWAIT` or `SKIP LOCKED` where a waiter has other work.
- `DESIGN-CONCURRENCY-10` Transaction isolation levels: a transaction that writes from what it read can meet lost update, write skew, or phantom. It runs at an isolation level that blocks the anomaly, or locks the rows it read. Never trust the database default without checking it.
- `DESIGN-CONCURRENCY-11` MVCC: a snapshot read does not see writes that commit after the snapshot, so it is stale at write time. A transaction that holds a snapshot calls no service other than its database and waits on no user input.
- `DESIGN-CONCURRENCY-12` Distributed locking: the database serializes work where it can with a row lock, advisory lock, or unique constraint. If not, a cross-process or cross-host lock has an expiry and a holder identity checked on release. The protected resource checks a fencing token on each write.
- `DESIGN-CONCURRENCY-13` Concurrent fan-out has a bound: a worker pool, a semaphore or a concurrency limit, never one task for each input item.
- `DESIGN-CONCURRENCY-14` Thread and worker pools: a pool has a bounded queue and a full-queue policy (block, reject, or drop with a metric). On shutdown it stops intake, drains or cancels in-flight work under a deadline, and waits for its workers.

## Errors

`DESIGN-ERRORS-1` Critical: an error swallowed on a write or respond path. Major: swallowed or prose-parsed elsewhere, or a dependency's error type crossing the module. Minor: context wrapped twice.

- `DESIGN-ERRORS-2` An error is never swallowed — handle it, wrap it, or let it propagate. Discarding a bare `Close` on a read-only resource is permitted.
- `DESIGN-ERRORS-3` Wrap with context once, at a boundary; the message names the operation and its input
- `DESIGN-ERRORS-4` An error carries a value the caller can branch on — a type or a sentinel, never prose or a dependency's type
- `DESIGN-ERRORS-5` A pattern that can miss fails naming what it expected at the line it reads

## Simplicity

`DESIGN-SIMPLICITY-1` Major: an unmeasured cache, pool, batch or index on a hot path, an unpinned image, or a pass-through layer on a public surface. Minor: any other breach here. A concurrency bound that `DESIGN-CONCURRENCY-13` or `DESIGN-CONCURRENCY-14` requires is not an optimization.

- `DESIGN-SIMPLICITY-2` The simplest code that solves today's problem wins
- `DESIGN-SIMPLICITY-3` An option, flag or configuration entry arrives with the request that asked for it
- `DESIGN-SIMPLICITY-4` An optimization earns its place with a measurement
- `DESIGN-SIMPLICITY-5` Two functions, not one: more than two sentences to explain, or a boolean parameter splitting the body
- `DESIGN-SIMPLICITY-6` Guard clauses first: no `else` after a `return`; nesting past two levels is extracted
- `DESIGN-SIMPLICITY-7` Branching stays countable: unenumerable paths split into named predicates and functions
- `DESIGN-SIMPLICITY-8` Unused code gets deleted, not kept
- `DESIGN-SIMPLICITY-9` A language interface type with one implementation is a concrete type
- `DESIGN-SIMPLICITY-10` A generic type or function appears with the second concrete type
- `DESIGN-SIMPLICITY-11` No pass-through layer: the caller calls the target
- `DESIGN-SIMPLICITY-12` Name a pattern after the fact: a `switch` before a strategy, a struct literal before a builder. Use a function before a factory, and a map before a registry.
- `DESIGN-SIMPLICITY-13` No defensive code past the boundary: no re-validation, no impossible errors or states
- `DESIGN-SIMPLICITY-14` A language feature or the standard library before a helper, a helper before a dependency
- `DESIGN-SIMPLICITY-15` A container image is pinned by a full version tag, such as `postgres:16.4-alpine`, never a digest, floating tag or none

## Data & Persistence

`DESIGN-DATA-1` Critical: destructive or table-locking migration on a live table without a staged rollout, or unparameterized query input. Major: unbounded query or collection endpoint, N+1 query on a hot or multi-row path, missing index on a foreign key or primary filter column. Major: a schema change that breaks running readers. Minor: any other breach here.

- `DESIGN-DATA-2` Migrations are additive first (expand and contract). Add columns or tables before writing to them, backfill, switch readers, and drop old columns in a later release.
- `DESIGN-DATA-3` DDL on large or live tables avoids long exclusive locks: use concurrent index builds and nullable or defaulted additions without full-table rewrites
- `DESIGN-DATA-4` Every list query and collection read has an explicit bound (limit or cursor pagination); never load an unbounded table into memory
- `DESIGN-DATA-5` Eliminate N+1 queries: fetch related rows in a join or batched query instead of querying inside a loop.
- `DESIGN-DATA-6` Foreign keys, unique constraints, and frequent filter or sort columns have matching indexes; select explicit columns rather than `SELECT *` in evolving schemas
- `DESIGN-DATA-7` Soft deletes preserve uniqueness and query plans. Use filtered unique indexes or archival tables instead of soft deletes on high-churn tables.

## API & Contracts

`DESIGN-API-1` Critical: internal error details, stack traces, or credentials returned in an external response. Major: breaking change to a published contract, mutating endpoint without idempotency where callers retry, or unbounded request body or collection response. Minor: inconsistent error shape or status code.

- `DESIGN-API-2` Mutating endpoints and webhooks that callers can retry accept an idempotency key or natural deduplication key and return the original outcome on replay
- `DESIGN-API-3` Responses use one stable error envelope with machine-readable error codes and never expose raw internal errors or stack traces
- `DESIGN-API-4` Request payloads and collection responses enforce explicit size and page-size limits; reject oversized input at the boundary with `4xx`
- `DESIGN-API-5` Published APIs evolve additively: new fields are optional with defaults, and removals or renames follow a versioned or zero-caller deprecation path
- `DESIGN-API-6` Status codes match semantics (`4xx` for caller errors, `5xx` for server failures, `409`/`412` for conflicts, `429` with `Retry-After` for rate limits)

## Security

`DESIGN-SECURITY-1` Critical: auth bypass, missing ownership check (IDOR), injection, SSRF, path traversal, unsafe deserialization, or hardcoded or logged secret reachable from outside. Major: the same reachable only by an authenticated or internal caller, weak cryptography, or non-constant-time secret comparison. Minor: defense-in-depth hardening gap. A Security breach takes `[security]` and the higher of this band and the review skill's Security row.

- `DESIGN-SECURITY-2` Enforce authentication and object-level authorization (ownership or role check) on every state-changing or tenant-scoped action at the server boundary
- `DESIGN-SECURITY-3` Validate and normalize file paths against a fixed base directory before reading or writing; reject traversal (`..`) and unexpected symlinks
- `DESIGN-SECURITY-4` Block SSRF on user-influenced URLs: allowlist schemes and hosts, resolve DNS before connecting, and reject private, loopback, and link-local ranges
- `DESIGN-SECURITY-5` Never deserialize untrusted data with code-executing formats (`pickle`, unsafe YAML, PHP `unserialize`, Java native serialization)
- `DESIGN-SECURITY-6` Compare secrets, tokens, and signatures in constant time; generate tokens and nonces with a cryptographically secure RNG, never a non-crypto PRNG
- `DESIGN-SECURITY-7` Store passwords with an adaptive hash (`argon2id`, `bcrypt`, `scrypt`) and encrypt sensitive data with authenticated modern primitives (AES-GCM, ChaCha20-Poly1305). Never use MD5 or SHA-1 for password hashes. Never use ECB mode.

## Resilience

`DESIGN-RESILIENCE-1` Critical: retry loop without backoff or bound on a write path that amplifies load or corrupts state. Major: outbound call with no timeout, retrying non-idempotent writes or `4xx` responses, or missing graceful shutdown drain. Minor: any other breach here. A Reliability breach takes the higher of this band and the review skill's Reliability row.

- `DESIGN-RESILIENCE-2` Every outbound network, database, or subprocess call sets an explicit timeout derived from the caller's deadline or context
- `DESIGN-RESILIENCE-3` Retries use a maximum attempt bound, exponential backoff with jitter, and retry only transient failures on idempotent operations — never `4xx` caller errors
- `DESIGN-RESILIENCE-4` Long-running services handle termination signals, stop accepting new work, drain in-flight work under a shutdown deadline, and close resources cleanly
- `DESIGN-RESILIENCE-5` Apply backpressure or shed load when downstream dependencies degrade rather than queueing work without bound

## Observability

`DESIGN-OBSERVABILITY-1` Critical: secrets, tokens, passwords, or regulated PII written to logs, traces, or metric labels. Major: silent failure or dropped work with no log or metric signal, or unbounded high-cardinality metric labels. Minor: unstructured logs or missing correlation context at a service boundary.

- `DESIGN-OBSERVABILITY-2` Emit structured logs (key-value or JSON) with stable event names; never interpolate untrusted input into format strings
- `DESIGN-OBSERVABILITY-3` Redact secrets, authorization headers, credentials, and PII before logging, tracing, or error reporting
- `DESIGN-OBSERVABILITY-4` Propagate request, trace, or job correlation IDs across service, queue, and background-worker boundaries
- `DESIGN-OBSERVABILITY-5` Metric labels use bounded cardinality; never place user IDs, request IDs, or raw URLs in metric labels
- `DESIGN-OBSERVABILITY-6` Record a log event or metric counter whenever work is dropped, rejected by backpressure, dead-lettered, or retried

## Go

`DESIGN-GO-1` Major: a goroutine with no stop or owner, a receiver-closed channel, `init()` or package-level mutable state; Minor: an idiom below the `go.mod` floor. Unchecked `Close` takes the Errors band. A breach that the Concurrency section names takes `[concurrency]` and the higher of the two bands.

`DESIGN-GO-2` Read [Go conventions](<package>/standards/golang.md>) whenever the change touches `.go` files or `go.mod`.

## Python

`DESIGN-PYTHON-1` Major: mutable default argument, bare `except` or swallowed `BaseException`, or subprocess with `shell=True` on untrusted input. Major: unsafe deserialization, blocking input or output on an async event loop, or `assert` for runtime validation. Minor: an idiom below the project's pinned Python version. A breach that the Security or Concurrency section names takes that section's tag and the higher of the two bands.

`DESIGN-PYTHON-2` Read [Python conventions](<package>/standards/python.md>) whenever the change touches `.py` files, `pyproject.toml`, `requirements*.txt`, or `setup.cfg`.

## JVM (Java and Kotlin)

`DESIGN-JVM-1` Major: untrusted native deserialization or permissive Jackson default typing, SQL or JPQL string concatenation, swallowed `InterruptedException` or `CancellationException`, blocking input or output on a reactive event loop or `Dispatchers.Main` or `Dispatchers.Default`, `GlobalScope` or unbounded threads, `!!` on external or nullable input, `@Transactional` across remote calls or self-invocation, or exposed JPA entities in APIs. Minor: an idiom below the project's declared JDK or Kotlin version. A breach that the Security, Concurrency, or Data section names takes that section's tag and the higher of the two bands.

`DESIGN-JVM-2` Read [JVM conventions](<package>/standards/jvm.md>) whenever the change touches `.java`, `.kt`, or `.kts` files, `pom.xml`, or `build.gradle*`.

## Smells

`DESIGN-SMELLS-1` Critical: none. Major: a smell that `DESIGN-SMELLS-2` to `DESIGN-SMELLS-7` names and the diff introduces. Minor: such a smell that precedes the diff and the diff widens. A smell is a judgement call: a documented project standard overrides it, and a rule that a tool enforces is skipped. Current rules own six smells: Mysterious Name is `STYLE-NAMING-1`, Duplicated Code `DESIGN-ARCHITECTURE-13`, Feature Envy `DESIGN-ISOLATION-4`, Shotgun Surgery `DESIGN-ISOLATION-3`, Middle Man `DESIGN-SIMPLICITY-11`, Speculative Generality `DESIGN-ARCHITECTURE-6`. A mapped smell takes the tag and band of the rule that owns it.

- `DESIGN-SMELLS-2` Data Clumps: the same few fields or parameters travel together; bundle them into one type and pass that
- `DESIGN-SMELLS-3` Primitive Obsession: a primitive or string stands in for a domain concept; give the concept its own small type
- `DESIGN-SMELLS-4` Repeated Switches: the same switch or if-cascade on the same type recurs across the change; replace it with polymorphism or one shared map
- `DESIGN-SMELLS-5` Divergent Change: one file or module is edited for several unrelated reasons; split it so each module changes for one reason
- `DESIGN-SMELLS-6` Message Chains: long `a.b().c().d()` navigation the caller must not depend on; hide the walk behind one method on the first object.
- `DESIGN-SMELLS-7` Refused Bequest: a subclass or implementer that ignores most of what it inherits; drop the inheritance and use composition
