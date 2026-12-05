# Code design

`DESIGN-CODE-DESIGN-1` Scope is the lines the change touches; untouched code stays untouched.

`DESIGN-CODE-DESIGN-2` Each section's opening band line is its band; no matching clause is Minor. Style rules belong in code-style.

## Architecture

`DESIGN-ARCHITECTURE-1` Critical: interpolated text reachable from input at a sink; Major: wrong-way dependency, skipped layer, unvalidated boundary input; Minor: bucket package, one-caller abstraction.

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

## Isolation

`DESIGN-ISOLATION-1` Critical: a transaction nested or opened inside a repository on a write path; Major: forced outside change, unowned opened resource, side effect below the edge; Minor: more than four collaborators. A breach that the Concurrency section names takes `[concurrency]` and the higher of the two bands.

- `DESIGN-ISOLATION-2` A module hides its internals behind a narrow contract
- `DESIGN-ISOLATION-3` A change inside a module never forces a change outside it
- `DESIGN-ISOLATION-4` Few collaborators: more than four collaborators is holding work that belongs to whoever owns the data
- `DESIGN-ISOLATION-5` A component owns what it opens: files, connections and goroutines are closed by whoever created them
- `DESIGN-ISOLATION-6` A transaction spans one use case, never inside a repository and never nested
- `DESIGN-ISOLATION-7` Side effects stay at the edges of the system
- `DESIGN-ISOLATION-8` A timeout, budget or margin is derived from the whole unit it bounds

## Concurrency

`DESIGN-CONCURRENCY-1` Critical: a race or lost write that corrupts shared state on a write path (a breach of `DESIGN-CONCURRENCY-2` to `DESIGN-CONCURRENCY-4`, `DESIGN-CONCURRENCY-8` or `DESIGN-CONCURRENCY-10`); Major: such a breach off a write path, a blocking thread mutex held across I/O or an await, an async lock held across an await that it does not serialize, a lock or permit not released on every path, locks taken in different orders, a lock wait with no bound, a distributed lock with no expiry or fencing token, fan-out or a work queue with no bound, a pool whose shutdown does not wait for its workers; Minor: any other breach here. Idempotency of retried and redelivered work is the review skill's `[reliability]` row.

- `DESIGN-CONCURRENCY-2` Race conditions: shared mutable state that concurrent callers reach — threads, goroutines, requests, workers, processes — has one synchronization owner: a lock, an atomic, a channel or the database
- `DESIGN-CONCURRENCY-3` A check-then-act or read-modify-write on shared state is one atomic step: a lock held over both parts, a compare-and-swap, a conditional write or upsert, a unique constraint or a row lock — never a read and a separate write
- `DESIGN-CONCURRENCY-4` Atomic operations cover one value: two values that must change together share one lock, never two atomics; a compare-and-swap loop retries on failure and reads the value again
- `DESIGN-CONCURRENCY-5` Mutex and semaphore: a blocking thread mutex covers memory work only: no I/O, network call, `await` or caller-supplied callback runs while it is held; an async lock spans an `await` only when it serializes that awaited resource
- `DESIGN-CONCURRENCY-6` A lock or semaphore permit is released on every path, errors and panics included: `defer`, `finally`, `with` or `using` directly after the acquire
- `DESIGN-CONCURRENCY-7` Deadlocks: code that holds more than one lock takes them in one fixed order on every path, and a lock wait has a bound — a timeout, a try-lock or a cancelled context; the use case that owns a transaction retries a database deadlock or serialization error a bounded number of times
- `DESIGN-CONCURRENCY-8` Optimistic concurrency: an update carries the version or timestamp it read in its `WHERE` clause or `If-Match` header, checks the affected-row count or the 412 response, and on a conflict retries with a bound or returns a conflict error — it never overwrites in silence
- `DESIGN-CONCURRENCY-9` Pessimistic concurrency: a row lock (`SELECT ... FOR UPDATE`) or a transaction-scoped advisory lock is taken inside the transaction that writes, on the fewest rows; `NOWAIT` or `SKIP LOCKED` where a waiter has other work to do
- `DESIGN-CONCURRENCY-10` Transaction isolation levels: a transaction that reads and then writes from what it read runs at a level that blocks the anomaly it can meet — lost update, write skew, phantom — or locks the rows it read; it does not trust the database default without checking it
- `DESIGN-CONCURRENCY-11` MVCC: a snapshot read does not see writes that commit after the snapshot, so it is stale at write time; a transaction that holds a snapshot calls no service other than its database and waits on no user input
- `DESIGN-CONCURRENCY-12` Distributed locking: the database serializes the work where it can — a row lock, an advisory lock, a unique constraint; a lock across processes or hosts otherwise has an expiry, a holder identity checked on release, and a fencing token that the protected resource checks on each write
- `DESIGN-CONCURRENCY-13` Concurrent fan-out has a bound: a worker pool, a semaphore or a concurrency limit, never one task for each input item
- `DESIGN-CONCURRENCY-14` Thread and worker pools: a pool has a bounded queue and a stated policy for a full queue — block, reject or drop with a metric; on shutdown it stops intake, drains or cancels in-flight work under a deadline, and waits for its workers

