# agents-kit

Installable agent-plugin packages: a delegation workflow (`code-flow`), code
review standards (`code-quality`), local Git safety hooks (`local-guards`), a
local usage recorder (`usage-metrics`), Antigravity native subagent forms
(`agy-agents`), plus four standalone skills, `research`, `diagnose-bug`,
`retro`, and `review-fix`.
The `phil0v` marketplace lists the four client packages in
[`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json) for Claude
Code and Codex; Antigravity installs `agy-agents` from a clone.

## Packages

| Package | Description |
|---|---|
| [`code-flow`](plugins/code-flow) | Coordinate implementation, independent close-out review, and OpenSpec change workflows with bundled agent resources and local edit checks |
| [`code-quality`](plugins/code-quality) | Portable code standards and focused backend, frontend, Symfony, and agent-configuration review |
| [`local-guards`](plugins/local-guards) | Local Git push protection and branch backups |
| [`usage-metrics`](plugins/usage-metrics) | Local usage recorder and report for plugin and workflow events |
| [`agy-agents`](plugins/agy-agents) | Antigravity native subagent forms for the `code-flow` workflow roles |

## Skills

Each package ships its skills in its `skills/` directory. Four standalone
skills ship in the root `skills/` directory. Every skill is a folder with a
`SKILL.md` that states its arguments (`argument-hint`), required steps, and
stop conditions.

| Skill | Package | Purpose |
|---|---|---|
| [`design-new`](plugins/code-flow/skills/design-new/SKILL.md) | `code-flow` | Create and independently review a feature design |
| [`plan-new`](plugins/code-flow/skills/plan-new/SKILL.md) | `code-flow` | Create and independently review an implementation plan |
| [`plan-do`](plugins/code-flow/skills/plan-do/SKILL.md) | `code-flow` | Execute a reviewed plan from durable state and close out through `wrap-up` |
| [`plan-revise`](plugins/code-flow/skills/plan-revise/SKILL.md) | `code-flow` | Amend remaining work in an accepted plan |
| [`spec-new`](plugins/code-flow/skills/spec-new/SKILL.md) | `code-flow` | Create one OpenSpec change; planning artifacts only |
| [`spec-flow`](plugins/code-flow/skills/spec-flow/SKILL.md) | `code-flow` | Implement one OpenSpec change, verify it, review it, and commit it |
| [`spec-list`](plugins/code-flow/skills/spec-list/SKILL.md) | `code-flow` | List active OpenSpec changes; set change metadata |
| [`spec-batch`](plugins/code-flow/skills/spec-batch/SKILL.md) | `code-flow` | Run several named OpenSpec changes through `spec-flow` |
| [`wrap-up`](plugins/code-flow/skills/wrap-up/SKILL.md) | `code-flow` | Finish a change with one combined review round and an authorized commit |
| [`project-rules`](plugins/code-flow/skills/project-rules/SKILL.md) | `code-flow` | Install or refresh repository-local project rules |
| [`architecture-survey`](plugins/code-flow/skills/architecture-survey/SKILL.md) | `code-flow` | Survey the architecture and write a ranked report of refactoring candidates |
| [`code-reviewer`](plugins/code-quality/skills/code-reviewer/SKILL.md) | `code-quality` | Severity-banded code review for backend, frontend, Symfony, agent configuration, and security |
| [`setup`](plugins/local-guards/skills/setup/SKILL.md) | `local-guards` | Check dependencies and duplicate local hooks before you enable `local-guards` |
| [`metrics-report`](plugins/usage-metrics/skills/metrics-report/SKILL.md) | `usage-metrics` | Analyze the local usage log: invocations, durations, review rounds, dispatches |
| [`retro`](skills/retro/SKILL.md) | standalone | Analyze a session for improvements to skills and workflows |
| [`review-fix`](skills/review-fix/SKILL.md) | standalone | Run a read-only review with `code-reviewer`, fix every finding, and re-review the fix diff |
| [`diagnose-bug`](skills/diagnose-bug/SKILL.md) | standalone | Find the cause of a bug from a failing feedback loop and fix it with a regression test |
| [`research`](skills/research/SKILL.md) | standalone | Research a question from primary sources and write one cited Markdown file |

## Installation

Requirements: `git`, `bash`, `jq`, `python3` (3.9+), and the CLI of your
client. Clone the repository to any directory:

```sh
git clone https://github.com/phil0v/agents-kit.git
```

Run every command below from the clone root; paths are relative to it.
`AGENTS_HOME` and the usage-log path are in
[`docs/install.md`](docs/install.md#local-clone).

### Through an agent prompt

Paste this prompt into any agent that runs shell commands. The install
commands per client are in [`docs/install.md`](docs/install.md); the client
notes below still apply: hook trust and confirmation prompts, and the
[skills directory](#skills-directory) links.

```text
Install the agents-kit packages for the client you are. Fetch
https://raw.githubusercontent.com/phil0v/agents-kit/master/docs/install.md,
follow the install commands for your client, verify with your client's list
command, and show the output.
```

### Claude Code

```sh
claude plugin marketplace add phil0v/agents-kit
claude plugin install code-quality@phil0v
claude plugin install code-flow@phil0v
claude plugin install local-guards@phil0v
claude plugin install usage-metrics@phil0v
```

Confirm the guard hooks through `/hooks`.

### Codex

Add the marketplace from GitHub:

```sh
codex plugin marketplace add phil0v/agents-kit
```

Install the packages. Codex asks for hook trust on the first `code-flow` and
`local-guards` use. See the [Codex section](docs/install.md#codex) for the local
clone and the package contents.

```sh
codex plugin add code-quality@phil0v
codex plugin add code-flow@phil0v
codex plugin add local-guards@phil0v
codex plugin add usage-metrics@phil0v
```

### Pi

Install the dependency first, then the repository as one package:

```sh
pi install npm:pi-subagents
pi install git:github.com/phil0v/agents-kit
```

The [Pi section](docs/install.md#pi) holds the Node.js requirement, the clone
variant, and the rule against linking the same skills twice.

### Antigravity

Install `agy-agents` together with `code-flow`: Antigravity discovers its agent
forms through the package's `agents/` folder. The
[Antigravity section](docs/install.md#antigravity) holds the copy behavior of
`agy plugin install`, the rerun after `git pull`, and live registration.

```sh
agy plugin install ./plugins/code-quality
agy plugin install ./plugins/code-flow
agy plugin install ./plugins/agy-agents
agy plugin install ./plugins/local-guards
agy plugin install ./plugins/usage-metrics
```

### Skills directory

Pi, Delta, and the Codex USER scope read `~/.agents/skills/`. This repository
does not write to that directory. From the clone root, link each skill that your
client needs into it, for example a package skill and a standalone skill:

```sh
mkdir -p ~/.agents/skills
ln -sfn "$PWD/plugins/code-flow/skills/plan-do" ~/.agents/skills/plan-do
ln -sfn "$PWD/skills/retro" ~/.agents/skills/retro
```

### Other Agent Plugins clients

See the [Other Agent Plugins clients](docs/install.md#other-agent-plugins-clients)
section of `docs/install.md`.

Per-harness capability boundaries, [update](docs/install.md#update), and
[uninstall](docs/install.md#uninstall) steps are in
[`docs/install.md`](docs/install.md#workflow-installation-boundaries).

## Repository layout

| Path | Contents |
|---|---|
| [`plugins/`](plugins) | The four marketplace packages plus `agy-agents` |
| [`roles/`](roles) | Canonical role definitions; `make sync` generates every harness form from them |
| [`standards/`](standards) | Canonical review standards; `make sync` generates the `code-flow` and `code-quality` copies from them |
| [`tools/`](tools) | The generators behind `make sync`: `sync-agents.py` and `sync-standards.py` |
| [`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json) | Marketplace manifest for Claude Code and Codex |
| [`skills/`](skills) | The standalone `research`, `diagnose-bug`, `retro`, and `review-fix` skills |
| [`docs/install.md`](docs/install.md) | Installation runbook: capability boundaries, update, and uninstall steps |
| [`plans/`](plans) | Implementation plans, with `backlog/` and `archive/` |
| [`tests/`](tests) | Marketplace and package packaging, standards sync and parity, agent-form, and documentation-link tests |
| [`Makefile`](Makefile) | Verification entry points: `make test`, `make check` |
| [`AGENTS.md`](AGENTS.md) | Repository instructions for coding agents |
| [`LICENSE`](LICENSE) | MIT license |
| [`package.json`](package.json) | Pi package: the whole repository installs as one package |

