# Python

`ruff` (`B`, `S`, `ASYNC`, `DTZ`, `RET`), the formatter, and strict `mypy` or `pyright` own what this file leaves out. Honor the `requires-python` minimum in `pyproject.toml` or the repository's pinned Python version.

## Language & Types

- `PY-TYPES-1` Never use mutable default arguments (`[]`, `{}`, `set()`); default to `None` and initialize inside the function
- `PY-TYPES-2` Annotate public function parameters and return types; use `dataclass`, `TypedDict`, or `Protocol` instead of untyped `dict[str, Any]` at module boundaries
- `PY-TYPES-3` Use `pathlib.Path` over `os.path` string joins, and `is None` / `is not None` for `None` checks
- `PY-TYPES-4` Use `@dataclass(frozen=True)` or `NamedTuple` for immutable value objects; do not mutate attributes on data carriers dynamically
- `PY-TYPES-5` Keep module-level state immutable; pass configuration and collaborators into functions or constructors rather than mutating globals

## Resources & Errors

- `PY-ERRORS-1` Manage files, locks, connections, and temporary directories with `with` or `contextlib.ExitStack` so cleanup runs on every path
- `PY-ERRORS-2` Never write bare `except:` or swallow `BaseException`; catch specific exception types, and re-raise after cleanup when handling `KeyboardInterrupt` or `CancelledError`
- `PY-ERRORS-3` Preserve the original traceback when translating exceptions at a boundary with `raise DomainError(...) from err`
- `PY-ERRORS-4` Never use `assert` for runtime validation, invariants on external input, or security checks (`python -O` strips assertions)

## Security & Subprocesses

- `PY-SECURITY-1` Invoke `subprocess.run` with an argument list (never `shell=True` on untrusted or interpolated input), explicit `timeout`, and `check=True` or explicit return-code handling
- `PY-SECURITY-2` Never pass untrusted data to `eval`, `exec`, `pickle.loads`, or `yaml.load` (use `yaml.safe_load` or JSON)
- `PY-SECURITY-3` Use `secrets` (never `random`) for tokens, keys, and nonces, and `hmac.compare_digest` for constant-time secret comparison

## Concurrency & Async

- `PY-CONCURRENCY-1` Never run blocking input and output or CPU-heavy loops on an `asyncio` event loop. Use async clients or offload with `asyncio.to_thread` or an executor
- `PY-CONCURRENCY-2` Bound concurrent tasks with `asyncio.Semaphore` or `asyncio.TaskGroup`, and cancel and await background tasks on shutdown
- `PY-CONCURRENCY-3` Guard mutable state shared across threads with a `threading.Lock` or `queue.Queue`; never rely on the GIL for multi-step atomicity

## Testing

- `PY-TESTS-1` Isolate filesystem state with `tmp_path` (`pytest`) or `tempfile.TemporaryDirectory` (`unittest`); never write to shared repository paths in tests
- `PY-TESTS-2` Patch collaborators at the import seam where the unit looks them up (`monkeypatch` or `unittest.mock.patch`), never the unit's own logic
- `PY-TESTS-3` Use `@pytest.mark.parametrize` or `unittest.TestCase.subTest` for table-driven cases
