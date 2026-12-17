#!/usr/bin/env python3
import argparse
import collections
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _metrics

MODE_FORMAT = 'format'
MODE_LINT = 'lint'
DEADLINE_SECONDS = 90
AUTOFIX_BUDGET_FRACTION = 0.25
TOOL_TIMEOUT_SECONDS = 30
GATE_WORKERS = 8
BATCHABLE_LINT_TOOLS = frozenset({'eslint', 'ruff', 'shellcheck'})
BATCHABLE_FORMAT_TOOLS = frozenset({'prettier', 'ruff', 'shfmt'})
BATCH_MIN_FILES = 8
REPO_CONFIG_NAME = '.style-gate.json'
_HOST_USER_PATH = re.compile(r'/(?:Users|home)/[^\s/]+/')
_PLACEHOLDER = re.compile(r'\{(path|relpath|cpath)\}')

RULE_FAMILY_COVERAGE = {
    'Imports': ['goimports'],
}

Entry = collections.namedtuple(
    'Entry', ('mode', 'tool', 'command', 'check_command'), defaults=(None,)
)


def build_formatter_entry(tool, executable, path, write_args, check_args):
    return Entry(
        MODE_FORMAT,
        tool,
        [executable, *write_args, str(path)] if executable else None,
        [executable, *check_args, str(path)] if executable else None,
    )


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def find_tool(name, root):
    for directory in (root / 'node_modules/.bin', root / 'vendor/bin'):
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(name)


def _ruff_configured(path):
    for directory in path.parents:
        if any((directory / name).is_file() for name in ('ruff.toml', '.ruff.toml')):
            return True
        pyproject = directory / 'pyproject.toml'
        if not pyproject.is_file():
            continue
        try:
            if '[tool.ruff' in pyproject.read_text(encoding='utf-8'):
                return True
        except OSError:
            continue
    return False


def _go_entries(path, root):
    goimports = find_tool('goimports', root)
    if goimports:
        yield build_formatter_entry('goimports', goimports, path, ['-w'], ['-d'])
    else:
        gofmt = find_tool('gofmt', root)
        yield build_formatter_entry(
            'gofmt' if gofmt else 'goimports', gofmt, path, ['-w'], ['-d']
        )
    if any(
        (directory / name).is_file()
        for directory in path.parents
        for name in ('.golangci.yml', '.golangci.yaml')
    ):
        linter = find_tool('golangci-lint', root)
        yield Entry(
            MODE_LINT,
            'golangci-lint',
            [linter, 'run', '--new-from-rev', 'HEAD', './.'] if linter else None,
            [linter, 'run', '--fix=false', '--new-from-rev', 'HEAD', './.']
            if linter
            else None,
        )


def _php_entries(path, root):
    fixer = find_tool('php-cs-fixer', root)
    yield build_formatter_entry(
        'php-cs-fixer',
        fixer,
        path,
        ['fix', '--quiet'],
        ['fix', '--dry-run', '--diff', '--using-cache=no'],
    )


def _js_entries(path, root):
    prettier = find_tool('prettier', root)
    yield build_formatter_entry('prettier', prettier, path, ['--write'], ['--check'])
    eslint = find_tool('eslint', root)
    yield Entry(MODE_LINT, 'eslint', [eslint, str(path)] if eslint else None)


def _py_entries(path, root):
    ruff = find_tool('ruff', root)
    if ruff is None:
        yield Entry(MODE_LINT, 'ruff', None)
        return
    if _ruff_configured(path):
        yield build_formatter_entry(
            'ruff', ruff, path, ['format'], ['format', '--check', '--no-cache']
        )
    yield Entry(
        MODE_LINT,
        'ruff',
        [ruff, 'check', '--output-format', 'concise', str(path)],
        [
            ruff,
            'check',
            '--no-fix',
            '--no-fix-only',
            '--no-cache',
            '--output-format',
            'concise',
            str(path),
        ],
    )


def _sh_entries(path, root):
    if (root / '.editorconfig').is_file():
        shfmt = find_tool('shfmt', root)
        yield build_formatter_entry('shfmt', shfmt, path, ['-w'], ['-d'])
    shellcheck = find_tool('shellcheck', root)
    yield Entry(
        MODE_LINT,
        'shellcheck',
        [shellcheck, '-f', 'gcc', str(path)] if shellcheck else None,
    )


TABLE = {
    '.go': _go_entries,
    '.php': _php_entries,
    '.js': _js_entries,
    '.jsx': _js_entries,
    '.ts': _js_entries,
    '.tsx': _js_entries,
    '.vue': _js_entries,
    '.py': _py_entries,
    '.sh': _sh_entries,
}

DEFAULT_TOOLS = (
    'eslint',
    'gofmt',
    'goimports',
    'golangci-lint',
    'php-cs-fixer',
    'prettier',
    'ruff',
    'shellcheck',
    'shfmt',
)


def _validate_template(name, key, template):
    if not isinstance(template, list):
        raise ValueError(f'{REPO_CONFIG_NAME}: {name}.{key} must be a list')
    for element in template:
        if not isinstance(element, str):
            raise ValueError(
                f'{REPO_CONFIG_NAME}: {name}.{key} entries must be strings'
            )
        if _HOST_USER_PATH.search(element):
            raise ValueError(
                f'{REPO_CONFIG_NAME}: {name}.{key} must not contain host user paths'
            )
    if not template or not template[0].strip():
        raise ValueError(
            f'{REPO_CONFIG_NAME}: {name}.{key} must be a nonempty list with a nonempty executable'
        )