## Usage

- **Skills** run inside your agent. Select one by name and pass arguments per
  its `argument-hint`, for example `/metrics-report` or
  `/plan-do plans/example.md --no-commit`. A typical change runs
  `plan-new` → `plan-do` → `wrap-up`,
  `design-new` → `plan-new` → `plan-do` → `wrap-up` for a change that starts
  from a design, or `spec-new` → `spec-flow` in OpenSpec repositories.
- **Guards** run as hooks with no invocation: `git push` is blocked, branch
  rewrites write a `refs/backup/<branch>-<timestamp>` ref first, JSON and
  TOML config writes are syntax-checked, and formatters and linters run
  after edits.
- **Usage metrics** record one JSON line per hook run and script invocation
  to `$AGENTS_HOME/metrics/usage.jsonl`.
  Records stay on the machine and carry metadata only. Disable with
  `AGENTS_METRICS=off`. Read the report:

  ```sh
  python3 ./plugins/usage-metrics/scripts/metrics-report.py
  ```

  The `metrics-report` skill runs this report and reads its output.
- **Tests** run per affected root:

  ```sh
  make test-root
  make test-package PACKAGE=code-flow
  ```

  `make test` runs every suite. `make check` adds ruff, the manifest and link
  checks, the agent-form sync check, and `claude plugin validate` when the CLI
  is installed. `make help` lists every target. Install the test dependencies
  once with `python3 -m pip install -r requirements.txt`.

## License

[MIT](LICENSE)