## Errors

`DESIGN-ERRORS-1` Critical: an error swallowed on a write or respond path; Major: swallowed or prose-parsed elsewhere, a dependency's error type crossing the module; Minor: context wrapped twice.

- `DESIGN-ERRORS-2` An error is never swallowed — handle it, wrap it, or let it propagate; a bare `Close` on a read-only resource may be discarded
- `DESIGN-ERRORS-3` Wrap with context once, at a boundary; the message names the operation and its input
- `DESIGN-ERRORS-4` An error carries a value the caller can branch on — a type or a sentinel, never prose or a dependency's type
- `DESIGN-ERRORS-5` A pattern that can miss fails naming what it expected at the line it reads

## Simplicity

`DESIGN-SIMPLICITY-1` Major: an unmeasured cache, pool, batch or index on a hot path, an unpinned image, a pass-through layer on a public surface; Minor: any other breach here. A concurrency bound that `DESIGN-CONCURRENCY-13` or `DESIGN-CONCURRENCY-14` requires is not an optimization.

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
- `DESIGN-SIMPLICITY-12` A pattern is named after the fact: a `switch` before a strategy, a struct literal before a builder, a function before a factory, a map before a registry
- `DESIGN-SIMPLICITY-13` No defensive code past the boundary: no re-validation, no impossible errors or states
- `DESIGN-SIMPLICITY-14` A language feature or the standard library before a helper, a helper before a dependency
- `DESIGN-SIMPLICITY-15` A container image is pinned by a full version tag, such as `postgres:16.4-alpine`, never a digest, floating tag or none

## Go

`DESIGN-GO-1` Major: a goroutine with no stop or owner, a receiver-closed channel, `init()` or package-level mutable state; Minor: an idiom below the `go.mod` floor. Unchecked `Close` takes the Errors band. A breach that the Concurrency section names takes `[concurrency]` and the higher of the two bands.

`DESIGN-GO-2` Read [Go conventions](<package>/standards/golang.md>) whenever the change touches `.go` files or `go.mod`.

## Smells

`DESIGN-SMELLS-1` Critical: none; Major: a smell that `DESIGN-SMELLS-2` to `DESIGN-SMELLS-7` names and the diff introduces; Minor: such a smell that exists before the diff and the diff widens. A smell is a judgement call: a documented project standard overrides it, and a rule that a tool enforces is skipped. Existing rules own six smells: Mysterious Name is `STYLE-NAMING-1`, Duplicated Code `DESIGN-ARCHITECTURE-13`, Feature Envy `DESIGN-ISOLATION-4`, Shotgun Surgery `DESIGN-ISOLATION-3`, Middle Man `DESIGN-SIMPLICITY-11`, Speculative Generality `DESIGN-ARCHITECTURE-6`. A mapped smell takes the tag and band of the rule that owns it.

- `DESIGN-SMELLS-2` Data Clumps: the same few fields or parameters travel together; bundle them into one type and pass that
- `DESIGN-SMELLS-3` Primitive Obsession: a primitive or string stands in for a domain concept; give the concept its own small type
- `DESIGN-SMELLS-4` Repeated Switches: the same switch or if-cascade on the same type recurs across the change; replace it with polymorphism or one shared map
- `DESIGN-SMELLS-5` Divergent Change: one file or module is edited for several unrelated reasons; split it so each module changes for one reason
- `DESIGN-SMELLS-6` Message Chains: long `a.b().c().d()` navigation the caller should not depend on; hide the walk behind one method on the first object
- `DESIGN-SMELLS-7` Refused Bequest: a subclass or implementer that ignores most of what it inherits; drop the inheritance and use composition