def load_tool_config(repo):
    path = repo / REPO_CONFIG_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as error:
        raise ValueError(f'{REPO_CONFIG_NAME} is not valid JSON: {error}') from error
    if not isinstance(data, dict) or not isinstance(data.get('tools'), dict):
        raise ValueError(
            f'{REPO_CONFIG_NAME} must carry a "tools" object mapping tool names to settings'
        )
    for name, settings in data['tools'].items():
        if not isinstance(settings, dict):
            raise ValueError(
                f'{REPO_CONFIG_NAME}: {name} settings must be a JSON object'
            )
        if 'mode' in settings and settings['mode'] not in (MODE_FORMAT, MODE_LINT):
            raise ValueError(
                f'{REPO_CONFIG_NAME}: {name}.mode must be "format" or "lint"'
            )
        if 'extensions' in settings:
            extensions = settings['extensions']
            if (
                not isinstance(extensions, list)
                or not extensions
                or any(not isinstance(item, str) or not item for item in extensions)
            ):
                raise ValueError(
                    f'{REPO_CONFIG_NAME}: {name}.extensions must be a nonempty list of nonempty strings'
                )
        if 'strip_prefix' in settings:
            strip_prefix = settings['strip_prefix']
            if strip_prefix is not None and not isinstance(strip_prefix, str):
                raise ValueError(
                    f'{REPO_CONFIG_NAME}: {name}.strip_prefix must be a string or null'
                )
        has_container_root = False
        if 'container_root' in settings:
            container_root = settings['container_root']
            if (
                not isinstance(container_root, str)
                or not container_root.startswith('/')
                or not container_root.rstrip('/')
            ):
                raise ValueError(
                    f'{REPO_CONFIG_NAME}: {name}.container_root must be a nonempty absolute POSIX path'
                )
            has_container_root = True
        for key in ('write', 'check'):
            template = settings.get(key)
            if template is not None:
                _validate_template(name, key, template)
                if not has_container_root and any(
                    '{cpath}' in part for part in template
                ):
                    raise ValueError(
                        f'{REPO_CONFIG_NAME}: {name}.{key} uses {{cpath}} without container_root'
                    )
    return data['tools']


def _resolve_configured_executable(settings, repo):
    template = settings.get('check') or settings.get('write')
    if not template:
        return None
    command = str(template[0])
    if os.sep in command or (os.altsep is not None and os.altsep in command):
        candidate = Path(command) if Path(command).is_absolute() else (repo / command)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    return find_tool(command, repo)


def _executable_fingerprint(executable):
    if executable is None:
        return None
    try:
        size = os.stat(executable).st_size
    except OSError:
        return None
    return {'path': executable, 'size': size}


def build_gate_fingerprint(repo):
    config_path = repo / REPO_CONFIG_NAME
    config_sha256 = (
        hashlib.sha256(config_path.read_bytes()).hexdigest()
        if config_path.is_file()
        else None
    )
    configured = load_tool_config(repo)
    tools = {}
    for name in sorted(set(DEFAULT_TOOLS) | set(configured)):
        if name in configured:
            settings = configured[name]
            entry = _executable_fingerprint(
                _resolve_configured_executable(settings, repo)
            )
            if entry is not None:
                check = settings.get('check')
                entry['check'] = list(check) if check is not None else None
            tools[name] = entry
        else:
            tools[name] = _executable_fingerprint(find_tool(name, repo))
    return {'config_sha256': config_sha256, 'tools': tools}


def configured_entry(name, settings, path, repo):
    if path.suffix not in settings.get('extensions', []):
        return None
    mode = settings.get('mode', MODE_LINT)
    if mode not in (MODE_FORMAT, MODE_LINT):
        raise ValueError(f'{REPO_CONFIG_NAME}: {name} carries an invalid mode')
    try:
        rel_path = path.relative_to(repo)
    except ValueError:
        return None
    repo_rel_posix = rel_path.as_posix()
    argument = str(path)
    rel_argument = repo_rel_posix
    strip_prefix = settings.get('strip_prefix')
    if strip_prefix:
        try:
            stripped = rel_path.relative_to(strip_prefix)
        except ValueError:
            return None
        argument = stripped.as_posix()
        rel_argument = argument

    substitutions = {'path': argument, 'relpath': rel_argument}
    container_root = settings.get('container_root')
    if isinstance(container_root, str):
        normalized_root = container_root.rstrip('/')
        if normalized_root:
            substitutions['cpath'] = f'{normalized_root}/{repo_rel_posix}'

    def build(key):
        template = settings.get(key)
        if template is None:
            return None
        return [
            _PLACEHOLDER.sub(lambda match: substitutions[match.group(1)], part)
            for part in template
        ]

    command = build('write') or build('check')
    if command is None:
        return None
    return Entry(mode, name, command, build('check'))


def entries(path, root):
    configured = {}
    for name, settings in load_tool_config(root).items():
        entry = configured_entry(name, settings, path, root)
        if entry is not None:
            configured[name] = entry
    resolver = TABLE.get(path.suffix)
    if resolver is None:
        yield from configured.values()
        return
    for entry in resolver(path, root):
        if entry.tool not in configured:
            yield entry
    yield from configured.values()


def commands(path, root):
    for entry in entries(path, root):
        if entry.command is not None:
            yield entry.command


class _DeferredTarget:
    def __init__(self, record, path, slot):
        self.record = record
        self.path = path
        self.slot = slot
        self.attached = False
        self.expired = False
        self.ready_to_finalize = False


def _write_temp_log(content):
    with tempfile.NamedTemporaryFile(
        prefix='code-flow-style-gate-', suffix='.log', delete=False
    ) as log:
        log.write(content)
        return log.name


