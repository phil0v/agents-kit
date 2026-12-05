# Codex dispatch

Codex loads no native agent forms for this package. The plugin manifest registers only the hooks; the workflows dispatch the role TOML files from `<package>/harnesses/codex/` as resources, never as plugin-registered native agents. Model and effort come from each TOML's `model` and `model_reasoning_effort`. The resolver's `codex` profile has `effort_policy: explicit`.

When the selected profile requires a generic agent, use the `spawn_agent` adapter with `fork_turns: "none"` and the resolved `model` and `reasoning_effort` when those values are concrete. Choose a generic `default` or `worker` type rather than an unverified personal role.
