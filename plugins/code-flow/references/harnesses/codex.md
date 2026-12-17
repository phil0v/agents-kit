# Codex dispatch

Codex loads no native agent forms for this package. The plugin manifest registers only the hooks. `<package>/harnesses/codex/*.toml` are generated Codex harness forms rendered from `<package>/roles/*.toml` and `<package>/harnesses/mapping.json`. Workflows dispatch role TOML resources without plugin-registered native agents. Codex `model` and `effort` come from the `codex` entry in `<package>/harnesses/mapping.json`, and the resolver's `codex` profile has `effort_policy: explicit`.

When the selected profile requires a generic agent, use the `spawn_agent` adapter with `fork_turns: "none"` and the resolved `model` and `reasoning_effort` when those values are concrete. Choose a generic `default` or `worker` type rather than an unverified personal role. For `Warm session continuity` (`retry_acceptance`, `retry_coverage`, and planning correction rounds), send the delta prompt to the active agent through `send_input`, falling back to `spawn_agent` when unavailable.