def _run_head_preflight(repo, environment, remaining):
    git = find_tool('git', repo) or 'git'
    head = execute(
        Entry(MODE_LINT, 'git', [git, 'rev-parse', '--verify', '-q', 'HEAD']),
        repo,
        min(TOOL_TIMEOUT_SECONDS, remaining),
        environment,
    )
    if head['exit_status'] in (0, 1) and not head['timed_out']:
        Path(head['log_path']).unlink()
        return head['exit_status'] == 0, None
    head['preflight_command'] = head['command']
    return False, head


class _SharedState:
    def __init__(self, counts):
        self.lock = threading.Lock()
        self._head_lock = threading.Lock()
        self._head_checked = False
        self._has_head = False
        self._head_error = None
        self._counts = dict(counts)
        self._deferred = collections.defaultdict(list)

    def resolve_golangci_cwd(self, entry, path, repo, environment, remaining):
        with self._head_lock:
            if not self._head_checked:
                self._cache_head_preflight(repo, environment, remaining)
        if self._head_error is None:
            return (path.parent if self._has_head else None), None
        template, log_bytes = self._head_error
        outcome = dict(template)
        outcome['tool'] = entry.tool
        outcome['command'] = entry.command
        if log_bytes is not None:
            outcome['log_path'] = _write_temp_log(log_bytes)
        return None, outcome

    def _cache_head_preflight(self, repo, environment, remaining):
        has_head, head_error = _run_head_preflight(repo, environment, remaining)
        self._has_head = has_head
        if head_error is not None:
            log_path = head_error.get('log_path')
            log_bytes = None
            if log_path and Path(log_path).is_file():
                log_bytes = Path(log_path).read_bytes()
                Path(log_path).unlink()
            head_error['log_path'] = None
            self._head_error = (head_error, log_bytes)
        self._head_checked = True

    def decrement_without_run(self, key):
        with self.lock:
            remaining_count = self._counts.get(key, 0) - 1
            self._counts[key] = remaining_count
            if remaining_count <= 0:
                return self._deferred.pop(key, [])
        return []

    def claim_or_defer(self, key, record, path):
        with self.lock:
            remaining_count = self._counts.get(key, 0) - 1
            self._counts[key] = remaining_count
            if remaining_count > 0:
                slot = len(record['tools'])
                record['tools'].append(None)
                target = _DeferredTarget(record, path, slot)
                self._deferred[key].append(target)
                return target, []
            return None, self._deferred.pop(key, [])

    def pop_all_deferred(self):
        with self.lock:
            targets = [item for group in self._deferred.values() for item in group]
            self._deferred.clear()
            return targets


def _build_shared_state(repo, paths, check_only):
    if len(paths) <= 1:
        return None
    counts = collections.Counter()
    for path in paths:
        if path.suffix != '.go':
            continue
        for entry in entries(path, repo):
            if check_only and entry.check_command is not None:
                entry = entry._replace(command=entry.check_command)
            if entry.tool == 'golangci-lint' and entry.command is not None:
                counts[(path.parent, entry.mode, tuple(entry.command))] += 1
    return _SharedState(counts)


def resolve_tool_working_directory(
    entry, path, repo, environment, remaining, shared_state=None
):
    if entry.tool != 'golangci-lint':
        return repo, None
    if shared_state is not None:
        return shared_state.resolve_golangci_cwd(
            entry, path, repo, environment, remaining
        )
    has_head, head = _run_head_preflight(repo, environment, remaining)
    if head is None:
        return (path.parent if has_head else None), None
    head['tool'] = entry.tool
    head['command'] = entry.command
    return None, head


def execute(entry, cwd, timeout, environment):
    outcome = {
        'tool': entry.tool,
        'mode': entry.mode,
        'command': entry.command,
        'exit_status': None,
        'timed_out': False,
        'mutated': False,
        'diagnostics': None,
        'log_path': None,
    }
    with tempfile.NamedTemporaryFile(
        prefix='code-flow-style-gate-', suffix='.log', delete=False
    ) as log:
        outcome['log_path'] = log.name
        try:
            process = subprocess.Popen(
                entry.command,
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == 'posix',
            )
        except OSError as error:
            outcome['diagnostics'] = f'{entry.command[0]}: {error}'
            return outcome
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            outcome['timed_out'] = True
            if os.name != 'posix':
                process.kill()
        finally:
            try:
                if os.name == 'posix':
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if outcome['timed_out']:
            process.wait()
        outcome['exit_status'] = process.returncode
    if outcome['timed_out']:
        outcome['diagnostics'] = f'{entry.tool} exceeded {timeout:.0f} seconds'
    elif outcome['exit_status']:
        output = Path(log.name).read_text(errors='replace').strip()
        outcome['diagnostics'] = (
            f'{entry.tool} exited {outcome["exit_status"]}\n{output}'
        )
    return outcome


def digest(path):
    if os.path.islink(path):
        return hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def covered_families(tools):
    clean = {
        outcome['tool']
        for outcome in tools
        if outcome.get('exit_status') == 0
        and not outcome.get('timed_out')
        and not outcome.get('diagnostics')
        and not outcome.get('skipped')
    }
    return [
        family
        for family, required in RULE_FAMILY_COVERAGE.items()
        if required and all(tool in clean for tool in required)
    ]


def finalize_record(record, path):
    record['sha256'] = digest(path)
    record['mutated'] = any(outcome['mutated'] for outcome in record['tools'])
    record['covered_families'] = covered_families(record['tools'])


