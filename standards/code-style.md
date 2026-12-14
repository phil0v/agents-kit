# Code style

`STYLE-CODE-STYLE-1` Scope is the lines the change touches; untouched code stays untouched.

`STYLE-CODE-STYLE-2` Every section here is 🔵 Style. A review suggests a concrete correction; the implementation workflow owns edits; bandable rules belong in code-design or the review skill's category table.

<!-- flow:gate-note -->
`STYLE-CODE-STYLE-3` Skip import-formatting or layout findings already enforced by a clean formatter or linter run supplied by the caller.
<!-- /flow:gate-note -->
<!-- flow-alt:gate-note -->
`STYLE-CODE-STYLE-3` The verified gate report of the review workflow's style gate names the mechanically gated families. A reviewer holding a verified gate report skips only the rule coverage that report proves.
<!-- /flow-alt:gate-note -->

## Comments

- `STYLE-COMMENTS-1` No comment by default; only non-obvious runtime behavior at the line it sits on earns one
- `STYLE-COMMENTS-2` Not earned: restating the code, paraphrasing the signature (doc comments included), a guarantee living in other code. Also not earned: a banner, TODO or changelog note, commented-out code, design rationale, a cross-reference
- `STYLE-COMMENTS-3` Earned: translating a stored value into the human one it carries (`// 8 MiB` on `1 << 23`); a constant, limit, default or validation justification is not
- `STYLE-COMMENTS-4` A linter directive (`//nolint`, `# noqa`) is not a comment; its cause is earned when not obvious
- `STYLE-COMMENTS-5` A docblock tag earns its place only where the type system cannot express it — array shapes, generics, thrown types — or a linter demands one
- `STYLE-COMMENTS-6` The Comments rules apply in every file type: Makefile, YAML, Dockerfile, SQL, dotfiles

## Naming

- `STYLE-NAMING-1` A name says what the value means to its caller, not how it is stored or computed
- `STYLE-NAMING-2` Booleans read as assertions, functions as verbs, collections as plurals; no abbreviation the domain does not already use
- `STYLE-NAMING-3` Use one domain term for one concept across layers; do not mix synonyms for the same entity in one codebase
- `STYLE-NAMING-4` Replace non-obvious magic numbers and literal strings with named constants scoped to the module that uses them
- `STYLE-NAMING-5` Do not shadow outer variables, parameters, or language builtins (`id`, `type`, `list`, `err` in nested scopes where the outer value stays needed)

## Tests

- `STYLE-TESTS-1` Go tests are table-driven: `[]struct` cases with `t.Run(tt.name, ...)`
- `STYLE-TESTS-2` A test pins one behavior through the public surface
- `STYLE-TESTS-3` Deterministic: no sleeps, wall clock, network or order dependence — time, randomness, input and output are injected or faked (`testing/synctest`)
- `STYLE-TESTS-4` No logic in a test: a loop or branch deciding the expectation belongs in the table
- `STYLE-TESTS-5` A fake asserts the arguments it receives; one that ignores them pins nothing
- `STYLE-TESTS-6` A test on a prose file (skill, agent, command, stage, reference) pins an invariant, not a quoted clause
- `STYLE-TESTS-7` Parameterize multi-case tests with the stack's native table mechanism (`[]struct` + `t.Run` in Go, `@pytest.mark.parametrize` or `subTest` in Python, `it.each`/`test.each` in TypeScript, `#[DataProvider]` in PHP)
- `STYLE-TESTS-8` Structure each test cleanly into arrange, act, and assert, with one clear trigger for each case. Extract repeated setup into a focused helper rather than a shared mutable fixture
- `STYLE-TESTS-9` Name tests after the scenario and expected outcome, not only the function or method name

## Imports

<!-- flow:imports-gate -->
`STYLE-IMPORTS-1` Standard `goimports` formats standard-library and third-party import blocks; check four-block organization and module separation directly unless local prefixes are configured in the formatter.
<!-- /flow:imports-gate -->
<!-- flow-alt:imports-gate -->
`STYLE-IMPORTS-1` Bare `goimports` in `RULE_FAMILY_COVERAGE` covers only the formatting that separates standard-library imports from third-party imports. `style-reviewer` still checks four-block organization and module separation (`STYLE-IMPORTS-2`) unless local prefixes are configured in `.style-gate.json`.
<!-- /flow-alt:imports-gate -->

- `STYLE-IMPORTS-2` Go imports come in four blank-line-separated blocks, in order: standard library, public third-party, the organization's own private modules, then this module's packages; no repeats
- `STYLE-IMPORTS-3` No unused imports and no wildcard imports (`from x import *`, `import *` where named imports work)
- `STYLE-IMPORTS-4` Group non-Go imports in consistent blank-line-separated blocks — standard library, third-party packages, then local project modules — unless a configured formatter owns import sorting
