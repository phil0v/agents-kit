# Go

`gofmt`, `go vet`, `go test -race`, and `golangci-lint` (`errcheck`, `bodyclose`, `noctx`, `exhaustive`, `nilerr`) own what this section leaves out.

## Language & Types

- `GO-TYPES-1` The `go` line in `go.mod` is the real minimum. Use each API this section names where that line allows it; if not, use its older form.
  - `for i := range n` (1.22)
  - `min`, `max`, `clear` (1.21), `slices`, `maps` (1.21) and `iter` (1.23), not hand-written loops
  - `cmp.Or` (1.22) for defaults
  - `errors.AsType` (1.26), not `errors.As`
  - `sync.WaitGroup.Go` (1.25), not `Add`/`Done`
  - `sync.OnceValue` or `sync.OnceValues` (1.21), not a `sync.Once` that stores a result
  - `json:",omitzero"` (1.24) instead of pointer fields where absent and zero need not differ
  - `testing/synctest` (1.25)
  - the `tool` directive (1.24)
  - `any`, not `interface{}`
- `GO-TYPES-2` No `init()` and no package-level mutable state: a package exposes constructors, and the caller passes in what they build
- `GO-TYPES-3` Zero values are usable: a type that is unsafe until constructed stays unexported, and a mutex sits unexported directly above the fields it guards
- `GO-TYPES-4` Receivers are one kind for each type — all pointer or all value — and struct literals name their fields
- `GO-TYPES-5` Tools the module builds with are `tool` directives in `go.mod`, not a `tools.go`

## Context & Errors

- `GO-ERRORS-1` `context.Context` is the first parameter, named `ctx`, never a struct field; below the boundary nothing creates its own `context.Background()` except a shutdown deadline
- `GO-ERRORS-2` `panic` is for a programmer error in `main` or a test; a library returns an error
- `GO-ERRORS-3` Match an error with `errors.Is` or `errors.As` — `AsType` under `GO-TYPES-1`'s gate — against an `ErrX` sentinel or an `*XError` type
- `GO-ERRORS-4` Check the `Close` error on something written to, except the reader exception that code-design's Errors section states

## Concurrency

- `GO-CONCURRENCY-1` A goroutine has a way to stop: the `ctx` it takes or a channel its owner closes. Its owner waits for it with `WaitGroup.Go` or `errgroup` before it returns. `time.Sleep` synchronizes nothing outside a `testing/synctest` bubble
- `GO-CONCURRENCY-2` The sender closes a channel, and a `select` that waits also waits on `ctx.Done()`
- `GO-CONCURRENCY-3` A counter or flag is a `sync/atomic` type such as `atomic.Int64` if two goroutines share it and it changes independently of any other state. Lazy setup that yields a value runs once through `sync.OnceValue` or `sync.OnceValues`, never a nil check
- `GO-CONCURRENCY-4` A critical section is a function whose body opens with `mu.Lock()` or `mu.RLock()` and the matching deferred unlock. A fan-out limit is `errgroup.Group.SetLimit` or a fixed set of workers that read one channel. A weighted limit is `golang.org/x/sync/semaphore`

## HTTP & Service Structure

- `GO-HTTP-1` `main` calls `run(ctx, args, getenv, stdin, stdout, stderr) error` and exits non-zero on error. `run` holds `signal.NotifyContext` and returns the error of what it runs. A service shuts its `http.Server`, `ReadHeaderTimeout` set, down on `ctx.Done()` with a deadline. A CLI or worker returns when `ctx` is done or its work ends
- `GO-HTTP-2` `NewServer(deps...) http.Handler` builds the stdlib `ServeMux`, calls `addRoutes` and wraps the global middleware. `routes.go` holds every route as one `mux.Handle("METHOD /path/{param}", ...)` line. `r.PathValue` reads the parameter. `r.Pattern` labels the route: after `next.ServeHTTP` in global middleware, and anywhere in route code
- `GO-HTTP-3` A handler is a maker func `handleX(deps) http.Handler` that closes over exactly what it uses. Its request and response types sit inside it. No server struct with handler methods, and no `http.HandlerFunc` in the signature. Middleware is `func(http.Handler) http.Handler`. A constructor returns the middleware if it needs dependencies. Apply it for each route in `routes.go` if it is not global
- `GO-HTTP-4` JSON crosses the wire through one `encode` and `decode` pair. A request validates itself with `Valid(ctx) map[string]string` before the handler touches it. Write the status only after the code knows the body encodes. An error reaches the client through one mapping to status and body, never `err.Error()`. Logging goes through an injected `*slog.Logger`, never `log.Printf`

## Testing

- `GO-TESTS-1` A test of an HTTP service calls `run` or `NewServer` and speaks HTTP through `httptest`, never the handler func directly. It uses `t.Context()` and `t.TempDir()`. Where time is involved, `testing/synctest` (from 1.25) supplies the injected clock that code-style's Tests section asks for.
