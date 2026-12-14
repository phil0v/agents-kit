<!-- flow:header -->
# Agent configuration review

Applies when the diff is agent configuration: `SKILL.md`, subagent definitions, slash-command and prompt markdown, `CLAUDE.md`, `AGENTS.md`. The harness settings that drive them are also in scope: `settings.json` permissions, hooks, model and effort keys.
<!-- /flow:header -->
<!-- flow-alt:header -->
Use when the diff is agent configuration: `SKILL.md`, subagent definitions, slash-command and prompt markdown, `CLAUDE.md`, `AGENTS.md`. The harness settings that drive them are also in scope: `settings.json` permissions, hooks, model and effort keys. Hand off application code to `code-reviewer`, `symfony` or `frontend` by stack. A diff that mixes config with code belongs wholly to the stack skill, these files included.
<!-- /flow-alt:header -->

## Review categories

Run all twelve, at unequal depth: **Failure paths**, **Cross-file coherence** and **Instruction determinism** yield most real findings. The other nine are scans over the changed lines.

- **Harness contract** — keys spelled as sibling definitions spell them (`allowed-tools` against `tools`, placeholder syntax, `CLAUDE.md` against `AGENTS.md`). Flag invented keys, values outside the set sibling definitions use, permission-rule syntax where a plain tool name belongs. Verify a key against the sibling files of the reviewed file's own kind in this repository. Examples: other `SKILL.md` files for a skill, `agents/` for a subagent definition, `commands/` for a command. A key absent from sibling files needs verification against the target harness schema; sibling absence alone does not prove an invented key.
- **Cross-file coherence** — a rule restated and now divergent. Other patterns: a deferral to a step number that shifted, or two files claiming one default with opposite values. A hand-off to a mode, flag or step that no longer exists also counts. Confirm both sides against real lines using the [review protocol](<package>/standards/review-protocol.md>).
- **Instruction determinism** — anything that lets an agent behave differently on identical input. Examples: a threshold like "a handful"; two clauses that cannot both hold; a precondition nothing guarantees; a branch with no defined outcome. Ask of each rule what happens when its condition fails. Check that the file writes that outcome down.
- **Failure paths** — the branch never written. Examples: a subagent that errors, returns empty, or asks a question instead of returning a verdict. A gate that omits the failure the step above it produces. A retry that carries none of the output needed to do better. An agent asked to do what its own contract forbids.
- **Routing and triggers** — a `description` saying when the file fires as well as what it does; overlapping triggers with no tiebreak. Also a missing hand-off to the more specific definition, or a skill routed into an agent lacking the tools its procedure needs.
- **Capability assumptions** — silent runtime dependencies. Examples: a subagent that does not receive the user instruction file; definitions not pinned at startup. Also a declared tool that is not granted, or a path missing on another machine. Test the dependency, or mark the finding as resting on it. Assert what a test shows.
- **Tool grants** — a list broader than the job; a read-only contract enforced by prose over a granted shell. Also hooks that auto-approve more than they describe, or instructions to bypass permissions, commit unasked, force-push, or edit outside the working directory.
- **Prompt-embedded shell** — destructive, unquoted, interactive or hang-prone commands; prose misreading a command's output (`git diff` hides staged and untracked alike). Also missing timeouts, or hardcoded paths, tokens or machine-specific values.
- **Context cost** — a rule duplicated across files that will drift; prose restating the next line; a whole-file read where a targeted search suffices. Also a large block inlined that could load on demand. One exception: a rule a file states as the contract other files read. An always-loaded `CLAUDE.md` or `AGENTS.md` section that sibling files point at is that one statement, and it stays where it is.
- **Positive phrasing** — a rule worded as a prohibition (`never`, `do not`, `don't`, `NOT`, `no X`) in an instruction the reviewed file gives its agent. The positive form of the rule carries the same meaning in the same space; the finding quotes the line and offers the positive rewrite. A prohibition stays where the positive form runs longer or vaguer. Examples: a hard safety line (destroy, leak, bypass), or a negation inside a condition or output contract (`no material issues`).
- **Enforcement** — a rule the diff states in prose that a script or hook in this repository could enforce mechanically. Also a test on a prose file that pins a quoted clause or sentence, not one of the invariants [code style](<package>/standards/code-style.md>) Tests allows. The finding names the script, hook, or invariant test, and carries the tag `[enforcement]`.
- **Prose quality** — prose in a skill, instruction file or doc that breaks an ASD-STE100 rule. The script `tools/ste100.py` enforces it: it scans the skills, instruction files, standards, role definitions and docs prose in this repository, and skips generated trees. The finding names the rule and quotes the rewrite the checker prints for token and spelling findings.

## Bands

