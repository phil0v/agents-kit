---
name: spec-list
description: List active OpenSpec changes grouped by progress and draft status, and manage a named change's metadata through the set-metadata script arguments --priority P0|P1|P2|P3, --created YYYY-MM-DD, and --draft true|false. Use for an inventory of changes or for setting metadata on an active change.
argument-hint: "[--full | --short | --batch] | [<change> [--priority P0|P1|P2|P3] [--created YYYY-MM-DD] [--draft true|false]]"
---

# List active OpenSpec changes and set change metadata

## Package resources

Resolve symlinks on the loaded `SKILL.md` path first (for example, `realpath <path>`). Some harnesses link each skill directory into `~/.agents/skills/`, so compute `<package>` from the real path (two directories above the real skill directory under `skills/<skill>/SKILL.md`), never from the symlink. Keep that root separate from the target repository and its working directory. If the loader provides only a resource URI, use its package-location metadata. If that location is unavailable, block before you use this skill or its references. Resolve `<package>/` paths in this skill against that root.

## Listing mode

Run `<package>/skills/spec-list/scripts/spec-list.py` with `python3` from the target repository's working directory. Run the script as the only command of its terminal call. The tool output then holds only the script's own output. Without arguments the script prints one line for each change with the description cut to a short summary. Pass `--full` when the request asks for the detailed view. The script then prints one indented description block for each change. Pass `--short` when the request asks for a bare name-only list. The script then prints one name for each line under the group headings. Pass `--batch` when the request prepares a spec-batch run. The script then prints the unfinished change names as one space-separated line for each batch. The list is a single line when one spec-batch run can take them all. It splits where two changes share a capability path, so every line is a valid batch. The script produces the whole inventory. On a nonzero exit, reply with its stderr "spec-list: …" line, quoted as the blocker. Reply with the output alone, verbatim, inside one fenced code block. No other tool calls, and no text before or after the block.

These output requirements apply only to listing requests; a metadata-setting request gets the concise result defined below instead.

## Metadata-setting mode

For a request to set or change metadata on an OpenSpec change, identify the named active change and the requested values from the request. If the change name or all metadata values are missing, ask for the missing information before doing anything else.

Metadata belongs to the `.openspec.yaml` file directly under the selected active change directory. Never edit that file directly; the script does the write.

Accepted fields and values:

- `--priority P0|P1|P2|P3` — the change's `x-priority`.
- `--created YYYY-MM-DD` — the change's `created` date, strict four-digit year and two-digit month and day.
- `--draft true|false` — the change's `x-draft` flag.

Run `<package>/skills/spec-list/scripts/spec-list.py set-metadata <change> [--priority …] [--created …] [--draft …]` with `python3` from the target repository's working directory, passing exactly the values the user requested. On exit 0, reply with the script's success output: `Updated metadata for <change>.` On a nonzero exit, reply with the script's stderr "spec-list: …" line, quoted as the blocker.

Never implement, commit, or archive.
