# Installation

The GitHub repository `phil0v/agents-kit` hosts the `phil0v` marketplace with
the four packages: `code-quality`, `code-flow`, `local-guards`, and
`usage-metrics`. The `agy-agents` package carries the Antigravity agent
forms for `code-flow`; Antigravity installs it from a clone. Claude Code, Codex,
and Pi install from GitHub without a clone.
Antigravity, Empryo, Delta, and the `~/.agents/skills/` readers need a local
clone. Workflow execution also requires the harness capabilities below.

Prerequisites are `git`, `bash`, and `python3` (3.9+). The config-file
syntax checks of the `code-flow` edit checks run on every supported Python
interpreter.
Supported clients are `codex`, `claude`, `pi` (Node.js 22.19+ for Pi), `agy`
(Antigravity CLI), `empryo`, and the Delta desktop app. From the clone root,
install the Python test dependencies once on each machine:

```sh
python3 -m pip install -r requirements.txt
```

## Install

### Quick setup and diagnostics

From the clone root, run diagnostics first with
[`tools/agents-kit.py`](../tools/agents-kit.py) `doctor` (or `make doctor`):

```sh
python3 tools/agents-kit.py doctor
```

It checks `python3` (3.9+), `git`, `bash`, optional tools (`ruff`,
`shellcheck`, `node`), installed harness CLIs, generated-file sync state
(`sync-agents.py`, `sync-standards.py`, `sync-hooks.py`, `sync-manifests.py`),
skill symlinks, and `$AGENTS_HOME/guards.toml`.

Preview or run the automated installer for detected clients (`claude`, `codex`,
`pi`, `agy`) and standalone skill symlinks (`$AGENTS_HOME/skills`, or
`~/.agents/skills` when `AGENTS_HOME` is unset):

```sh
python3 tools/agents-kit.py install --dry-run
python3 tools/agents-kit.py install
```

Both `doctor` and `install` default `--skills-dir` to `$AGENTS_HOME/skills`
(`~/.agents/skills` when `AGENTS_HOME` is unset). If you set `AGENTS_HOME` to
the clone path, pass `--skills-dir ~/.agents/skills` so `doctor` inspects your
user skills directory and `install` does not link `<clone>/skills` onto itself.

If `pi` is on `PATH`, do not use `--client auto`. It installs the Pi root
package and also creates standalone skill links, which loads duplicate skills
in Pi. Run `python3 tools/agents-kit.py install --client pi` (or
`--client skills` if you use only standalone links) instead.

Pass `--client <auto|claude|codex|pi|agy|gigacode|skills>`, `--home <path>`, or
`--skills-dir <path>` to target one client or directory, and `--json` for
machine-readable output. Use the manual client sections below if you want
individual commands or custom registration.

### From GitHub

Claude Code and Codex add the marketplace from the GitHub repository, and Pi
installs the repository as one package. The install commands are in their
sections below.

