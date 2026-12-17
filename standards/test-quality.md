# Test quality

`TEST-QUALITY-1` Scope is the tests the change touches and the tests the change owes. A green run reported elsewhere does not replace a test that can fail.

`TEST-QUALITY-2` These rules and the review skill's Tests category do not apply to legacy code. Legacy code is a layer that the project's test tooling does not reach: a legacy `lib/` layer, or a project with no test suite. A missing test in such a layer is a reported limitation, never a finding. A test that the change does write or change there still answers to the sections below. Name the exemption in the review's limitations; do not drop it silently.

`TEST-QUALITY-3` Each section's opening band line is its band. A finding that matches no clause of it is Minor. <!-- flow:style-band -->Shape and writing rules are [code style](<package>/standards/code-style.md>)'s Tests section and stay 🔵 Style. Report a construct that breaches both once, under the band here.<!-- /flow:style-band --><!-- flow-alt:style-band -->Shape and writing rules belong to [code style](<package>/standards/code-style.md>)'s Tests section and the `style-reviewer`. Report a construct that breaches both once, here under this document's band.<!-- /flow-alt:style-band -->

## Substance

`TEST-SUBSTANCE-1` Major when a test cannot fail on the behavior it names. Major when it asserts a value that the tested code's own logic produced. Major when it confirms a double's configuration instead of the unit's behavior. Minor when an assertion is weaker than the behavior that the test's name claims.

- `TEST-SUBSTANCE-2` A test asserts the behavior that its name claims, through the public surface that the caller uses. It fails when that behavior breaks. The review reasons statically: it is read-only, and running, reverting or mutating is not its evidence
- `TEST-SUBSTANCE-3` The expected value is independent of the code under test: a literal, a table row, a hand-computed constant. Never use the same logic rerun, a mirror call, or the double's configured return
- `TEST-SUBSTANCE-4` A test of a guard asserts the guarded failure — the error, the rejection, the empty result — not merely that no panic occurred
- `TEST-SUBSTANCE-5` Boundaries are cases, not commentary. Examples: empty and single-element input, the limit and the limit plus one, the smallest and largest accepted value, the exact error boundary
- `TEST-SUBSTANCE-6` A double stands in for a collaborator that the unit does not own. Never double the unit's own logic: a mock of the unit under test tests the mock
- `TEST-SUBSTANCE-7` An assertion lives where the test runs it: an assertion inside a helper the test never calls pins nothing
- `TEST-SUBSTANCE-8` A guard against concurrent callers has a case that runs the callers in parallel and asserts the final state. Run it under the language's race detector where one exists (`go test -race`, ThreadSanitizer). A single-caller test cannot fail on a race
- `TEST-SUBSTANCE-9` A conflict path has a case that forces the conflict. Conflict paths: a stale version, a lock timeout, a deadlock or serialization retry, a full pool queue. That case asserts its outcome: the conflict error, the bounded retry count, the rejection
- `TEST-SUBSTANCE-10` Boundary and serialization tests assert the exact contract (status code, error code, wire shape), not only truthiness or non-empty output
- `TEST-SUBSTANCE-11` Retry, async, and idempotency tests assert both the terminal outcome and the side-effect count (for example, one write on duplicate delivery)
- `TEST-SUBSTANCE-12` When two tests in one suite fail on the same code change, one pins nothing new. Merge it into the other test's table or delete one

## Bug fixes

`TEST-BUG-FIXES-1` Major when a bug fix the change carries has no test that can fail without it.

- `TEST-BUG-FIXES-2` A fix arrives with the test that reproduces the bug: without the fix it fails, with it it passes. The reviewer checks statically that the test reaches the fixed path with the reported input or an equivalent one. The reviewer also checks that the test asserts the corrected outcome
- `TEST-BUG-FIXES-3` A regression test that cannot have failed before the fix pins nothing; it is the same finding as a missing test

## Removed behavior

`TEST-REMOVED-1` Major when the change removes or replaces a behavior and leaves its test behind: inverted into an absence test, narrowed until it passes, or kept with a subject that no longer exists.

- `TEST-REMOVED-2` A test of removed behavior goes with the behavior. The fixtures and helpers that only it reads go with it. Delete them; do not invert the test into an absence test
- `TEST-REMOVED-3` An absence test earns its place only when a live guard in the code enforces the absence — a branch, a filter, a permission check, a flag — and no test in the suite already pins that guard. Before writing one, search the suite for that guard's test and extend its table
- `TEST-REMOVED-4` The review proves a removal mechanically. The diff shows the deletion, a search for the removed symbol, route, label or selector returns no hit in source and tests, and the suite the change leaves behind passes. A removal needs no test of its own

## Isolation

`TEST-ISOLATION-1` Major when a test's outcome depends on timing, ordering or shared mutable state. Examples are a sleep that synchronizes threads and a direct read of the wall clock or of randomness. Other examples are a fixture that an earlier test mutated and a network call that the suite does not own. Minor when the framework's fake-time or injection facility fully owns the same risk.

- `TEST-ISOLATION-2` Each test stands alone: the setup it depends on is its own, and no test leaves state a later test reads
- `TEST-ISOLATION-3` Time, randomness, external input and output arrive injected or stand in through the language's fake-time facility; a bare sleep synchronizes nothing

## Green suite

`TEST-GREEN-SUITE-1` Major when the change leaves behind a test that asserts superseded behavior. Major when it leaves a skip or expected-failure marker without a named cause. Minor when a skipped case names its cause and what restores it.

- `TEST-GREEN-SUITE-2` The suite the change leaves behind passes: a test still asserting the old behavior is a failing test committed as passing
- `TEST-GREEN-SUITE-3` A skip or expected-failure names the reason and the condition that restores it; a bare skip is a hole in the suite
