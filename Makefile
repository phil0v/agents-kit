SHELL := /bin/sh
.DEFAULT_GOAL := help
AGENTS_METRICS ?= off
export AGENTS_METRICS

PACKAGES := code-flow code-quality local-guards usage-metrics
PYTHON ?= $(shell for p in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do command -v $$p 2>/dev/null && break; done)

.PHONY: help check test test-root test-package test-packages lint manifests links \
	sync sync-check validate eval eval-review doctor ste100

help:
	@printf '%s\n' \
	  'make check                        suites, lint, manifests, links, form sync check, plugin validation' \
	  'make eval                         offline workflow and guard evaluation scorecard' \
	  'make eval-review                  offline review-quality benchmark evaluation' \
	  'make doctor                       check dependencies, sync state, and skill symlinks' \
	  'make ste100                       check ASD-STE100 prose rules on the default scan set' \
	  'make test                         root suite and every package suite' \
	  'make test-root                    root suite only' \
	  'make test-package PACKAGE=NAME    one package suite' \
	  'make test-packages                every package suite' \
	  'make lint                         ruff on tracked Python files, vermin for Python 3.9 compatibility, and shellcheck on shell scripts' \
	  'make manifests                    every tracked JSON file parses' \
	  'make links                        relative links and anchors in every tracked Markdown file resolve' \
	  'make sync                         regenerate agent forms, code-flow standards, code-quality copies, hooks, and manifests' \
	  'make sync-check                   fail when generated agent forms, standards, hooks, or manifests are stale' \
	  'make validate                     claude plugin validate for the marketplace and every package' \
	  'Variables: PYTHON (default: the newest python3 found), AGENTS_METRICS (default: off)'

check: test lint manifests links sync-check ste100

	@if command -v claude >/dev/null 2>&1; then $(MAKE) --no-print-directory validate; else echo 'claude CLI not found: plugin validation skipped'; fi

test: test-root test-packages

test-root:
	$(PYTHON) -m unittest discover -s tests -v

test-package:
	@test -n '$(PACKAGE)' || { echo 'usage: make test-package PACKAGE=NAME'; exit 2; }
	@test -d 'plugins/$(PACKAGE)' || { echo 'unknown package: $(PACKAGE)'; exit 2; }
	cd 'plugins/$(PACKAGE)' && $(PYTHON) -m unittest discover -s tests -v

test-packages:
	@for package in $(PACKAGES); do \
	  echo "--- plugins/$$package"; \
	  (cd "plugins/$$package" && $(PYTHON) -m unittest discover -s tests -v) || exit 1; \
	done

lint:
	@command -v ruff >/dev/null 2>&1 || { echo 'ruff is required for lint'; exit 1; }
	$(PYTHON) -c 'import os, subprocess; from pathlib import Path; files = [f for f in subprocess.run(["git", "ls-files", "-z", "*.py"], capture_output=True, text=True, check=True).stdout.split("\0") if f and Path(f).is_file()]; files and os.execvp("ruff", ["ruff", "check", "--no-cache", *files])'
	@$(PYTHON) -c 'import importlib.util, os, shutil, subprocess, sys; from pathlib import Path; on_path = shutil.which("vermin"); as_module = importlib.util.find_spec("vermin"); files = [f for f in subprocess.run(["git", "ls-files", "-z", "*.py"], capture_output=True, text=True, check=True).stdout.split("\0") if f and Path(f).is_file() and not (Path(f).parts[0] == "tests" or (len(Path(f).parts) >= 3 and Path(f).parts[0] == "plugins" and Path(f).parts[2] == "tests"))]; argv = ["vermin", "--processes=1", "--target=3.9-", "--violations", "--no-tips", "--eval-annotations", *files]; print("vermin not found: python 3.9 compatibility lint skipped") if not (on_path or as_module) else files and (os.execvp("vermin", argv) if on_path else (setattr(sys, "argv", argv), __import__("vermin").main()))'
	@if command -v shellcheck >/dev/null 2>&1; then \
	  $(PYTHON) -c 'import os, subprocess; from pathlib import Path; files = [f for f in subprocess.run(["git", "ls-files", "-z", "*.sh"], capture_output=True, text=True, check=True).stdout.split("\0") if f and Path(f).is_file()]; files and os.execvp("shellcheck", ["shellcheck", *files])'; \
	else \
	  echo 'shellcheck not found: shell lint skipped'; \
	fi

manifests:
	$(PYTHON) -c 'import json, subprocess; from pathlib import Path; files = [f for f in subprocess.run(["git", "ls-files", "-z", "*.json"], capture_output=True, text=True, check=True).stdout.split("\0") if f and Path(f).is_file()]; [json.loads(Path(f).read_text(encoding="utf-8")) for f in files]; print(f"manifests ok: {len(files)} JSON files")'

links:
	$(PYTHON) -m unittest tests.test_docs -v

sync:
	$(PYTHON) tools/sync-agents.py && $(PYTHON) tools/sync-standards.py && $(PYTHON) tools/sync-review-core.py && $(PYTHON) tools/sync-hooks.py && $(PYTHON) tools/sync-manifests.py

sync-check:
	$(PYTHON) tools/sync-agents.py --check && $(PYTHON) tools/sync-standards.py --check && $(PYTHON) tools/sync-review-core.py --check && $(PYTHON) tools/sync-hooks.py --check && $(PYTHON) tools/sync-manifests.py --check

eval:
	$(PYTHON) tools/eval-workflows.py

eval-review:
	$(PYTHON) tools/eval-review-quality.py --mode deterministic

doctor:
	$(PYTHON) tools/agents-kit.py doctor

ste100:
	$(PYTHON) tools/ste100.py

validate:
	@for target in . $$(for package in $(PACKAGES); do echo "plugins/$$package"; done); do \
	  echo "--- claude plugin validate $$target"; \
	  claude plugin validate "$$target" || exit 1; \
	done