def _build_lint_outcome(
    entry, base_outcome, before_digest, path, check_only, log_bytes=None
):
    outcome = dict(base_outcome)
    if log_bytes is not None:
        outcome['log_path'] = _write_temp_log(log_bytes)
    outcome['mutated'] = digest(path) != before_digest
    if check_only and outcome['mutated']:
        outcome['diagnostics'] = (
            f'{outcome["diagnostics"] or ""}\n{entry.tool} mutated a check-only input'
        ).strip()
    return outcome


def _finalize_expired_targets(targets, shared_state):
    for item in targets:
        with shared_state.lock:
            item.expired = True
            ready = item.ready_to_finalize
        if ready:
            item.record['tools'] = [
                tool for tool in item.record['tools'] if tool is not None
            ]
            finalize_record(item.record, item.path)


def _finish_record(record, path, deferred_targets, shared_state):
    if not deferred_targets:
        finalize_record(record, path)
        return
    should_finalize = True
    with shared_state.lock:
        for target in deferred_targets:
            if not target.attached and not target.expired:
                target.ready_to_finalize = True
                should_finalize = False
    if should_finalize:
        record['tools'] = [tool for tool in record['tools'] if tool is not None]
        finalize_record(record, path)


def _execute_shared_golangci(
    entry, path, cwd, remaining, environment, check_only, targets, shared_state
):
    before_targets = [(item, digest(item.path)) for item in targets]
    before = digest(path)
    outcome = execute(entry, cwd, min(TOOL_TIMEOUT_SECONDS, remaining), environment)
    current_outcome = _build_lint_outcome(entry, outcome, before, path, check_only)
    if not before_targets:
        return current_outcome
    log_path = outcome.get('log_path')
    log_bytes = Path(log_path).read_bytes() if log_path else None
    for item, item_before in before_targets:
        item_outcome = _build_lint_outcome(
            entry, outcome, item_before, item.path, check_only, log_bytes=log_bytes
        )
        with shared_state.lock:
            item.record['tools'][item.slot] = item_outcome
            item.attached = True
            ready = item.ready_to_finalize
        if ready:
            finalize_record(item.record, item.path)
    return current_outcome


def _resolve_entry_run(entry, path, repo, environment, deadline, shared_state):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, 0.0, None, True
    cwd, preflight_error = resolve_tool_working_directory(
        entry, path, repo, environment, remaining, shared_state=shared_state
    )
    if preflight_error is not None:
        return None, remaining, preflight_error, False
    if cwd is None:
        return (
            None,
            remaining,
            {
                'tool': entry.tool,
                'mode': entry.mode,
                'command': entry.command,
                'skipped': True,
                'reason': 'no git HEAD',
                'exit_status': None,
                'timed_out': False,
                'mutated': False,
                'diagnostics': None,
                'log_path': None,
            },
            False,
        )
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, 0.0, None, True
    return cwd, remaining, None, False


def _inode_key(path):
    try:
        stat = os.stat(path)
    except OSError:
        return path.resolve()
    return (stat.st_dev, stat.st_ino)


def _run_entry(
    entry,
    path,
    repo,
    environment,
    deadline,
    check_only,
    record,
    deferred_targets,
    shared_state,
    precomputed=None,
    consumed_precomputed=None,
):
    if check_only and entry.check_command is not None:
        entry = entry._replace(command=entry.check_command)
    if entry.command is None:
        if entry.tool not in record['uncovered']:
            record['uncovered'].append(entry.tool)
        return False
    if precomputed is not None:
        pre_key = (_inode_key(path), entry.tool, entry.mode)
        if pre_key in precomputed:
            outcome = dict(precomputed[pre_key])
            outcome['command'] = list(entry.command)
            if consumed_precomputed is not None:
                if pre_key in consumed_precomputed:
                    outcome['mutated'] = False
                else:
                    consumed_precomputed.add(pre_key)
            record['tools'].append(outcome)
            return False
    key = None
    if (
        shared_state is not None
        and path.suffix == '.go'
        and entry.tool == 'golangci-lint'
    ):
        key = (path.parent, entry.mode, tuple(entry.command))
    cwd, remaining, skip_outcome, exceeded = _resolve_entry_run(
        entry, path, repo, environment, deadline, shared_state
    )
    if cwd is None:
        if key is not None:
            _finalize_expired_targets(
                shared_state.decrement_without_run(key), shared_state
            )
        if skip_outcome is not None:
            record['tools'].append(skip_outcome)
        return exceeded
    if key is not None:
        target, targets = shared_state.claim_or_defer(key, record, path)
        if target is not None:
            deferred_targets.append(target)
            return False
        outcome = _execute_shared_golangci(
            entry, path, cwd, remaining, environment, check_only, targets, shared_state
        )
        record['tools'].append(outcome)
        return False
    before = digest(path)
    outcome = execute(entry, cwd, min(TOOL_TIMEOUT_SECONDS, remaining), environment)
    outcome = _build_lint_outcome(entry, outcome, before, path, check_only)
    if (
        check_only
        and entry.tool in ('goimports', 'gofmt')
        and outcome['exit_status'] == 0
        and not outcome['timed_out']
        and not outcome['mutated']
    ):
        output = Path(outcome['log_path']).read_text(errors='replace').strip()
        if output:
            outcome['diagnostics'] = f'{entry.tool} requires formatting\n{output}'
    record['tools'].append(outcome)
    return False


def run_file(
    path,
    repo,
    environment,
    deadline,
    check_only=False,
    shared_state=None,
    precomputed=None,
    consumed_precomputed=None,
):
    record = {
        'path': display_path(path, repo),
        'sha256': digest(path),
        'mutated': False,
        'tools': [],
        'uncovered': [],
        'covered_families': [],
    }
    ordered = sorted(entries(path, repo), key=lambda entry: entry.mode != MODE_FORMAT)
    deferred_targets = []
    exceeded = False
    for entry in ordered:
        if _run_entry(
            entry,
            path,
            repo,
            environment,
            deadline,
            check_only,
            record,
            deferred_targets,
            shared_state,
            precomputed=precomputed,
            consumed_precomputed=consumed_precomputed,
        ):
            exceeded = True
            break
    _finish_record(record, path, deferred_targets, shared_state)
    return record, exceeded


