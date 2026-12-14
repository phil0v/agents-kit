---
name: setup
description: Check dependencies and duplicate local hooks before enabling or troubleshooting the local-guards plugin.
argument-hint: "[--codex-home <path>]"
---

# Set up local guards

## Package resources

`scripts/check.py` loads the vendored `_tomli` fallback from `../../scripts/_tomli`. It does so when the system `python3` lacks `tomllib` (before 3.11). So this skill reads one directory outside its own. The skill directory is linked alone into `~/.agents/skills/` on some readers. The script resolves its own real path first, so the link never breaks the fallback.

## Run the check

Check `command -v bash git python3`. All three commands are necessary; report missing commands before you continue. Missing dependencies at startup can prevent hook execution, so do not report the protections active until these checks pass. Backup and push protection also need Git 2.52 or newer, which provides `git reflog write`. `scripts/check.py` verifies `git reflog write -h` (which exits `129` even when supported) and reports `git --version`; stop setup when that check fails.

Resolve this setup skill's directory from the absolute path used to load this `SKILL.md`. Run `python3 "<absolute-setup-directory>/scripts/check.py"`, substituting that resolved directory; pass `--codex-home <path>` optionally. The skill can run from any working directory. Hooks receive `PLUGIN_ROOT`; skill shell calls do not assume it. The check reads dependencies and the hook configuration under the Codex home, and changes no files. A nonzero result stops setup until the reported dependency or duplicate is resolved.

The check looks for matching hooks in `hooks.json` and inline `config.toml` under `CODEX_HOME`, falling back to `~/.codex`. Local hooks that are already present and plugin hooks run together. Before enabling the plugin, explain the duplicate entries and let the user decide if they disable those specific local hooks. Preserve unrelated hooks such as terminal status notifications. Do not delete files or deactivate hooks silently.

After the dependencies and duplicates are resolved, enable the plugin through the client's plugin controls. Then review and trust its hooks through `/hooks`. Trust is a separate local decision; installation does not grant it. Report each activation step that is left instead of bypassing trust.

Push protection and backups inspect supported shell commands, not arbitrary script contents. Git aliases and command-line configuration overrides are rejected; run the plain builtin command instead. Backups cover supported merge, rebase, and forced branch commands, including forced deletion of many branches. Before each operation, the hook creates a durable `refs/backup/<backup-name>-YYYYMMDD-HHMMSS` ref. Atomic creation preserves the backups that are already in the repository, adding a numeric suffix on collisions. It also writes `local-guards: backup <backup-name> <backup-sha>` to the repository's `HEAD` reflog. Local backups use the short branch name as `<backup-name>`; remote backups use the full source ref. The entry's old and new commit IDs remain the current HEAD, even when backing up another branch. Git must support `git reflog write`; an unsupported command or a failed ref or reflog write blocks the operation.

Forced remote-tracking deletion (`git branch -r -D origin/topic`, including combined flags and `--remotes --delete --force`) backs up `refs/remotes/origin/topic`, not a same-named local branch. For example, its backup ref is `refs/backup/refs/remotes/origin/topic-YYYYMMDD-HHMMSS`. Forced moves, copies, and other non-deletion commands with `-r` or `--remotes` are rejected; omit the remote flag when rewriting local branches.

Find backups with `git for-each-ref --format='%(refname) %(objectname)' refs/backup/`. Recover with `git branch recovered-feature <backup-ref>`; substitute the selected full ref name. Backup refs retain their commits through reflog expiration and garbage collection. They stay until a user deletes them with `git update-ref -d <backup-ref>`. Prune them only after you confirm that recovery is unnecessary. Reflog messages remain useful for finding the saved SHA, but `HEAD@{n}` identifies HEAD, not a non-current branch's backup. Other branch rewrites and stacked branches affected by `--update-refs` still need manual backups. The duplicate scan also reports a local hook that calls `edit-checks.py` or `policy-guard.py`. When the code-flow plugin is installed, edit checks belong to it. A local `policy-guard.py` hook then duplicates the policy checks of this plugin.

Alongside git push and backup protection, `policy-guard.py` inspects shell commands and file writes before tools run. By default, it blocks destructive recursive `rm` commands that target root, home, the workspace root, parent directories, or paths outside the workspace. It also blocks writes that contain built-in secret patterns such as cloud keys, private keys, or API tokens. It also reads optional TOML policies from `$AGENTS_HOME/guards.toml` (falling back to `~/.agents/guards.toml`). It also reads `.agents-guards.toml` from the repository root or the working directory. These policies enforce `protected_paths`, `secrets`, `destructive_rm`, and ordered custom `[[rules]]` (`allow` or `deny` by command regex or path glob).