Install `usage-metrics` together with `local-guards` and `code-flow`: their
copies find the recorder in the same plugin cache. Without it, recorder lookup
needs `AGENTS_HOME`; see [Usage metrics](#usage-metrics).

### Local clone

Antigravity, Empryo, Delta, and the `~/.agents/skills/` readers read package
files from disk and install only from a local clone. Clone the repository to any
directory:

```sh
git clone https://github.com/phil0v/agents-kit.git
```

Run every command below from the clone root; paths are relative to it. Set
`AGENTS_HOME` to the clone path. The hooks and scripts read it to locate the
recorder in `$AGENTS_HOME/plugins/usage-metrics/` (default `~/.agents`). Daily
usage logs (`usage-YYYY-MM-DD.jsonl`) go to `~/.cache/agents-kit/metrics/`
(override with `AGENTS_METRICS_DIR`).

#### Harnesses that read `~/.agents/skills/`

Codex USER scope, Pi, Delta, and GigaCode CLI read `~/.agents/skills/`; the package skills
need no plugin installation there. Skip these links for Pi if you installed the
repository as its Pi package. Pi scans that directory at startup as an Agent
Skills path and would load two copies. A copy of an individual workflow
directory omits sibling skills, roles, references, and scripts, so keep the
complete clone. Link these skills into `~/.agents/skills/` to expose them to
these readers. They are the standalone `research`, `diagnose-bug`, `retro`,
and `review-fix` skills, the `code-flow` workflow skills, the `code-quality`
review skills, and the `usage-metrics` report skill:

```sh
mkdir -p ~/.agents/skills
for dir in skills plugins/code-flow/skills plugins/code-quality/skills \
           plugins/local-guards/skills plugins/usage-metrics/skills; do
  for skill in "$dir"/*/; do
    ln -sfn "$PWD/${skill%/}" ~/.agents/skills/"$(basename "$skill")"
  done
done
```

Each client still requires compatible discovery, resource access, and
independent-agent capabilities for delegated workflows. Filesystem exposure
alone does not prove support for workflow execution.

### Codex

```sh
codex plugin marketplace add phil0v/agents-kit
codex plugin add code-quality@phil0v
codex plugin add code-flow@phil0v
codex plugin add local-guards@phil0v
codex plugin add usage-metrics@phil0v
```

`codex plugin marketplace list` shows if the `phil0v` marketplace is
registered; the `add` command is safe to run again. With a local clone, add its
path instead: `codex plugin marketplace add .`. Codex reads
`.claude-plugin/marketplace.json` from either source. Codex asks for hook trust
on the first `code-flow` and `local-guards` use.
`usage-metrics` adds no hooks of its own. Install it as well. The hooks in the
Codex cache find the recorder in the sibling `usage-metrics` copy of the cache.

Codex scans `$HOME/.agents/skills/` as its USER scope and follows symlinked
skill directories. The `code-flow` workflow skills load globally from
`~/.agents/skills/` through the links above. In `code-flow`,
`.codex-plugin/plugin.json` registers `hooks/codex.json` (edit checks on
`apply_patch`), and root `plugin.json` stays absent so Codex loads
`.codex-plugin/plugin.json`. The `code-quality` plugin serves its `code-reviewer` skill
from the Codex cache; the package has no Codex hooks or agent forms. The
`code-flow` roles remain available through `~/.agents/skills/`. Workflows
dispatch them as resources from the package root
(`roles/*.toml` through
the skills' `references/dispatch.md`), never as plugin-registered native
agents.

### Claude Code

```sh
claude plugin marketplace add phil0v/agents-kit
claude plugin install code-quality@phil0v
claude plugin install code-flow@phil0v
claude plugin install local-guards@phil0v
claude plugin install usage-metrics@phil0v
```

With a local clone, add its path as the marketplace instead:
`claude plugin marketplace add .`. Use one marketplace source.

Verify the guard hooks through `/hooks` in a session. Claude Code receives the
package skills through the plugins, so the package skills need no symlinks.
The standalone `research`, `diagnose-bug`, `retro`, and `review-fix` skills
belong to no plugin: link them from the clone root:

```sh
mkdir -p ~/.claude/skills
ln -sfn "$PWD/skills/research" ~/.claude/skills/research
ln -sfn "$PWD/skills/diagnose-bug" ~/.claude/skills/diagnose-bug
ln -sfn "$PWD/skills/retro" ~/.claude/skills/retro
ln -sfn "$PWD/skills/review-fix" ~/.claude/skills/review-fix
```

### Pi

Pi requires Node.js 22.19+. Pi does not resolve the dependencies of a Git or
local source. Install the dependency first, then the repository as one package:

```sh
pi install npm:pi-subagents
pi install git:github.com/phil0v/agents-kit
```

With a local clone, install its root instead: `pi install .`. The root
`package.json` lists the skills of all four packages and the standalone skills,
the `code-flow` roles, and the `local-guards` hooks extension. To install one
package alone, use its path: `pi install ./plugins/code-flow` or
`pi install ./plugins/local-guards`.

Do not also link the same skills into `~/.agents/skills/`; see
[Harnesses that read `~/.agents/skills/`](#harnesses-that-read-agentsskills).
Run
`/reload` to refresh a running session. The legacy `skills`
list in `~/.pi/agent/settings.json` from the pre-package `wire.sh` flow points
into the same tree. You can remove that legacy list.

Shipped `pi` forms omit `model` (`runtime-default` in
`plugins/code-flow/harnesses/mapping.json`), so each Pi instance configures its
provider and model mapping. A role with no override uses
`subagents.defaultModel`, the instance-wide default. Only when that key is not
set does the role inherit the active session model. Two runtime paths set or switch model providers without regenerating
the plugin or its forms. Native roles configure or switch models through the
`pi-subagents` user or project settings layer, which overrides form frontmatter
at runtime. Project settings override user settings. The
`/run <role>[model=<provider>/<model-id>:<level>]` override applies to one
invocation and has the highest priority. Place these keys under `subagents`:

```json
{
  "subagents": {
    "defaultThinking": "high",
    "defaultModel": "<provider>/<model-id>",
    "agentOverrides": {
      "worker": {"model": "<provider>/<model-id>", "thinking": "high"},
      "tool-runner": {"model": "<provider>/<cheap-model-id>"},
      "style-reviewer": {"model": "<provider>/<cheap-model-id>"}
    },
    "agentOverridesByProvider": {
      "<other-provider>": {
        "reviewer": {"model": "<other-provider>/<model-id>"}
      }
    }
  }
}
```

The `tool-runner` and `style-reviewer` entries give the mechanical roles a
cheaper model. The shipped forms do not pin one.
`agentOverridesByProvider` applies by the active parent-session provider. In
this example, `reviewer` uses `<other-provider>/<model-id>` only when the parent
session runs on `<other-provider>`.
Provider ids resolve against pi's provider registry, which combines the built-in
catalog and custom providers.
See [docs/examples/pi-settings.example.json](examples/pi-settings.example.json)
for a complete example that configures all seven roles.

Workflow routing switches through the optional `provider` and `providers` keys
in `plugins/code-flow/harnesses/mapping.json` to select the model of each role
at dispatch time. The `--provider <id>` flag on
`plugins/code-flow/scripts/role-profile.py` overrides the provider for one
resolution and is never saved. Only the `antigravity` entry of the committed
mapping declares the `provider` and `providers` keys. Operators supply tables that contain subscription-specific model ids. See
`plugins/code-flow/references/dispatch.md` for selection and fallback rules.

### Antigravity

Antigravity (`agy` 1.5.14+) loads `code-quality`, `code-flow`,
`agy-agents`, `local-guards`, and `usage-metrics`
as copied installations or directly from the clone through
JSON configuration.

#### Copied plugin installation

`agy plugin install` takes a directory only. Install all five packages from the
clone:

```sh
agy plugin install ./plugins/code-quality
agy plugin install ./plugins/code-flow
agy plugin install ./plugins/agy-agents
agy plugin install ./plugins/local-guards
agy plugin install ./plugins/usage-metrics
```

`agy plugin install` copies each plugin into `~/.gemini/config/plugins/<name>/`.
After `git pull`, run those five `agy plugin install` commands
again to update the copied plugins. `code-flow` ships its edit checks in root
`plugins/code-flow/hooks.json` under the `code-flow` key. For the manifest that
each harness reads, see
[Other Agent Plugins clients](#other-agent-plugins-clients).
The `agy-agents` package carries the seven agent forms; Antigravity discovers
them through the package's `agents/` folder. `usage-metrics` adds no agents or
hooks of its own. Install it to keep the recorder adjacent to the installed
`local-guards` and `code-flow` copies. Antigravity discovers its
`metrics-report` skill directly from the installed `usage-metrics` plugin.

#### Live registration through `plugins.json` and `skills.json`

To load plugins directly from the clone without reinstalling after `git pull`,
register the clone's `plugins/` directory in `~/.gemini/config/plugins.json`.
Antigravity
scans each `entries` directory one level deep:

```json
{
  "entries": [
    { "path": "<clone-path>/plugins" }
  ]
}
```

Add `include_only` or `exclude` to the entry if you want only a subset of the
five plugins.

To register your own standalone skills from `~/.agents/skills`, configure
`~/.gemini/config/skills.json` and exclude the linked package skills.
Without the exclusion, Antigravity loads duplicate copies alongside the active
plugins:

```json
{
  "entries": [
    {
      "path": "~/.agents/skills",
      "exclude": [
        "architecture-survey",
        "code-reviewer",
        "design-new",
        "metrics-report",
        "plan-do",
        "plan-new",
        "plan-revise",
        "project-rules",
        "spec-batch",
        "spec-flow",
        "spec-list",
        "spec-new",
        "spec-review",
        "setup",
        "wrap-up"
      ]
    }
  ]
}
```

If the plugins are installed or registered in `plugins.json`, do not copy those
plugin skills into `~/.gemini/skills/` or `~/.gemini/config/skills/`. Also do
not create symlinks to them there.

#### Discovery, resolution, and verification

Validate plugin manifests offline and inspect installed plugins:

```sh
agy plugin validate --strict ./plugins/code-quality
agy plugin validate --strict ./plugins/code-flow
agy plugin validate --strict ./plugins/agy-agents
agy plugin validate --strict ./plugins/local-guards
agy plugin validate --strict ./plugins/usage-metrics
agy plugin list --json
```

`agy plugin list --json` lists `code-flow` with 12 skills and `agy-agents`
with the seven agents
(`worker`, `design-reviewer`, `plan-reviewer`,
`spec-reviewer`, `reviewer`, `style-reviewer`,
`tool-runner`). Those definitions set `mainAgent: false`, so they do
not appear in `agy agents`.

Resolve `code-flow` role profiles for Antigravity. Add `--provider <id>` if you
use a local provider table:

```sh
python3 ./plugins/code-flow/scripts/role-profile.py --harness antigravity --role reviewer
```

Run a one-off read-only review subagent launch with `agy --print`:

```sh
agy --print "Invoke reviewer read-only on the scoped diff." --print-timeout 180s --output-format stream-json
```

In a live Antigravity 1.5.14 verification, `reviewer` ran read-only
with `read_file`, `run_command`, `manage_task`, and `send_message`. It had no
`write_file` or `edit_file` access and ran `git --no-pager diff`.

Current Antigravity hook configuration (generated from `plugins/*/hooks.toml`
by [`tools/sync-hooks.py`](../tools/sync-hooks.py)):

- `local-guards` (`plugins/local-guards/hooks.json`) runs
  [`policy-guard.py`](../plugins/local-guards/scripts/policy-guard.py)
  `--antigravity` in one process on `PreToolUse`:
  - For `run_command`, it blocks `git push`. It creates
    `refs/backup/<branch>-<timestamp>` backup refs before `rebase`, `merge`, or
    forced `branch` updates. It blocks destructive recursive `rm` commands
    that target root, home, the workspace root, parent directories, or paths
    outside the workspace.
  - For `write_file|edit_file`, it blocks built-in secret patterns,
    `protected_paths`, and custom `[[rules]]` from `$AGENTS_HOME/guards.toml`
    and `.agents-guards.toml`.
- `code-flow` (`plugins/code-flow/hooks.json`) runs `edit-checks.py --antigravity`
  on `PreToolUse` for `write_file|edit_file` and on `PostToolUse` for
  `write_file|edit_file`:
  - On `PreToolUse`, it rejects invalid JSON or TOML config files before the
    write. Examples are `config.toml`, `hooks.json`, `package.json`,
    `pyproject.toml`, `agents/*.toml`, and `settings*.json`.
  - On `PostToolUse`, it runs formatters and linters. It prints `{}` on
    `stdout`, exits `0`, and writes up to 12,000 characters of diagnostics to
    `stderr`.

Historical Antigravity 1.5.14 live-verification record:

- Live verification on Antigravity 1.5.14 covered the former `local-guards`
  shell hooks for `git push` denial and `refs/backup/<branch>-<timestamp>`
  backup refs. It also covered the config-file `edit-checks.py` hooks from the
  time when both hook sets shipped in `local-guards`.
- Antigravity 1.5.14 does not deliver `PostToolUse` `stderr` diagnostics to
  the agent. Formatters still run after writes, and `PreToolUse` denial
  reasons reach the agent.
- `policy-guard.py` (for both `run_command` and `write_file|edit_file`) and
  the relocated `code-flow` `edit-checks.py` registration are not verified
  live on Antigravity 1.5.14.

### Empryo

Empryo (`empryo` 3.14.2-beta) registration installs only the seven `code-flow-*`
agent definitions. Empryo 3.14.2-beta blocks the execution of read-only
`code-flow` reviews (see below).

#### Registration, update, and discovery

Register the seven generated Empryo forms in `~/.empryo/agents/`:

```sh
python3 ./plugins/code-flow/scripts/install-empryo-agents.py
```

This command creates file symlinks in `~/.empryo/agents/` pointing to the
clone's `plugins/code-flow/harnesses/empryo/code-flow-*.md`. The symlinks
reflect edits and `make sync` regenerations in the same clone with no operator
action. Run `install-empryo-agents.py` again only if you add new roles.

Verify headless discovery without invoking a model:

```sh
empryo --headless --profile nonexistent-profile-check "probe"
```

The missing-profile output lists all seven `code-flow-*` agents.

#### Stale links, collisions, and shadowing

`install-empryo-agents.py` runs a strict preflight and stops without modifying
files or registering a partial set. It refuses non-matching files,
directories, dangling symlinks, or symlinks that point to another target, such
as a moved clone. Inspect and remove stale symlinks in `~/.empryo/agents/` manually
before running the installer again:

```sh
ls -la ~/.empryo/agents
```

Project-local `<project>/.empryo/agents/` definitions shadow `~/.empryo/agents/`
at higher priority.

#### Execution blocker

Documented support for Empryo is registration only. On Empryo 3.14.2-beta,
`code-flow-reviewer` runs in `mode: explore`. That mode denied the necessary
read-only `git --no-pager diff` command (`"shell is not available in explore
mode. Use report_finding to suggest changes instead."`). Do not use Empryo for
`code-flow` review execution until explore mode supports read-only shell access.

### GigaCode CLI

GigaCode CLI (`gigacode-cli`) reads global skills from `~/.agents/skills/` (or
project-local `.agents/skills/`) and subagent definitions from
`~/.gigacode/agents/` (or project-local `.gigacode/agents/`, which has higher
priority).

From a local clone, install both the GigaCode CLI subagent symlinks and all
package and standalone skills:

```sh
python3 tools/agents-kit.py install --client gigacode
```

This command runs
`python3 ./plugins/code-flow/scripts/install-gigacode-agents.py` to link the
seven `code-flow-*` subagents into `~/.gigacode/agents/`, and links package
and standalone skills into `~/.agents/skills/`.

Pi also reads `~/.agents/skills/`. If `pi` is on `PATH`, the command skips
these skill links and prints a warning, because the Pi package already carries
the same skills and Pi would load two copies. To link the skills for GigaCode
CLI anyway, pass `--skills-dir <dir>` with a directory that Pi does not read.

To register only the seven generated GigaCode CLI subagents in
`~/.gigacode/agents/`:

```sh
python3 ./plugins/code-flow/scripts/install-gigacode-agents.py
```

This command creates file symlinks in `~/.gigacode/agents/` that point to the
clone's `plugins/code-flow/harnesses/gigacode/code-flow-*.md`. Run
`install-gigacode-agents.py` again only if you add new roles. Use `/agents
manage` in GigaCode CLI to verify that all seven `code-flow-*` subagents load.
In a GigaCode CLI session, `code-flow` resolves roles with `--harness
gigacode`. The form format and tool names come from the
[GigaCode CLI subagents docs](https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/subagents).
Live workflow dispatch remains unverified.

### OpenCode

OpenCode support registers the seven `code-flow-*` agent definitions. It needs
a local clone. The verified OpenCode version is 2.5.1. This behavior is
verified against the upstream
[agents docs](https://opencode.ai/docs/agents/) only. No live dispatch
verification exists yet.

#### Registration and discovery

Register the seven generated OpenCode forms in `~/.config/opencode/agents/`:

```sh
python3 ./plugins/code-flow/scripts/install-opencode-agents.py
```

This command creates file symlinks in `~/.config/opencode/agents/` that point
to the clone's `plugins/code-flow/harnesses/opencode/code-flow-*.md`. The
installer uses this directory in the user home and ignores `XDG_CONFIG_HOME`.
The symlinks show edits and `make sync` regenerations in the same clone with no
operator action.

A session starts each registered agent by its ID through the OpenCode
`subagent` tool. The forms have no `model` field, so each subagent uses the
model of the parent session. To discover the agents, ask the session to list
its subagent agents.

A session resolves roles through the generic `agentic` profile, because
`opencode` is not a listed harness id. Skills need no extra installation.
OpenCode discovers `~/.agents/skills/` natively.

#### Stale links, collisions, and shadowing

`install-opencode-agents.py` runs a strict preflight and stops without
modifying files or registering a partial set. It refuses non-matching files,
directories, dangling symlinks, or symlinks that point to another target, such
as a moved clone. It also refuses a parent path that is not a directory. It
prints each conflict and exits with a non-zero status. It keeps links that
already point to the correct form and ignores unrelated files. Inspect and
remove stale symlinks in `~/.config/opencode/agents/` manually before running
the installer again:

```sh
ls -la ~/.config/opencode/agents
```

Project-local `<project>/.opencode/agents/` definitions shadow
`~/.config/opencode/agents/` at higher priority.

### Other Agent Plugins clients

Hook-free packages carry a portable `plugin.json` manifest at their root;
`code-flow` and `local-guards` omit root `plugin.json` so it does not shadow
`.codex-plugin/plugin.json` in Codex. Each harness reads its hooks from
`plugins/*/hooks.toml`; [`tools/sync-hooks.py`](../tools/sync-hooks.py) renders
them into `.claude-plugin/plugin.json` (`hooks/claude.json`) for Claude Code,
`.codex-plugin/plugin.json` (`hooks/codex.json`) for Codex, and root
`hooks.json` for Antigravity. The Antigravity plugin manifests are
`plugins/code-flow/.antigravity-plugin/plugin.json` and
`plugins/local-guards/.antigravity-plugin/plugin.json`. In Pi, `local-guards` loads its
hook extension from `package.json`. Use the client's own installation and
discovery mechanism, then verify resource access and runtime capabilities
separately. A portable manifest does not register the workflow's bundled TOML
roles in an arbitrary client.

## Workflow installation boundaries

Keep the full package: sibling skills, `harnesses/`,
`standards/`, `references/`, `scripts/` (including
[`flow.py`](../plugins/code-flow/scripts/flow.py), the close-out state-machine
CLI), skill-local helpers, and `harnesses/mapping.json`. Antigravity dispatch additionally needs the
`agy-agents` package. Resolve the loaded
`SKILL.md` through symlinks before deriving its package root. The
[packaging tests](../tests/test_skills.py) verify relative links inside
relocated complete packages. The
[package tests](../plugins/code-flow/tests/test_package.py) cover a plugin
copy, separate global symlinks, script imports, and role resolution from
unrelated directories including paths with spaces. These tests verify packaging,
not a client's discovery or live dispatch.

| Harness / mode | Workflow source | Necessary execution capability and boundary |
| --- | --- | --- |
| Codex, global skills | `~/.agents/skills/` links into the full package; recommended setup above. | Generic fresh-agent dispatch uses the resolved Codex model, effort, and canonical body. A read-only reviewer handback ran in the implementation session. That observation does not verify every workflow or plugin discovery. |
| Codex, plugin only | A complete plugin copy contains skills and dependencies. | Verify this client's plugin discovery separately because the manifest registers no native roles. Generic dispatch stays necessary. Live discovery and execution remain unverified for this mode. |
| Claude, plugin | Plugin skills and generated Claude forms. | Verify loaded native profiles against effective Claude profiles for canonical bodies, models, effort, and tools. Live dispatch remains unverified. |
| Claude, global skills only | Client-specific skill registration is necessary; global exposure alone is insufficient. | If matching native roles are absent, a verified fresh-agent API must accept the complete effective Claude profile. An unavailable fallback blocks execution. This mode remains unverified. |
| Pi, root package | Skills of all packages, `code-flow` roles, `local-guards` hooks extension, and `pi-subagents`. | Verify loaded roles, the instance-configured or inherited model of each role, `thinking` effort, and tools. Schema and launch-path inspection covers installed `pi-subagents` 0.84.0. Live role dispatch remains unverified. |
| Pi, roles package only (`pi install ./plugins/code-flow`) | The package manifest contributes roles, not skills. | Supply the `~/.agents/skills/` links or another verified skill-discovery source before invocation. Role installation alone does not establish discovery. Live execution remains unverified. |
| Delta, global skills plus resolver mapping | Complete package links in `~/.agents/skills/`; `--harness delta` resolves runtime-default profiles without forms. | Dispatch requires Delta's subthread spawn with role-matched profiles. A smoke dispatch verified profile selection, tool grants, and handback. Full workflow execution remains unverified. |
| Antigravity, plugin (`agy plugin install` or `plugins.json`) | Complete package skills, `local-guards` and `code-flow` hooks, and the seven subagents of the `agy-agents` package (`--harness antigravity`). | A one-off `agy --print` launch with `reviewer` ran read-only using `read_file`, `run_command`, `manage_task`, and `send_message`, with no `write_file` or `edit_file`. `local-guards` `PreToolUse` hooks blocked `git push` and wrote branch backup refs; edit checks validated config files before they moved to `code-flow`. `PostToolUse` `stderr` diagnostics do not reach the agent in Antigravity 1.5.14. Full delegated workflows remain unverified. |
| Empryo, agent symlinks (`~/.empryo/agents/`) | File symlinks to `plugins/code-flow/harnesses/empryo/code-flow-*.md`. | Registration and headless discovery passed for all seven `code-flow-*` agents. Execution is blocked on Empryo 3.14.2-beta because `code-flow-reviewer` (`mode: explore`) denies shell execution for `git --no-pager diff`. Empryo remains unlisted in `harnesses/mapping.json`. |
| Other skill readers / portable plugins | Reader-specific discovery plus the full package closure. | A verified adapter must start fresh independent agents, select the necessary models and supported effort, and return complete handbacks. It must also apply canonical instructions and declared tools. If a necessary capability is absent, it blocks execution, and unavailable probes remain unverified. |
| Individual workflow directory | Discoverable skill text can exist without its package. | This layout is unsupported because sibling workflows, roles, references, or scripts are missing. A broken skill link cannot resolve the skill. |

Use one workflow source for each harness. For Codex and Delta, the recommended
source is the
`~/.agents/skills/` links described above. For Pi, the recommended source is the
root package. For
Claude and Antigravity, use
plugin workflows and expose other skills separately. For Antigravity,
exclude plugin skills from `~/.gemini/config/skills.json` and keep them out of
`~/.gemini/skills/` and `~/.gemini/config/skills/`. If both plugin and global
copies are exposed, inspect the selected skill's absolute source and loaded
role profiles. Duplicate discovery, name precedence, and override behavior
remain unverified. Matching names do not prove matching versions. Resolve every
sibling workflow inside the selected package. Do not invoke an unqualified
name, because it can select another copy. These checks do not authorize
personal configuration edits.

All modes keep the
[dispatch preflight](../plugins/code-flow/references/dispatch.md#capability-preflight).
The necessary checks cover independent inspection, the effective model and
effort policy, verbatim canonical instructions, declared tools, and complete
results. They also cover worker access to the package and the repository.
Missing prerequisites stop execution before
edits. Discovery alone supplies none of those capabilities.

## Verify

Run the repository diagnostics and offline workflow evaluations first:

```sh
make doctor
make eval
```

`make doctor` runs the diagnostics listed in
[Quick setup and diagnostics](#quick-setup-and-diagnostics). `make eval` runs
[`tools/eval-workflows.py`](../tools/eval-workflows.py) to exercise `flow.py`
gates and `policy-guard.py` precision and recall.

Inspect the plugin and skill installations of each client:

```sh
codex plugin list
claude plugin list
pi list
agy plugin list --json
ls -la ~/.empryo/agents
```

Run the test suites from the repository root and each package root (`make test`
runs all of them):

```sh
python3 -m unittest discover -s tests -v
```

## Update

For marketplace installs, refresh the marketplace, then repeat the install
commands of the [Codex](#codex) and [Claude Code](#claude-code) sections with
their update verbs:

```sh
codex plugin marketplace upgrade phil0v
codex plugin add <package>@phil0v
claude plugin marketplace update phil0v
claude plugin update <package>@phil0v
```

`codex plugin marketplace upgrade` refreshes the snapshot of a Git marketplace;
a local marketplace installs a copy into the Codex cache.

For a local clone, run `git pull`, then:

- A Codex or Claude Code marketplace that points at the clone holds a copy.
  Repeat the update commands above for each package.
- Pi: run `pi update --extensions`. A local-path Pi package reflects the pulled
  tree with no operator action.
- An Antigravity copied installation holds copies. Repeat the `agy plugin
  install` commands of [Copied plugin installation](#copied-plugin-installation).
- `~/.gemini/config/plugins.json`, `~/.gemini/config/skills.json`, the
  `~/.empryo/agents/` symlinks of the registered roles, and the
  `~/.agents/skills/` links reflect the pulled tree with no operator action.
  Run
  `python3 plugins/code-flow/scripts/install-empryo-agents.py` again if you add
  new Empryo roles.

## Usage metrics

The `usage-metrics` package records one JSON line for each `local-guards` and
`code-flow` hook execution and for each `code-flow` script or dispatch
invocation. It writes lines to daily `usage-YYYY-MM-DD.jsonl` files in
`$AGENTS_METRICS_DIR` (default `~/.cache/agents-kit/metrics/`).
Each line contains only metadata: `ts`, `run` (one workflow's correlation id),
`plugin`, `event`, `status`, and `seconds`. Optional fields are `role`, `model`,
`round_kind`, `outcome`, `error`, `command`, `findings_critical`,
`findings_major`, `findings_minor`, `retries`, `scope_files`, `scope_lines`,
`groups`, `dispatch_count`, `dispatch_seconds`, and `dispatch_seconds_max`.
Records never include repository content, paths, or secrets.
Records stay on the machine, and nothing is sent over the network.

Hooks and scripts locate the recorder next to their package, in the sibling
`usage-metrics` copy of the client plugin cache, or under `AGENTS_HOME`. If the
`usage-metrics` package is absent, recording is a silent no-op and every hook
and script runs unchanged. Set `AGENTS_METRICS=off` in the environment to
disable recording completely. To copy events from a legacy
`$AGENTS_HOME/metrics/usage.jsonl` file into daily files without modifying the
source, run `python3 ./plugins/usage-metrics/scripts/metrics.py migrate`.

The report command reads the log directory by default, and an explicit file or
directory path is optional:

```sh
python3 ./plugins/usage-metrics/scripts/metrics-report.py
```

The command prints invocations for each plugin and for each surface with
`p50`/`p95` seconds. It also prints the review rounds of each workflow with
their `round_kind` sequence, plus the ordered `role`/`model` dispatch list of
each workflow. Malformed
lines are skipped and counted in the summary. The `metrics-report` skill runs
this report and reads its output.

## Uninstall

```sh
codex plugin remove local-guards@phil0v
claude plugin uninstall code-quality@phil0v
pi remove git:github.com/phil0v/agents-kit
agy plugin uninstall code-quality
```

Repeat the command for each package and client. To remove the marketplace
itself, run `claude plugin marketplace remove phil0v` or
`codex plugin marketplace remove phil0v`. If you registered plugins or
your own skills in `~/.gemini/config/plugins.json` or
`~/.gemini/config/skills.json`, remove their entries there. For Empryo, remove
the `code-flow-*.md` symlinks from `~/.empryo/agents/`. For GigaCode CLI,
remove the `code-flow-*.md` symlinks from `~/.gigacode/agents/`. For OpenCode, remove
the `code-flow-*.md` symlinks from `~/.config/opencode/agents/`. If a package
leaves `plugins/`, remove its `[plugins."<name>@phil0v"]` block from
`~/.codex/config.toml`. Also remove `~/.codex/plugins/cache/phil0v/<name>/`
and the package skill links from `~/.agents/skills/`.