- **Harness contract** — Major when a key or value violates the target harness contract; Minor when a supported spelling varies among sibling definitions without changing behavior.
- **Cross-file coherence** — Major when a contradiction or dead reference sits on a real path; Minor when a restatement has not yet diverged.
- **Instruction determinism** — Major when two clauses cannot both hold on a real input; Minor when a threshold is uncounted.
- **Failure paths** — Critical when a path destroys work, leaks a secret, bypasses a gate or commits unreviewed. Major when a branch is missing on a real path.
- **Routing and triggers** — Major when triggers overlap with no tiebreak; Minor when a description falls short of its trigger.
- **Capability assumptions** — Major when a silent dependency sits on a real path.
- **Tool grants** — Major when a grant is broader than the job and includes a shell or a write. Minor when it is narrower than the job.
- **Prompt-embedded shell** — Critical when a command is destructive or unquoted on a real path; Major when it is hang-prone, interactive or without a timeout.
- **Context cost** — Minor.
- **Positive phrasing** — Minor.
- **Enforcement** — Major when a rule a script or hook could enforce mechanically is left to prose. Minor when a test on a prose file pins a quoted clause that breaks on a rewording.
- **Prose quality** — Minor.

## Comments

<!-- flow:comments -->
Comment noise in agent configuration files is 🟡 Minor (tagged `[comments]`), judged against the `## Comments` section of the [review protocol](<package>/standards/review-protocol.md>). When the calling workflow separates the style pass from correctness review, leave comments and [code style](<package>/standards/code-style.md>) to that pass.
<!-- /flow:comments -->
<!-- flow-alt:comments -->
Comment, naming, test-shape, and import findings belong to [code style](<package>/standards/code-style.md>) and the `style-reviewer`, never raised here.
<!-- /flow-alt:comments -->

## Scope guardrails

Scope and cutoffs follow the [review protocol](<package>/standards/review-protocol.md>).

- Skip generated caches, vendored plugin copies, `node_modules/`, and lockfiles. Authored plugin manifests and marketplace catalogs are source when they are in the requested scope.

## Execution

<!-- flow:scope -->Follow the [review protocol](<package>/standards/review-protocol.md>) for scope, repository state, read-only execution, evidence, acceptance, and result coverage.<!-- /flow:scope -->

**Step 1 — Map the change**

2–3 sentences: which definitions changed, what that alters at run time, risk level (low / medium / high). Name the files it only references.

**Step 2 — Verify in context**

Issue every independent read, grep and glob in one call.

- Changed files: inspect every assigned diff hunk and read scoped untracked files whole. Read surrounding lines (or the whole changed file) if the diff context alone does not settle a claim.
- Referenced but unchanged: grep for the clause you are checking, opening the file only where the grep's context does not settle a claim.
- Shell and scripts in the diff: inspect commands and repository scripts statically against the files they read or invoke. Do not execute scripts or commands sourced from the diff under review.

Stop reading once every finding you intend to write has a line you can cite. A finding stands on a line you can cite; a contradiction stands on both sides read. Drop what falls short, silently.

**Step 3 — Numbered findings**

Number only what is actionable and has real impact.

Severity is the `## Bands` entry of the finding's category. A finding that matches no band of its category is Minor; a wording nit is 🟢 Trivial and omitted.

**Rules:**
- Open with a verdict line — `1 Critical, 3 Major, 2 Minor` — then the findings.
- Number, cite, and close findings following the `## Findings format` section of the [review protocol](<package>/standards/review-protocol.md>).

## Conventions

- Frontmatter keys spelled as sibling definitions spell them (`allowed-tools` against `tools`, placeholder syntax). Check an uncertain key against the target harness schema; sibling absence alone is not proof.
- State a rule once; a rule restated elsewhere drifts — cross-reference it instead of duplicating.
- Thresholds are counts ("a handful" becomes a number), clauses can all hold at once, and each rule states what happens when its condition fails.
- Every failure path is written: what an agent does when it errors, returns empty, or cannot decide.
- `description` says when the file fires as well as what it does; overlapping triggers get a tiebreak or a hand-off to the more specific definition.
- Tool grants match the job; a read-only contract is enforced by the tools granted.
- Shell embedded in a prompt is quoted, non-interactive, carries a timeout, and takes paths, tokens and machine-specific values as variables or arguments.
- A targeted search replaces a whole-file read where it answers the same question.
- A rule a script or hook could enforce mechanically lives in that script. A test on a prose file pins one of the invariants [code style](<package>/standards/code-style.md>) Tests names, not a quoted clause.
- Rules state the action to take; a prohibition remains where the positive form runs longer or vaguer.
- Prose follows ASD-STE100: sentence length is not limited. Replace `don't` with `do not`, `may` or `might` with `can`, and `should` with `must`. Replace `via` with `through`, `per` with `for each` or `according to`, and `vs` or `versus` with `compared with`. Use US spelling, active voice in procedures, and one word for one meaning. Write a slash pair as one word or a conjunction. Write a condition as an explicit `if` clause, and `-ing` chains as separate verbs.