def display_path(path, repo):
    try:
        return str(path.relative_to(repo))
    except ValueError:
        return str(path)


def group_inputs(paths):
    groups = {}
    for index, path in enumerate(paths):
        identity = _inode_key(path)
        groups.setdefault(identity, []).append((index, path))
    return list(groups.values())


def run_occurrences(
    occurrences,
    repo,
    environment,
    deadline,
    check_only,
    shared_state=None,
    precomputed=None,
):
    records = []
    exceeded = False
    consumed_precomputed = set() if precomputed is not None else None
    for index, path in occurrences:
        record, exceeded = run_file(
            path,
            repo,
            environment,
            deadline,
            check_only,
            shared_state=shared_state,
            precomputed=precomputed,
            consumed_precomputed=consumed_precomputed,
        )
        records.append((index, record))
        if exceeded:
            break
    return records, exceeded


def _is_clean_outcome(outcome):
    return (
        isinstance(outcome, dict)
        and outcome.get('exit_status') == 0
        and not outcome.get('timed_out')
        and not outcome.get('diagnostics')
        and not outcome.get('skipped')
    )


def _is_clean_record(record, allow_golangci=True):
    if not isinstance(record, dict) or record.get('uncovered'):
        return False
    tools = record.get('tools')
    if not isinstance(tools, list):
        return False
    if not allow_golangci and any(
        isinstance(tool, dict) and tool.get('tool') == 'golangci-lint' for tool in tools
    ):
        return False
    return all(_is_clean_outcome(tool) for tool in tools)


def _can_cache_path(path, repo):
    return not any(entry.tool == 'golangci-lint' for entry in entries(path, repo))


def _record_cache_key(repo, rel_path, file_digest, check_only, fingerprint):
    payload = {
        'repo': str(repo),
        'path': rel_path,
        'sha256': file_digest,
        'check_only': bool(check_only),
        'gate_fingerprint': fingerprint,
    }
    encoded = json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _sanitize_cached_record(record):
    copied = copy.deepcopy(record)
    copied['mutated'] = False
    for outcome in copied.get('tools', []):
        if isinstance(outcome, dict):
            outcome['mutated'] = False
            outcome['log_path'] = None
    return copied


def _load_cached_record(cache_dir, key, expected_rel_path, expected_sha256):
    if cache_dir is None:
        return None
    cache_file = cache_dir / f'{key}.json'
    if not cache_file.is_file():
        return None
    try:
        record = json.loads(cache_file.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(record, dict)
        or record.get('path') != expected_rel_path
        or record.get('sha256') != expected_sha256
        or not _is_clean_record(record, allow_golangci=False)
    ):
        return None
    return _sanitize_cached_record(record)


def _store_cached_record(cache_dir, repo, path, record, check_only, fingerprint):
    if (
        cache_dir is None
        or not _is_clean_record(record, allow_golangci=False)
        or not _can_cache_path(path, repo)
    ):
        return
    rel_path = record.get('path')
    file_digest = record.get('sha256')
    if not isinstance(rel_path, str) or not isinstance(file_digest, str):
        return
    key = _record_cache_key(repo, rel_path, file_digest, check_only, fingerprint)
    payload = _sanitize_cached_record(record)
    cache_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.tmp-', suffix='.json', dir=str(cache_dir))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(payload, ensure_ascii=True, sort_keys=True) + '\n')
        os.replace(tmp_name, cache_dir / f'{key}.json')
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _run_batched_entries(uncached_paths, repo, environment, deadline, check_only):
    if len(uncached_paths) < BATCH_MIN_FILES:
        return {}, False
    configured = set(load_tool_config(repo))
    unique_by_inode = {}
    for path in uncached_paths:
        key = _inode_key(path)
        if key not in unique_by_inode:
            unique_by_inode[key] = path
    unique_paths = list(unique_by_inode.values())
    if len(unique_paths) < BATCH_MIN_FILES:
        return {}, False

    batches_by_mode = {MODE_FORMAT: {}, MODE_LINT: {}}
    for path in unique_paths:
        for entry in entries(path, repo):
            if check_only and entry.check_command is not None:
                entry = entry._replace(command=entry.check_command)
            if entry.command is None or entry.tool in configured:
                continue
            allowed = (
                BATCHABLE_FORMAT_TOOLS
                if entry.mode == MODE_FORMAT
                else BATCHABLE_LINT_TOOLS
            )
            if entry.tool not in allowed:
                continue
            if len(entry.command) < 2 or entry.command[-1] != str(path):
                continue
            batch_key = (entry.tool, tuple(entry.command[:-1]))
            batches_by_mode[entry.mode].setdefault(batch_key, []).append(path)

    precomputed = {}
    for mode in (MODE_FORMAT, MODE_LINT):
        for (tool, prefix), group_paths in batches_by_mode[mode].items():
            if len(group_paths) < BATCH_MIN_FILES:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return precomputed, True
            before = {}
            for path in group_paths:
                try:
                    before[path] = digest(path)
                except OSError:
                    before[path] = None
            batch_entry = Entry(mode, tool, [*prefix, *(str(p) for p in group_paths)])
            outcome = execute(
                batch_entry, repo, min(TOOL_TIMEOUT_SECONDS, remaining), environment
            )
            log_path = outcome.get('log_path')
            mutated_map = {}
            any_mutated = False
            for path in group_paths:
                try:
                    changed = before[path] is not None and digest(path) != before[path]
                except OSError:
                    changed = False
                mutated_map[path] = changed
                if changed:
                    any_mutated = True
            clean_batch = (
                outcome.get('exit_status') == 0
                and not outcome.get('timed_out')
                and not outcome.get('diagnostics')
                and not (check_only and any_mutated)
            )
            if clean_batch and check_only and tool == 'shfmt' and log_path:
                try:
                    if Path(log_path).read_text(errors='replace').strip():
                        clean_batch = False
                except OSError:
                    clean_batch = False
            if log_path:
                try:
                    Path(log_path).unlink()
                except OSError:
                    pass
            if not clean_batch:
                continue
            for path in group_paths:
                precomputed[(_inode_key(path), tool, mode)] = {
                    'tool': tool,
                    'mode': mode,
                    'command': [*prefix, str(path)],
                    'exit_status': 0,
                    'timed_out': False,
                    'mutated': mutated_map[path],
                    'diagnostics': None,
                    'log_path': None,
                }
    return precomputed, False


