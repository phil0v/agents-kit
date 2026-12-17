---
name: metrics-report
description: Analyze the local usage-metrics log with the package report script and read its output. Use for requests to analyze or report usage metrics, plugin invocations, durations, review rounds, or dispatch lists, or to inspect what a workflow run recorded.
argument-hint: "[<usage-log>] [--recommend] [--full] [--json]"
---

# Analyze usage metrics

## Package resources

Resolve this `SKILL.md` to its real path first. Some readers link the skill directory alone into `~/.agents/skills/`, so `../../scripts/metrics-report.py` and `../../scripts/metrics.py` resolve from the real path, never from the link.

## Run the report

Run the resolved `metrics-report.py` script with `python3`. Pass an optional file or directory path and the optional `--recommend` (for tuning suggestions) or `--json` flags. The default report gives aggregate summaries: mean rounds and mean dispatches for each run, close-out run spans, and no lines for individual runs. Pass `--full` only when the user asks about specific runs; it lists every run's rounds, dispatches, and close-out runs and can be long. Without a path, the script reads daily `usage-YYYY-MM-DD.jsonl` files from `$AGENTS_METRICS_DIR` (default `~/.cache/agents-kit/metrics/`). Run the report script as the only command of its terminal call. Then the tool output contains nothing but the script's own output. Report runs only read the logs and never write to them. The report also includes the `dispatch durations` and `close-out runs by mode` sections.

To copy records from a legacy single `usage.jsonl` file into the daily directory without modifying the source, run the resolved `metrics.py` script with `python3` and `migrate`. Run `metrics.py migrate` only on explicit user request, and report its JSON summary or stderr error.

## Reply

On exit 0, quote the report verbatim in one fenced code block. Then add a short reading of it as bullets. Name the surfaces with the highest `p95` seconds. Name the mean and maximum rounds for each run and the busiest dispatch role. Name how many lines the log skipped. Four bullets at most. On a nonzero exit, quote the script's stderr line as the blocker and stop.
