# GigaCode CLI dispatch

GigaCode CLI loads the seven generated `code-flow-<role>` subagent forms (`code-flow-<role>.md`) from the `<package>/harnesses/gigacode/` directory. Install symlinks into `~/.gigacode/agents/` with `python3 "<package>/scripts/install-gigacode-agents.py"`, or copy the forms into project-local `.gigacode/agents/`. Do not edit generated forms.

Each form sets `name: "code-flow-<role>"`, `model: "inherit"`, a `tools` allowlist (`read_file`, `write_file`, `edit`, `grep_search`, `glob`, `run_shell_command`), and `disallowedTools` for restricted roles. `python3 "<package>/scripts/role-profile.py" --harness gigacode --role <role>` returns `profile: "code-flow-<role>"` and the mapped native tools.

Delegate each role explicitly to its registered `code-flow-<role>` subagent (`code-flow-worker` for `worker`, `code-flow-reviewer` for `reviewer`, `code-flow-style-reviewer` for `style-reviewer`, `code-flow-design-reviewer` for `design-reviewer`, `code-flow-plan-reviewer` for `plan-reviewer`, `code-flow-spec-reviewer` for `spec-reviewer`, and `code-flow-tool-runner` for `tool-runner`). Never run a delegated role inline in the main thread when delegation is necessary. If the necessary `code-flow-<role>` subagent is absent or unavailable, stop and report the blocker so the operator can run `install-gigacode-agents.py` and verify registration with `/agents manage`.

The form format, storage directories, and tool names were verified against the [GigaCode CLI subagents documentation](https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/subagents). Live workflow dispatch remains unverified.