def _apply_ruff_autofix(repo, paths, environment, deadline):
    """Run `ruff check --fix` once; return (mutated paths, report entry or None)."""
    executable = None
    targets = []
    for path in paths:
        if path.suffix != '.py' or path.is_symlink() or not path.is_file():
            continue
        lint = next(
            (
                entry
                for entry in entries(path, repo)
                if entry.tool == 'ruff' and entry.mode == MODE_LINT and entry.command
            ),
            None,
        )
        if lint is not None:
            executable = executable or lint.command[0]
            targets.append(path)
    if not targets:
        return set(), None
    argv = [executable, 'check', '--fix', '--no-cache', *(str(p) for p in targets)]
    budget = (deadline - time.monotonic()) * AUTOFIX_BUDGET_FRACTION
    record = {
        'argv': argv,
        'budget_seconds': round(max(budget, 0.0), 3),
        'exit_status': None,
        'timed_out': False,
        'error': None,
        'mutated': [],
    }
    if budget <= 0:
        record['error'] = 'deadline exhausted before autofix'
        return set(), record
    before = {}
    for target in targets:
        try:
            before[target] = digest(target)
        except OSError:
            pass
    try:
        proc = subprocess.run(
            argv,
            cwd=repo,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=budget,
        )
        record['exit_status'] = proc.returncode
    except subprocess.TimeoutExpired:
        record['timed_out'] = True
    except (OSError, subprocess.SubprocessError) as error:
        record['error'] = str(error)
    mutated = set()
    for target, old_digest in before.items():
        try:
            if digest(target) != old_digest:
                mutated.add(target)
        except OSError:
            pass
    record['mutated'] = sorted(display_path(p, repo) for p in mutated)
    return mutated, record


def run_gate(
    repo,
    paths,
    deadline_seconds=DEADLINE_SECONDS,
    check_only=False,
    cache_dir=None,
    autofix=False,
):
    deadline = time.monotonic() + deadline_seconds
    environment = dict(os.environ, CI='1', NO_COLOR='1', TERM='dumb', PAGER='cat')
    autofix_mutated, autofix_record = (
        _apply_ruff_autofix(repo, paths, environment, deadline)
        if (autofix and not check_only)
        else (set(), None)
    )
    fingerprint = build_gate_fingerprint(repo)
    report = {
        'repo': str(repo),
        'check_only': check_only,
        'deadline_seconds': deadline_seconds,
        'deadline_exceeded': False,
        'rule_family_coverage': RULE_FAMILY_COVERAGE,
        'gate_fingerprint': fingerprint,
        'uncovered': [],
        'files': [],
    }
    collected = []
    uncached_items = []
    if cache_dir is not None:
        cache_dir = Path(cache_dir)
        for index, path in enumerate(paths):
            if _can_cache_path(path, repo):
                try:
                    file_digest = digest(path)
                except OSError:
                    uncached_items.append((index, path))
                    continue
                key = _record_cache_key(
                    repo, display_path(path, repo), file_digest, check_only, fingerprint
                )
                cached = _load_cached_record(
                    cache_dir, key, display_path(path, repo), file_digest
                )
                if cached is not None:
                    collected.append((index, cached))
                    continue
            uncached_items.append((index, path))
    else:
        uncached_items = list(enumerate(paths))

    uncached_paths = [path for _, path in uncached_items]
    precomputed, batch_deadline_exceeded = _run_batched_entries(
        uncached_paths, repo, environment, deadline, check_only
    )
    if batch_deadline_exceeded:
        report['deadline_exceeded'] = True
    shared_state = _build_shared_state(repo, uncached_paths, check_only)
    pending = (
        collections.deque()
        if batch_deadline_exceeded
        else collections.deque(group_inputs(uncached_paths))
    )
    index_by_pos = [index for index, _ in uncached_items]
    with ThreadPoolExecutor(max_workers=GATE_WORKERS) as pool:
        futures = set()

        def submit(group):
            remapped = [(index_by_pos[pos], path) for pos, path in group]
            futures.add(
                pool.submit(
                    run_occurrences,
                    remapped,
                    repo,
                    environment,
                    deadline,
                    check_only,
                    shared_state,
                    precomputed,
                )
            )

        if pending:
            submit(pending.popleft())
        while pending or futures:
            if pending and len(futures) < GATE_WORKERS:
                if time.monotonic() >= deadline:
                    report['deadline_exceeded'] = True
                    pending.clear()
                    continue
                submit(pending.popleft())
                continue
            done, futures = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                records, exceeded = future.result()
                collected.extend(records)
                if exceeded:
                    report['deadline_exceeded'] = True
    if shared_state is not None:
        remaining_targets = shared_state.pop_all_deferred()
        if remaining_targets:
            report['deadline_exceeded'] = True
            _finalize_expired_targets(remaining_targets, shared_state)
    records = dict(collected)
    if cache_dir is not None and not report['deadline_exceeded']:
        for index, path in uncached_items:
            record = records.get(index)
            if record is not None:
                _store_cached_record(
                    cache_dir, repo, path, record, check_only, fingerprint
                )
    report['files'] = []
    uncovered = set()
    for index in range(len(paths)):
        if index not in records:
            break
        record = records[index]
        if paths[index] in autofix_mutated:
            record = dict(record, mutated=True)
        report['files'].append(record)
        uncovered.update(record.get('uncovered', ()))
    if autofix_mutated:
        report['mutated'] = True
    if autofix_record is not None:
        report['autofix'] = autofix_record
    report['uncovered'] = sorted(uncovered)
    return report


def _resolve_repo_candidate(repo, name, require_exists=True):
    path = Path(name)
    if not path.is_absolute():
        path = repo / path
    resolved = path.resolve()
    if not resolved.is_relative_to(repo):
        raise ValueError(f'file is outside --repo: {name}')
    if path.is_symlink() and resolved.is_dir():
        return Path(os.path.abspath(path))
    if resolved.is_file():
        return resolved
    if not require_exists and not os.path.lexists(path):
        return None
    raise ValueError(f'not a file: {name}')


def resolve_files(repo, names):
    repo = repo.resolve(strict=True)
    return [_resolve_repo_candidate(repo, name, require_exists=True) for name in names]


def _resolve_existing_files(repo, names):
    repo = repo.resolve(strict=True)
    paths = []
    for name in names:
        candidate = _resolve_repo_candidate(repo, name, require_exists=False)
        if candidate is not None:
            paths.append(candidate)
    return paths


def _read_files_from(path):
    message = '--files-from must carry a JSON list of file paths'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(message) from error
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError(message)
    return data


def _write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix='.tmp-', suffix='.json', dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(
                json.dumps(data, ensure_ascii=True, sort_keys=True, indent=2) + '\n'
            )
        os.replace(tmp_name, path)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _verified_records_from_reports(report_paths, repo, current_fingerprint, check_only):
    verified = {}
    mutated = False
    for report_path in report_paths:
        if not report_path.is_file():
            continue
        try:
            data = json.loads(report_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            not isinstance(data, dict)
            or data.get('deadline_exceeded')
            or data.get('gate_fingerprint') != current_fingerprint
            or bool(data.get('check_only')) != bool(check_only)
        ):
            continue
        files = data.get('files')
        if not isinstance(files, list):
            continue
        if data.get('mutated'):
            mutated = True
        for record in files:
            if not _is_clean_record(record, allow_golangci=True):
                continue
            rel_path = record.get('path')
            sha256 = record.get('sha256')
            if not isinstance(rel_path, str) or not isinstance(sha256, str):
                continue
            target = repo / rel_path
            try:
                resolved = target.resolve()
                if not resolved.is_relative_to(repo):
                    continue
                current_digest = digest(
                    Path(os.path.abspath(target))
                    if target.is_symlink() and resolved.is_dir()
                    else resolved
                )
            except OSError:
                continue
            if current_digest == sha256:
                verified[rel_path] = copy.deepcopy(record)
    return verified, mutated


def merge_gate(
    repo,
    names,
    report_paths,
    check_only=False,
    cache_dir=None,
    output_path=None,
    autofix=False,
):
    repo = repo.resolve(strict=True)
    if not repo.is_dir():
        raise ValueError(f'--repo must be a directory: {repo}')
    fingerprint = build_gate_fingerprint(repo)
    existing_paths = _resolve_existing_files(repo, names)
    if not existing_paths:
        return {
            'repo': str(repo),
            'skipped': True,
            'check_only': check_only,
            'deadline_seconds': DEADLINE_SECONDS,
            'deadline_exceeded': False,
            'rule_family_coverage': RULE_FAMILY_COVERAGE,
            'gate_fingerprint': fingerprint,
            'mutated': False,
            'uncovered': [],
            'files': [],
        }

    verified, prior_mutated = _verified_records_from_reports(
        report_paths, repo, fingerprint, check_only
    )
    missing_paths = [
        path for path in existing_paths if display_path(path, repo) not in verified
    ]
    fresh_by_path = {}
    deadline_exceeded = False
    if missing_paths:
        fresh_report = run_gate(
            repo,
            missing_paths,
            check_only=check_only,
            cache_dir=cache_dir,
            autofix=autofix,
        )
        deadline_exceeded = bool(fresh_report.get('deadline_exceeded'))
        for record in fresh_report.get('files', []):
            fresh_by_path[record['path']] = record

    merged_files = []
    uncovered = set()
    for path in existing_paths:
        rel_path = display_path(path, repo)
        record = fresh_by_path.get(rel_path) or verified.get(rel_path)
        if record is None:
            continue
        merged_files.append(record)
        uncovered.update(record.get('uncovered', ()))

    mutated = prior_mutated or any(
        bool(record.get('mutated')) for record in merged_files
    )
    report = {
        'repo': str(repo),
        'check_only': check_only,
        'deadline_seconds': DEADLINE_SECONDS,
        'deadline_exceeded': deadline_exceeded,
        'rule_family_coverage': RULE_FAMILY_COVERAGE,
        'gate_fingerprint': fingerprint,
        'mutated': mutated,
        'uncovered': sorted(uncovered),
        'files': merged_files,
    }
    if output_path is not None and merged_files:
        _write_json_atomic(output_path, report)
    return report


def seed_clean_file_record(path, repo, cache_dir, executed_commands):
    if cache_dir is None or os.environ.get('AGENTS_STYLE_GATE_CACHE') == 'off':
        return False
    repo_path = Path(repo).resolve()
    target = Path(path).resolve()
    if not target.is_relative_to(repo_path) or not target.is_file():
        return False
    expected_entries = list(entries(target, repo_path))
    if not expected_entries or any(
        entry.command is None or entry.tool == 'golangci-lint'
        for entry in expected_entries
    ):
        return False
    ran_set = {tuple(cmd) for cmd in executed_commands}
    if not all(tuple(entry.command) in ran_set for entry in expected_entries):
        return False
    rel_path = display_path(target, repo_path)
    fingerprint = build_gate_fingerprint(repo_path)
    tools = [
        {
            'tool': entry.tool,
            'mode': entry.mode,
            'command': list(entry.command),
            'exit_status': 0,
            'timed_out': False,
            'mutated': False,
            'diagnostics': None,
            'log_path': None,
        }
        for entry in expected_entries
    ]
    record = {
        'path': rel_path,
        'sha256': digest(target),
        'mutated': False,
        'tools': tools,
        'uncovered': [],
        'covered_families': covered_families(tools),
    }
    _store_cached_record(Path(cache_dir), repo_path, target, record, False, fingerprint)
    return True


def parse_args(argv):
    effective_argv = sys.argv[1:] if argv is None else list(argv)
    if effective_argv and effective_argv[0] == 'merge':
        parser = Parser(
            description='Merge verified step style-gate reports and re-run only missing or stale files.'
        )
        parser.add_argument('--repo', type=Path, required=True)
        parser.add_argument('--files-from', type=Path, required=True)
        parser.add_argument('--check-only', action='store_true')
        parser.add_argument('--autofix', action='store_true')
        parser.add_argument('--cache-dir', type=Path)
        parser.add_argument('--no-cache', action='store_true')
        parser.add_argument('--output', type=Path)
        parser.add_argument('reports', nargs='*')
        args = parser.parse_args(effective_argv[1:])
        raw_cache = (
            None
            if args.no_cache
            else (args.cache_dir or os.environ.get('AGENTS_STYLE_GATE_CACHE_DIR'))
        )
        return {
            'mode': 'merge',
            'repo': args.repo,
            'names': _read_files_from(args.files_from),
            'reports': [Path(item) for item in args.reports],
            'check_only': args.check_only,
            'autofix': bool(args.autofix and not args.check_only),
            'cache_dir': Path(raw_cache) if raw_cache else None,
            'output': args.output,
        }

    parser = Parser(
        description='Run the formatter/linter table over a scoped file list. A repository may pin tools in a .style-gate.json config at its root.'
    )
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--files-from', type=Path)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--autofix', action='store_true')
    parser.add_argument('--fingerprint', action='store_true')
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('files', nargs='*')
    args = parser.parse_args(effective_argv)
    if args.fingerprint:
        return {
            'mode': 'fingerprint',
            'repo': args.repo,
        }
    names = list(args.files)
    if args.files_from is not None:
        names.extend(_read_files_from(args.files_from))
    if not names:
        raise ValueError('at least one file argument or --files-from entry is required')
    raw_cache = (
        None
        if args.no_cache
        else (args.cache_dir or os.environ.get('AGENTS_STYLE_GATE_CACHE_DIR'))
    )
    return {
        'mode': 'run',
        'repo': args.repo,
        'names': names,
        'check_only': args.check_only,
        'autofix': bool(args.autofix and not args.check_only),
        'cache_dir': Path(raw_cache) if raw_cache else None,
    }


def _record_run(status, started):
    _metrics.record_run('style-gate', status, started, __file__)


def main(argv=None):
    try:
        parsed = parse_args(argv)
        repo = parsed['repo'].resolve(strict=True)
        if not repo.is_dir():
            raise ValueError(f'--repo must be a directory: {repo}')
        mode = parsed['mode']
        if mode == 'fingerprint':
            report = build_gate_fingerprint(repo)
            code = 0
        elif mode == 'merge':
            report = merge_gate(
                repo,
                parsed['names'],
                parsed['reports'],
                check_only=parsed['check_only'],
                cache_dir=parsed['cache_dir'],
                output_path=parsed['output'],
                autofix=parsed.get('autofix', False),
            )
            diagnostics = [
                outcome['diagnostics']
                for record in report['files']
                for outcome in record['tools']
                if outcome.get('diagnostics')
            ]
            code = int(bool(diagnostics) or report['deadline_exceeded'])
        else:
            paths = resolve_files(repo, parsed['names'])
            report = run_gate(
                repo,
                paths,
                check_only=parsed['check_only'],
                cache_dir=parsed['cache_dir'],
                autofix=parsed.get('autofix', False),
            )
            diagnostics = [
                outcome['diagnostics']
                for record in report['files']
                for outcome in record['tools']
                if outcome.get('diagnostics')
            ]
            code = int(bool(diagnostics) or report['deadline_exceeded'])
    except (OSError, ValueError) as error:
        report = {'error': str(error)}
        code = 2
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2))
    return code


if __name__ == '__main__':
    started = time.monotonic()
    status = 'fail'
    try:
        code = main()
    except SystemExit as exit_request:
        code = exit_request.code
        status = 'ok' if not exit_request.code else 'fail'
        raise
    else:
        status = 'ok' if not code else 'fail'
    finally:
        _record_run(status, started)
    sys.exit(code)
