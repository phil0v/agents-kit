import concurrent.futures
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

import markdown_fences
from repository import repository_identity, run_git

from .manifest_core import load_json_arg
from .worktree import (
    active_worktree_path,
    cleanup_review_worktree,
    create_review_worktree,
)

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
FLOW_SCRIPT = str(SCRIPTS_DIR / 'flow.py')
RUN_CHECK_SCRIPT = str(SCRIPTS_DIR / 'run-check.py')
CLOSEOUT_MODES = ('fast', 'standard', 'thorough')
DEFAULT_CLOSEOUT_MODE = 'standard'
ASYNC_CHECK_STALE_SECONDS = 360
INGEST_CHECK_WAIT_SECONDS = 10
AUTO_CHECK_SIGNAL_KEYS = ('sync_required', 'sync_argv', 'uncovered_paths')


def _utc_now():
    return datetime.now(timezone.utc)


def _format_utc(value):
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _parse_utc(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = f'{text[:-1]}+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _flow_argv(subcommand, *extra):
    return [sys.executable, FLOW_SCRIPT, subcommand, *extra]


def _record_last_action(state, action, next_step=None):
    state['last_action'] = {
        'action': action,
        'next': next_step,
    }


def _next_flow(command, run_dir, *extra, **fields):
    payload = {
        'command': command,
        'argv': _flow_argv(command, '--run-dir', str(run_dir), *extra),
    }
    payload.update(fields)
    return payload


def _default_cache_dir(env_var, subdir, fallback_dir):
    raw_env = os.environ.get(env_var)
    if raw_env:
        return str(Path(raw_env).expanduser())
    candidate = Path.home() / '.cache' / 'agents-kit' / subdir
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return str(candidate)
    except OSError:
        return str(fallback_dir)


def _repo_verdicts_cache_path(repo_root, fallback_dir=None):
    cache_dir = _default_cache_dir(
        'AGENTS_PRIOR_VERDICTS_DIR',
        'prior-verdicts',
        fallback_dir or (Path(tempfile.gettempdir()) / 'agents-kit-prior-verdicts'),
    )
    repo_hash = hashlib.sha256(str(repo_root).encode('utf-8')).hexdigest()[:16]
    return Path(cache_dir) / f'{repo_hash}.json'


def _next_run_check(repo, run_id, then=None, run_dir=None):
    argv = [
        sys.executable,
        RUN_CHECK_SCRIPT,
        '--cwd',
        repo,
        '--run-id',
        run_id,
    ]
    cache_dir = None
    if run_dir is not None:
        cache_dir = _default_cache_dir(
            'AGENTS_CHECK_CACHE_DIR',
            'checks',
            Path(run_dir) / 'check-cache',
        )
        argv.extend(['--cache-dir', cache_dir])
    argv.extend(['--', '<check argv>'])
    payload = {
        'command': 'run-check',
        'argv': argv,
    }
    if then is not None:
        payload['then'] = then
    return payload


LOCKFILE_CHECKS = {
    'composer.lock': ['composer', 'validate', '--no-check-publish'],
    'package-lock.json': [
        'npm',
        'install',
        '--package-lock-only',
        '--dry-run',
        '--no-audit',
        '--no-fund',
    ],
    'yarn.lock': ['yarn', 'install', '--immutable'],
    'pnpm-lock.yaml': ['pnpm', 'install', '--frozen-lockfile'],
    'bun.lockb': ['bun', 'install', '--dry-run'],
    'Cargo.lock': ['cargo', 'metadata', '--locked', '--offline'],
    'go.sum': ['go', 'mod', 'verify'],
    'poetry.lock': ['poetry', 'check', '--lock'],
    'Pipfile.lock': ['pipenv', 'verify'],
    'uv.lock': ['uv', 'lock', '--check', '--offline'],
    'flake.lock': None,
}


def run_script(script_name, args, env=None):
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged_env,
    )


def _parse_check_spec(spec):
    if isinstance(spec, list):
        argv = spec
    elif isinstance(spec, str) and spec.strip():
        stripped = spec.lstrip()
        if stripped.startswith(('[', '@')):
            argv = load_json_arg(spec, '--check')
        else:
            argv = shlex.split(spec)
    else:
        raise ValueError('--check must be a non-empty command string or JSON argv list')
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(part, str) and part for part in argv)
    ):
        raise ValueError(f'--check must resolve to a non-empty string argv: {spec!r}')
    return argv


def select_auto_checks(repo, paths, run_env=None):
    if not paths:
        return {
            'checks': [],
            'sync_required': False,
            'sync_argv': None,
            'uncovered_paths': [],
        }
    with tempfile.NamedTemporaryFile(
        mode='w', suffix='.json', prefix='.selector-', delete=False, encoding='utf-8'
    ) as tmp:
        json.dump(list(paths), tmp)
        tmp_path = tmp.name
    try:
        proc = run_script(
            'test-selector.py',
            ['--repo', repo, '--files-from', f'@{tmp_path}'],
            env=run_env,
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    if proc.returncode != 0:
        raise ValueError(f'test-selector.py failed: {proc.stdout or proc.stderr}')
    payload = json.loads(proc.stdout)
    return {
        'checks': list(payload.get('checks') or []),
        'sync_required': bool(payload.get('sync_required')),
        'sync_argv': payload.get('sync_argv'),
        'uncovered_paths': list(payload.get('uncovered_paths') or []),
    }


def auto_check_signals(selection):
    return {key: selection[key] for key in AUTO_CHECK_SIGNAL_KEYS}


def launch_async_checks(repo, run_id, run_dir, state, check_specs, run_env=None):
    if not check_specs:
        return []
    parsed = [_parse_check_spec(spec) for spec in check_specs]
    cache_dir = _default_cache_dir(
        'AGENTS_CHECK_CACHE_DIR',
        'checks',
        Path(run_dir) / 'check-cache',
    )
    merged_env = os.environ.copy()
    if run_env:
        merged_env.update(run_env)
    merged_env.setdefault('TMPDIR', str(run_dir))

    pending = state.setdefault('async_checks', [])
    base_idx = len(pending)
    round_num = state.get('round', 0)
    launched = []
    for offset, cmd_argv in enumerate(parsed):
        check_id = f'r{round_num}-c{base_idx + offset + 1}'
        result_path = Path(run_dir) / f'async-check-{check_id}.json'
        if result_path.exists():
            result_path.unlink()
        proc = subprocess.Popen(
            [
                sys.executable,
                RUN_CHECK_SCRIPT,
                '--cwd',
                repo,
                '--run-id',
                run_id,
                '--cache-dir',
                cache_dir,
                '--output',
                str(result_path),
                '--',
                *cmd_argv,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=merged_env,
            start_new_session=(os.name == 'posix'),
        )
        entry = {
            'id': check_id,
            'command': cmd_argv,
            'result_path': str(result_path),
            'pid': proc.pid,
            'launched_at': time.time(),
            'round': round_num,
        }
        pending.append(entry)
        launched.append(entry)
    return launched


def _pid_running(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _async_check_alive(item):
    launched_at = item.get('launched_at')
    if (
        isinstance(launched_at, (int, float))
        and time.time() - launched_at > ASYNC_CHECK_STALE_SECONDS
    ):
        return False
    return _pid_running(item.get('pid'))


def collect_async_checks(run_dir, state, timeout=120):
    pending = list(state.get('async_checks') or [])
    if not pending:
        return [], []
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
    while True:
        all_done = all(
            Path(item['result_path']).is_file() or not _async_check_alive(item)
            for item in pending
        )
        if all_done or (deadline is not None and time.monotonic() >= deadline):
            break
        time.sleep(0.05)

    collected = []
    launch_rounds = []
    still_pending = []
    for item in pending:
        res_file = Path(item['result_path'])
        if res_file.is_file():
            try:
                payload = json.loads(res_file.read_text(encoding='utf-8'))
                if isinstance(payload, dict) and 'exit_status' in payload:
                    collected.append(payload)
                    launch_rounds.append(item.get('round'))
                    continue
            except (OSError, ValueError):
                pass
        if _async_check_alive(item):
            still_pending.append(item)
        else:
            collected.append(
                {
                    'command': item.get('command') or [],
                    'exit_status': 2,
                    'log_path': '',
                }
            )
            launch_rounds.append(item.get('round'))
    state['async_checks'] = still_pending
    if collected:
        merged = _merge_check_results(state, collected)
        rounds = state.get('rounds') or {}
        for item, launch_round in zip(merged, launch_rounds):
            target_round = (launch_round or 0) + 1
            if not (rounds.get(str(target_round)) or {}).get('closed'):
                _record_round_checks(state, target_round, [item])
    return collected, still_pending


_TERMINAL_WORKTREE_ACTIONS = frozenset({'checks_and_ready', 'mutation_detected'})


def _is_terminal_worktree_state(state):
    if state.get('pending_worktree_cleanup'):
        return True
    action = (state.get('last_action') or {}).get('action')
    return action in _TERMINAL_WORKTREE_ACTIONS or (
        isinstance(action, str) and action.startswith('stop_')
    )


def _cleanup_worktree_if_active(state):
    wt = state.get('review_worktree')
    is_active = active_worktree_path(state) is not None or (
        isinstance(wt, dict) and wt.get('active')
    )
    if not is_active:
        state.pop('pending_worktree_cleanup', None)
        return None
    if state.get('async_checks'):
        state['pending_worktree_cleanup'] = True
        return None
    state.pop('pending_worktree_cleanup', None)
    return cleanup_review_worktree(state)


def cmd_collect_checks(args):
    run_dir, state_path, _ = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    collected, still_pending = collect_async_checks(
        run_dir, state, timeout=getattr(args, 'timeout', 120)
    )
    if not still_pending and _is_terminal_worktree_state(state):
        _cleanup_worktree_if_active(state)
    _write_json(state_path, state)
    failed = [c for c in collected if c.get('exit_status', 0) != 0]
    out = {
        'status': 'pending' if still_pending else 'ok',
        'collected': collected,
        'pending': still_pending,
        'failed_checks': failed,
    }
    if state.get('review_worktree') is not None:
        out['review_worktree'] = state['review_worktree']
    return out


def execute_check_specs(
    repo, run_id, run_dir, state, check_specs, async_mode, run_env=None
):
    if not check_specs:
        return [], []
    if async_mode:
        launched = launch_async_checks(
            repo, run_id, run_dir, state, check_specs, run_env=run_env
        )
        return [], launched
    inline = run_inline_checks(repo, run_id, run_dir, check_specs, run_env=run_env)
    return record_engine_checks(state, inline), []


def resolve_baseline_commit(repo, baseline):
    ref = 'HEAD' if baseline in (None, '--cached') else baseline
    try:
        return run_git(repo, 'rev-parse', '--verify', f'{ref}^{{commit}}').strip()
    except ValueError:
        return None


def verdicts_for_baseline(loaded, baseline_commit):
    if not baseline_commit or not isinstance(loaded, dict):
        return {}
    if loaded.get('baseline_commit') != baseline_commit:
        return {}
    verdicts = loaded.get('verdicts')
    return verdicts if isinstance(verdicts, dict) else {}


def run_inline_checks(repo, run_id, run_dir, check_specs, run_env=None):
    if not check_specs:
        return []
    parsed = [_parse_check_spec(spec) for spec in check_specs]
    cache_dir = _default_cache_dir(
        'AGENTS_CHECK_CACHE_DIR',
        'checks',
        Path(run_dir) / 'check-cache',
    )
    merged_env = dict(run_env or {})
    merged_env.setdefault('TMPDIR', str(run_dir))

    def _run_one(cmd_argv):
        proc = run_script(
            'run-check.py',
            [
                '--cwd',
                repo,
                '--run-id',
                run_id,
                '--cache-dir',
                cache_dir,
                '--',
                *cmd_argv,
            ],
            env=merged_env,
        )
        if proc.returncode == 2:
            raise ValueError(
                f'run-check.py failed for {cmd_argv!r}: {proc.stdout or proc.stderr}'
            )
        try:
            payload = json.loads(proc.stdout)
        except ValueError as exc:
            raise ValueError(
                f'invalid run-check.py output for {cmd_argv!r}: {proc.stdout or proc.stderr}'
            ) from exc
        if not isinstance(payload, dict) or 'exit_status' not in payload:
            raise ValueError(f'incomplete run-check.py result for {cmd_argv!r}')
        return payload

    if len(parsed) == 1:
        return [_run_one(parsed[0])]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(parsed))) as pool:
        return list(pool.map(_run_one, parsed))


def sha256_file(path):
    target = Path(path)
    if os.path.islink(target):
        return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _write_json(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=True, indent=2, sort_keys=True) + '\n'
    fd, tmp_name = tempfile.mkstemp(
        prefix='.tmp-', suffix='.json', dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(payload)
        os.replace(tmp_name, target)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json(path, label='file'):
    target = Path(path)
    if not target.is_file():
        raise ValueError(f'missing {label}: {target}')
    try:
        return json.loads(target.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'invalid {label} {target}: {error}') from error


def _normalize_repo_path(path, allow_external=False):
    if not isinstance(path, str) or not path or '\0' in path:
        raise ValueError(f'invalid repository path: {path!r}')
    cleaned = path.strip()
    if allow_external and os.path.isabs(cleaned):
        return cleaned
    while cleaned.startswith('./'):
        cleaned = cleaned[2:]
    parts = cleaned.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'invalid repository path: {path!r}')
    return '/'.join(parts)


def discover_generated_paths(repo):
    repo_path = Path(repo)
    patterns = []
    for filename in ('CLAUDE.md', 'AGENTS.md'):
        doc = repo_path / filename
        if not doc.is_file():
            continue
        lines = doc.read_text(encoding='utf-8', errors='replace').splitlines()
        in_section = False
        for _, line in markdown_fences.unfenced_lines(lines):
            stripped = line.strip()
            if re.match(r'^#{1,6}\s+', stripped):
                heading = re.sub(r'^#{1,6}\s+', '', stripped).strip().lower()
                if in_section:
                    break
                if heading == 'generated paths':
                    in_section = True
                continue
            if not in_section or not stripped:
                continue
            match = re.match(r'^[-*]\s+(.+)$', stripped)
            if not match:
                continue
            item = match.group(1).strip()
            if item.startswith('`') and '`' in item[1:]:
                pattern = item[1 : item.index('`', 1)].strip()
            else:
                pattern = item.split()[0].strip('`')
            if pattern and pattern not in patterns:
                patterns.append(pattern)
    return patterns


def _is_terminal_evidence(path):
    parts = path.split('/')
    if parts[0] == 'plans':
        if len(parts) >= 3 and parts[1] == 'archive':
            return True
        if len(parts) >= 4 and parts[2] == 'archive':
            return True
    if (
        len(parts) >= 4
        and parts[0] == 'openspec'
        and parts[1] == 'changes'
        and parts[2] == 'archive'
    ):
        return True
    return False


SCOPE_DEFAULTS_PATH = Path(__file__).resolve().with_name('scope-defaults.json')


def _load_scope_defaults():
    if not SCOPE_DEFAULTS_PATH.is_file():
        return [], []
    try:
        data = json.loads(SCOPE_DEFAULTS_PATH.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return [], []
    return list(data.get('exclude') or []), list(data.get('secret_paths') or [])


def _match_scope_pattern(path, pattern):
    clean = pattern.strip()
    if not clean:
        return False
    anchored = clean.startswith('/')
    if anchored:
        clean = clean.lstrip('/')
    unrooted = False
    if not anchored and clean.startswith('**/'):
        unrooted = True
        clean = clean[3:]
    dir_only = clean.endswith('/')
    if dir_only:
        clean = clean.rstrip('/')
    parts = path.split('/')
    basename = parts[-1]
    if dir_only:
        if anchored:
            return path == clean or path.startswith(clean + '/')
        if '/' in clean:
            return (
                path == clean
                or path.startswith(clean + '/')
                or (unrooted and ('/' + clean + '/') in ('/' + path))
            )
        return any(part == clean for part in parts[:-1])
    if anchored:
        return fnmatch.fnmatch(path, clean)
    if '/' in clean:
        return fnmatch.fnmatch(path, clean) or (
            unrooted and fnmatch.fnmatch(path, '**/' + clean)
        )
    return fnmatch.fnmatch(basename, clean) or any(
        fnmatch.fnmatch(part, clean) for part in parts[:-1]
    )


def _matches_secret_patterns(path, secret_patterns):
    matched = False
    for raw_pattern in secret_patterns:
        negated = raw_pattern.startswith('!')
        pattern = raw_pattern[1:] if negated else raw_pattern
        if _match_scope_pattern(path, pattern):
            matched = not negated
    return matched


def classify_exclusions(repo, paths):
    default_excludes, secret_patterns = _load_scope_defaults()
    patterns = discover_generated_paths(repo)
    terminal = []
    generated = []
    blocked_secrets = []
    active = []
    lockfile_checks = []
    for path in sorted({_normalize_repo_path(p) for p in paths}):
        if _matches_secret_patterns(path, secret_patterns):
            blocked_secrets.append(path)
            continue
        if _is_terminal_evidence(path):
            terminal.append(path)
            continue
        basename = path.rsplit('/', 1)[-1]
        is_lockfile = basename in LOCKFILE_CHECKS
        matches_repo_pattern = any(
            fnmatch.fnmatch(path, pattern)
            or ('/' not in pattern and fnmatch.fnmatch(basename, pattern))
            for pattern in patterns
        )
        matches_default_exclude = any(
            _match_scope_pattern(path, pattern)
            for pattern in default_excludes
            if not pattern.startswith('!')
        )
        if is_lockfile or matches_repo_pattern or matches_default_exclude:
            generated.append(path)
            if is_lockfile and LOCKFILE_CHECKS[basename] is not None:
                lockfile_checks.append(
                    {'path': path, 'argv': list(LOCKFILE_CHECKS[basename])}
                )
            continue
        active.append(path)
    return {
        'active': active,
        'terminal_evidence': terminal,
        'generated': generated,
        'blocked_secrets': blocked_secrets,
        'excluded': sorted(set(terminal) | set(generated) | set(blocked_secrets)),
        'lockfile_checks': lockfile_checks,
    }


def discover_uncommitted_scope(repo):
    raw = run_git(repo, 'status', '--porcelain', '-z', '-uall', text=False)
    paths = set()
    tokens = raw.split(b'\0')
    index = 0
    while index < len(tokens):
        entry = tokens[index]
        index += 1
        if not entry:
            continue
        decoded = os.fsdecode(entry)
        if len(decoded) < 4:
            continue
        status = decoded[:2]
        path = decoded[3:]
        if path:
            paths.add(_normalize_repo_path(path))
        if ('R' in status or 'C' in status) and index < len(tokens):
            old_path = os.fsdecode(tokens[index])
            index += 1
            if old_path:
                paths.add(_normalize_repo_path(old_path))
    return sorted(paths)


def _valid_harnesses():
    result = run_script('role-profile.py', ['--list-harnesses'])
    if result.returncode != 0:
        raise ValueError(f'role-profile.py failed: {result.stderr or result.stdout}')
    payload = json.loads(result.stdout)
    return set(payload['harnesses']) | {'agentic'}


def _head_exists(repo):
    try:
        run_git(repo, 'rev-parse', '--verify', 'HEAD')
    except ValueError:
        return False
    return True


def _state_paths(run_dir):
    root = Path(run_dir).resolve()
    return root, root / 'flow-state.json', root / 'dispositions.json'


def _load_dispositions(dispositions_path):
    data = _read_json(dispositions_path, 'dispositions.json')
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        raise ValueError('malformed dispositions.json')
    return data


def _validate_acceptance(raw_acceptance):
    if not isinstance(raw_acceptance, list):
        raise ValueError('--acceptance must be a JSON list')
    seen_ids = set()
    validated = []
    for entry in raw_acceptance:
        if not isinstance(entry, dict):
            raise ValueError('each --acceptance item must be a JSON object')
        for field in ('id', 'text', 'source'):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'acceptance item missing non-empty string {field}')
        criterion_id = entry['id']
        if criterion_id in seen_ids:
            raise ValueError(f'duplicate acceptance criterion id: {criterion_id}')
        seen_ids.add(criterion_id)

        normalized_entry = dict(entry)
        group = entry.get('group')
        if group is not None:
            if isinstance(group, list):
                if not group or not all(
                    isinstance(g, str) and g.strip() for g in group
                ):
                    raise ValueError(
                        f'acceptance item {criterion_id}: group list must contain non-empty strings'
                    )
            elif not isinstance(group, str) or not group.strip():
                raise ValueError(
                    f'acceptance item {criterion_id}: group must be a non-empty string'
                )

        paths = entry.get('paths')
        if paths is not None:
            if not isinstance(paths, list) or not paths:
                raise ValueError(
                    f'acceptance item {criterion_id}: paths must be a non-empty list'
                )
            normalized_entry['paths'] = [_normalize_repo_path(path) for path in paths]

        evidence = entry.get('evidence')
        if evidence is not None and (
            not isinstance(evidence, list)
            or not all(isinstance(item, str) and item.strip() for item in evidence)
        ):
            raise ValueError(
                f'acceptance item {criterion_id}: '
                f'evidence must be a list of non-empty strings'
            )

        validated.append(normalized_entry)
    return validated


def _unevaluated_acceptance(acceptance):
    return [
        entry
        for entry in (acceptance or [])
        if isinstance(entry, dict) and not entry.get('evidence')
    ]


def _acceptance_pinned_paths(acceptance):
    pinned = set()
    for entry in _unevaluated_acceptance(acceptance):
        for path in entry.get('paths') or ():
            pinned.add(path)
    return pinned


def _normalize_added_arg(raw_added):
    if isinstance(raw_added, list):
        return {path: 'added during fix' for path in raw_added}
    return raw_added


def _validate_check_results(raw):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError('--check-results must be a JSON list')
    validated = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError('each check result must be a JSON object')
        if 'command' not in entry or 'exit_status' not in entry:
            raise ValueError('each check result requires command and exit_status')
        exit_status = entry['exit_status']
        if not isinstance(exit_status, int) or isinstance(exit_status, bool):
            raise ValueError('check result exit_status must be an integer')
        log_path = entry.get('log_path') or ''
        log_sha256 = ''
        if log_path:
            try:
                log_sha256 = sha256_file(log_path)
            except OSError as exc:
                raise ValueError(f'check result log is unreadable: {log_path}') from exc
            claimed = entry.get('log_sha256')
            if claimed and claimed != log_sha256:
                raise ValueError(f'check result log_sha256 mismatch: {log_path}')
        item = {
            'command': entry['command'],
            'exit_status': exit_status,
            'log_path': log_path,
            'log_sha256': log_sha256,
            'cached': bool(entry.get('cached', False)),
        }
        if entry.get('timed_out'):
            item['timed_out'] = True
        if isinstance(entry.get('cwd'), str):
            item['cwd'] = entry['cwd']
        started_ns = entry.get('started_ns')
        if isinstance(started_ns, int) and not isinstance(started_ns, bool):
            item['started_ns'] = started_ns
        validated.append(item)
    return validated


def is_failed_check(item):
    return item.get('exit_status') != 0 or bool(item.get('timed_out'))


def check_started_after(item, since_ns):
    """Return True when the check log still hashes to its recorded value and the check run started after since_ns."""
    log_path = item.get('log_path')
    started_ns = item.get('started_ns')
    if not log_path or not item.get('log_sha256') or not isinstance(started_ns, int):
        return False
    try:
        return sha256_file(log_path) == item['log_sha256'] and started_ns > since_ns
    except OSError:
        return False


def _merge_check_results(state, raw_check_results):
    incoming_checks = _validate_check_results(raw_check_results)
    existing_checks = state.setdefault('check_results', [])
    seen_cmds = {
        (json.dumps(item.get('command')), item.get('log_path'))
        for item in existing_checks
    }
    for item in incoming_checks:
        key = (json.dumps(item.get('command')), item.get('log_path'))
        if key not in seen_cmds:
            existing_checks.append(item)
            seen_cmds.add(key)
    return incoming_checks


def pending_check_round(state):
    """Return the round whose review covers the current fix delta: the open round, else the next one."""
    round_num = state.get('round', 0)
    current = (state.get('rounds') or {}).get(str(round_num))
    if current is not None and not current.get('closed'):
        return round_num
    return round_num + 1


def _record_round_checks(state, target_round, items):
    state.setdefault('round_checks', {}).setdefault(str(target_round), []).extend(items)


def record_engine_checks(state, raw_check_results):
    """Merge check results the engine ran and record them for the round that reviews the current delta."""
    merged = _merge_check_results(state, raw_check_results)
    _record_round_checks(state, pending_check_round(state), merged)
    return merged


def round_check_failures(state, round_num):
    """Return the failed checks of round_num; a later result of the same command clears an earlier one."""
    latest = {}
    for item in (state.get('round_checks') or {}).get(str(round_num)) or ():
        latest[json.dumps(item.get('command'))] = item
    return [item for item in latest.values() if is_failed_check(item)]


def _apply_added_paths(state, raw_added):
    raw_added = _normalize_added_arg(raw_added)
    if not isinstance(raw_added, dict):
        raise ValueError('--added must be a JSON object mapping path to reason')
    excluded_set = set(state['excluded'])
    original_set = set(state['original_scope'])
    validated = []
    for raw_path, reason in raw_added.items():
        normalized_path = _normalize_repo_path(raw_path)
        if normalized_path in excluded_set:
            raise ValueError(f'added path is in excluded set: {normalized_path}')
        if normalized_path in original_set:
            raise ValueError(
                f'added path is already in original_scope: {normalized_path}'
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f'added path requires a non-empty reason: {normalized_path}'
            )
        validated.append((normalized_path, reason))
    for normalized_path, reason in validated:
        state['added_paths'][normalized_path] = reason
        if normalized_path not in state['round_scope']:
            state['round_scope'].append(normalized_path)
    state['round_scope'].sort()


def _role_profile_module():
    import importlib.util

    module_name = '_flow_init_role_profile'
    mod = sys.modules.get(module_name)
    if mod is None:
        source = SCRIPTS_DIR / 'role-profile.py'
        spec = importlib.util.spec_from_file_location(module_name, source)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = mod
        spec.loader.exec_module(mod)
    return mod


def _parse_supported_efforts(raw):
    if raw is None:
        return None
    mod = _role_profile_module()
    if mod is None:
        raise ValueError(
            'role-profile.py is not loadable: cannot read --supported-efforts'
        )
    return sorted(mod.parse_supported_efforts(raw), key=mod.EFFORT_LADDER.index)


def _resolve_init_profiles(harness, provider):
    mod = _role_profile_module()
    if mod is None:
        return {}
    try:
        catalog = mod.RoleProfiles()
    except (OSError, ValueError):
        return {}
    resolved = {}
    for role_name in ('worker', 'reviewer', 'style-reviewer'):
        try:
            entry = catalog.resolve(harness, role_name, provider=provider)
        except (ValueError, KeyError):
            continue
        resolved[role_name] = {k: v for k, v in entry.items() if k != 'instructions'}
    return resolved


def cmd_init(args):
    repo_root = repository_identity(args.repo)['root']
    if args.harness not in _valid_harnesses():
        raise ValueError(f'unknown harness: {args.harness}')
    supported_efforts = _parse_supported_efforts(
        getattr(args, 'supported_efforts', None)
    )
    baseline = args.baseline
    if baseline == 'HEAD' and not _head_exists(repo_root):
        baseline = '--cached'

    if args.scope_from is not None or args.scope:
        collected = []
        if args.scope_from is not None:
            loaded = load_json_arg(args.scope_from, '--scope-from')
            if not isinstance(loaded, list):
                raise ValueError('--scope-from must be a JSON list of paths')
            collected.extend(loaded)
        if args.scope:
            collected.extend(args.scope)
        original_scope = sorted({_normalize_repo_path(p) for p in collected})
    else:
        original_scope = discover_uncommitted_scope(repo_root)

    if not original_scope:
        raise ValueError('empty_scope: no scoped or uncommitted paths found')

    acceptance = []
    if args.acceptance is not None:
        acceptance = _validate_acceptance(
            load_json_arg(args.acceptance, '--acceptance')
        )

    constraints = []
    if args.constraints is not None:
        raw_constraints = args.constraints
        if raw_constraints.lstrip().startswith(('@', '[', '{', '"')):
            loaded_constraints = load_json_arg(raw_constraints, '--constraints')
        else:
            loaded_constraints = raw_constraints
        if isinstance(loaded_constraints, str):
            loaded_constraints = [
                part.strip() for part in loaded_constraints.split(',') if part.strip()
            ]
        if not isinstance(loaded_constraints, list):
            raise ValueError('--constraints must be a JSON list')
        constraints = sorted(
            {_normalize_repo_path(c, allow_external=True) for c in loaded_constraints}
        )

    check_results = []
    if getattr(args, 'check_results', None) is not None:
        check_results = _validate_check_results(
            load_json_arg(args.check_results, '--check-results')
        )

    exclusions = classify_exclusions(repo_root, original_scope)
    baseline_commit = resolve_baseline_commit(repo_root, baseline)
    raw_prior = {}
    if getattr(args, 'prior_verdicts', None) is not None:
        loaded_prior = load_json_arg(args.prior_verdicts, '--prior-verdicts')
        if isinstance(loaded_prior, dict) and 'verdicts' in loaded_prior:
            loaded_prior = verdicts_for_baseline(loaded_prior, baseline_commit)
    elif getattr(args, 'reuse_prior_verdicts', True):
        cached_verdicts_file = _repo_verdicts_cache_path(repo_root)
        loaded_prior = (
            verdicts_for_baseline(
                _read_json(cached_verdicts_file, 'verified-verdicts.json'),
                baseline_commit,
            )
            if cached_verdicts_file.is_file()
            else {}
        )
    else:
        loaded_prior = None

    if loaded_prior is not None:
        if isinstance(loaded_prior, dict):
            for key, digest_value in loaded_prior.items():
                if (
                    not isinstance(key, str)
                    or not isinstance(digest_value, str)
                    or not digest_value.strip()
                ):
                    raise ValueError(
                        '--prior-verdicts object must map path strings to sha256 strings'
                    )
                raw_prior[_normalize_repo_path(key)] = digest_value.strip()
        elif isinstance(loaded_prior, list):
            for item in loaded_prior:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get('path'), str)
                    or not isinstance(item.get('sha256'), str)
                    or not item['sha256'].strip()
                ):
                    raise ValueError(
                        '--prior-verdicts list entries must carry string path and sha256'
                    )
                verdict = str(item.get('verdict') or 'clean').strip().lower()
                if verdict in ('clean', 'ok', 'pass', 'verified'):
                    raw_prior[_normalize_repo_path(item['path'])] = item[
                        'sha256'
                    ].strip()
        else:
            raise ValueError(
                '--prior-verdicts must be a JSON object mapping path to sha256 or a list of {path, sha256}'
            )

    prior_verdicts = {}
    prior_verified_paths = []
    pinned_acceptance_paths = _acceptance_pinned_paths(acceptance)
    for rel_path in exclusions['active']:
        if rel_path in pinned_acceptance_paths:
            continue
        expected_sha = raw_prior.get(rel_path)
        if not expected_sha:
            continue
        candidate = Path(repo_root) / rel_path
        if os.path.lexists(candidate):
            try:
                if sha256_file(candidate) == expected_sha:
                    prior_verdicts[rel_path] = expected_sha
                    prior_verified_paths.append(rel_path)
            except OSError:
                continue

    remaining_active = [
        p for p in exclusions['active'] if p not in set(prior_verified_paths)
    ]
    next_action = (
        'checks'
        if not remaining_active and not _unevaluated_acceptance(acceptance)
        else 'prepare_round'
    )
    isolated_worktree = bool(getattr(args, 'isolated_worktree', False))
    isolated_fallback = None
    if isolated_worktree and (baseline == '--cached' or not baseline_commit):
        # A detached worktree has no staged changes and needs a commit to check out.
        isolated_worktree = False
        isolated_fallback = (
            'cached_baseline' if baseline == '--cached' else 'no_baseline_commit'
        )
    review_worktree = None
    if isolated_worktree and next_action == 'prepare_round':
        materialize_paths = sorted(
            set(original_scope) - set(exclusions['blocked_secrets'])
        )
        review_worktree = create_review_worktree(
            repo_root, baseline, baseline_commit, materialize_paths
        )

    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
    else:
        run_dir = Path(tempfile.mkdtemp(prefix='code-flow-wrap-up.')).resolve()

    run_id = os.environ.get('AGENTS_RUN_ID') or uuid.uuid4().hex[:16]
    dispositions_path = run_dir / 'dispositions.json'
    state_path = run_dir / 'flow-state.json'

    state = {
        'version': 1,
        'run_id': run_id,
        'repo': repo_root,
        'harness': args.harness,
        'provider': args.provider,
        'supported_efforts': supported_efforts,
        'mode': args.mode,
        'baseline': baseline,
        'baseline_commit': baseline_commit,
        'current_baseline': args.current_baseline,
        'gate': bool(args.gate),
        'gate_approved': False,
        'no_commit': bool(args.no_commit),
        'isolated_worktree': isolated_worktree,
        'review_worktree': review_worktree,
        'original_scope': original_scope,
        'round_scope': exclusions['active'],
        'added_paths': {},
        'excluded': exclusions['excluded'],
        'terminal_evidence': exclusions['terminal_evidence'],
        'generated_excluded': exclusions['generated'],
        'blocked_secrets': exclusions['blocked_secrets'],
        'lockfile_checks': exclusions['lockfile_checks'],
        'prior_verdicts': prior_verdicts,
        'prior_verified_paths': prior_verified_paths,
        'constraints': constraints,
        'acceptance': acceptance,
        'check_results': check_results,
        'round': 0,
        'correctness_passes': 0,
        'max_correctness_passes': 3,
        'rounds': {},
        'style_gate_report': None,
        'documentation_only': False,
        'last_fix_changed_files': [],
        'last_action': None,
    }
    try:
        _write_json(dispositions_path, {'findings': []})
        _write_json(state_path, state)
    except Exception:
        if review_worktree is not None:
            cleanup_review_worktree(state)
        raise

    resolved_profiles = _resolve_init_profiles(args.harness, args.provider)

    output = {
        'status': 'ok',
        'run_dir': str(run_dir),
        'run_id': run_id,
        'repo': repo_root,
        'harness': args.harness,
        'mode': state['mode'],
        'baseline': baseline,
        'current_baseline': args.current_baseline,
        'gate': state['gate'],
        'no_commit': state['no_commit'],
        'isolated_worktree': isolated_worktree,
        'original_scope': original_scope,
        'round_scope': exclusions['active'],
        'scope_files': len(exclusions['active']),
        'prior_verified_paths': prior_verified_paths,
        'profiles': resolved_profiles,
        'excluded': exclusions['excluded'],
        'terminal_evidence': exclusions['terminal_evidence'],
        'generated_excluded': exclusions['generated'],
        'blocked_secrets': exclusions['blocked_secrets'],
        'lockfile_checks': exclusions['lockfile_checks'],
        'next_action': next_action,
    }
    if review_worktree is not None:
        output['review_worktree'] = review_worktree
    if isolated_fallback is not None:
        output['isolated_worktree_fallback'] = isolated_fallback
    return output


def _closed_rounds(state):
    rounds = state.get('rounds') or {}
    return [
        rounds[key]
        for key in sorted(rounds, key=int)
        if rounds[key].get('closed') and not rounds[key].get('invalidated')
    ]


def _fix_base_links_path(base_dir):
    base = Path(base_dir)
    return base.parent / f'{base.name}-links.json'


def load_fix_base_links(base_dir):
    links_path = _fix_base_links_path(base_dir)
    return _read_json(links_path, 'fix base links') if links_path.is_file() else {}


def _group_ids(round_record):
    order = round_record.get('group_order')
    groups = round_record['groups']
    if isinstance(order, list) and set(order) == set(groups):
        return list(order)
    return sorted(groups)


def _pending_groups(round_record):
    stored = round_record.get('results') or {}
    pending_retries = set(round_record.get('pending_retries') or ())
    return [
        gid
        for gid in _group_ids(round_record)
        if gid not in stored or gid in pending_retries
    ]


def _acceptance_template_item(item):
    return {
        'id': item['id'],
        'text': item.get('text', ''),
        'status': 'met, untested',
        'method': 'mechanical',
        'source': '',
    }


def _result_template(group_id, paths, acceptance_items):
    return {
        'group': group_id,
        'read': list(paths),
        'findings': [],
        'acceptance': [_acceptance_template_item(item) for item in acceptance_items],
        'dispatch_seconds': 0,
        'model': None,
        'effort': None,
        'tool_calls': None,
    }


def _group_acceptance_from_packet(round_record, group_id, packets_by_group=None):
    if packets_by_group is not None and group_id in packets_by_group:
        return list(packets_by_group[group_id].get('acceptance') or [])
    packet_path = round_record['groups'][group_id].get('packet_path')
    if not packet_path:
        return []
    packet = _read_json(packet_path, 'dispatch packet')
    return list(packet.get('acceptance') or [])


def _result_path(run_dir, round_num, group_id, merge=False, retry_num=None):
    if merge and retry_num is not None:
        return run_dir / f'round-{round_num}-{group_id}-retry-{retry_num}-result.json'
    return run_dir / f'round-{round_num}-{group_id}-result.json'


def _result_command_entry(
    run_dir,
    round_num,
    group_id,
    round_record,
    merge=False,
    acceptance_items=None,
    retry_num=None,
    packets_by_group=None,
):
    if acceptance_items is None:
        acceptance_items = _group_acceptance_from_packet(
            round_record, group_id, packets_by_group=packets_by_group
        )
    result_path = _result_path(
        run_dir, round_num, group_id, merge=merge, retry_num=retry_num
    )
    extra = ['--merge'] if merge else []
    extra.extend(['--result', f'@{result_path}'])
    return {
        'group': group_id,
        'argv': _next_flow('result', run_dir, *extra)['argv'],
        'template': _result_template(
            group_id,
            round_record['groups'][group_id]['paths'],
            acceptance_items,
        ),
    }


def _next_result_commands(
    run_dir,
    round_num,
    group_ids,
    round_record,
    merge_groups=None,
    criteria_by_group=None,
    retry_num=None,
    packets_by_group=None,
):
    merge_set = set(merge_groups or ())
    criteria_map = criteria_by_group or {}
    commands = [
        _result_command_entry(
            run_dir,
            round_num,
            group_id,
            round_record,
            merge=group_id in merge_set,
            acceptance_items=criteria_map.get(group_id),
            retry_num=retry_num,
            packets_by_group=packets_by_group,
        )
        for group_id in group_ids
    ]
    return {
        'command': 'result',
        'commands': commands,
        'then': _next_flow('ingest-round', run_dir),
    }


def _next_for_open_round(run_dir, round_num, round_record, pending):
    if not pending:
        return _next_flow('ingest-round', run_dir)
    if round_record.get('retry_mode') == 'acceptance':
        retry_criteria = round_record.get('retry_criteria') or {}
        return _next_result_commands(
            run_dir,
            round_num,
            pending,
            round_record,
            merge_groups=retry_criteria.keys(),
            criteria_by_group=retry_criteria,
            retry_num=round_record.get('acceptance_retries'),
        )
    return _next_result_commands(run_dir, round_num, pending, round_record)


def _next_record_fixes(run_dir, round_num, findings):
    return _next_flow(
        'record-fixes',
        run_dir,
        '--dispositions',
        f'@{run_dir}/round-{round_num}-dispositions.json',
        template={
            'dispositions': [
                {
                    'id': finding['id'],
                    'root_cause': '',
                    'classification': 'mechanical',
                    'disposition': 'fixed',
                }
                for finding in findings
            ],
        },
    )


def cmd_status(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    dispositions = _load_dispositions(dispositions_path)
    round_num = state['round']
    round_record = (
        state.get('rounds', {}).get(str(round_num)) if round_num > 0 else None
    )
    round_kind = round_record.get('round_kind') if round_record else None
    mode = round_record.get('mode') if round_record else None
    closeout_mode = state.get('mode') or DEFAULT_CLOSEOUT_MODE
    invalidated = bool(round_record.get('invalidated')) if round_record else False
    closed = bool(round_record.get('closed')) if round_record else False
    round_open = bool(round_num > 0 and round_record and not closed and not invalidated)
    pending_results = _pending_groups(round_record) if round_open else []
    pending_retries = (
        list(round_record.get('pending_retries') or []) if round_open else []
    )
    retry_mode = round_record.get('retry_mode') if round_open else None
    coverage_retries = (
        int(round_record.get('coverage_retries', 0)) if round_record else 0
    )
    acceptance_retries = (
        int(round_record.get('acceptance_retries', 0)) if round_record else 0
    )
    passes_left = max(0, state['max_correctness_passes'] - state['correctness_passes'])
    open_findings = [
        finding
        for finding in dispositions['findings']
        if finding.get('disposition') == 'open'
    ]
    fix_changed_files = sorted(
        set(state.get('fix_changed_files', []))
        | set(state.get('last_fix_changed_files', []))
    )

    if round_open:
        next_step = _next_for_open_round(
            run_dir, round_num, round_record, pending_results
        )
    elif (
        round_num > 0
        and not invalidated
        and state['gate']
        and not state['gate_approved']
    ):
        next_step = _next_flow('approve-gate', run_dir)
    elif round_num > 0 and not invalidated and open_findings:
        last_action = state.get('last_action')
        if (
            isinstance(last_action, dict)
            and isinstance(last_action.get('next'), dict)
            and not (
                last_action.get('action') == 'ask_gate_approval'
                and state['gate_approved']
            )
        ):
            next_step = last_action['next']
        else:
            next_step = _next_record_fixes(run_dir, round_num, open_findings)
    else:
        next_step = _next_flow('prepare-round', run_dir)

    if invalidated:
        round_state = 'invalidated'
    elif round_open:
        round_state = 'open'
    else:
        round_state = 'closed'

    summary = (
        f'round {round_num} {round_kind or "none"} {round_state}, '
        f'pending results={len(pending_results)}, '
        f'retries={coverage_retries + acceptance_retries}, '
        f'passes left={passes_left}, '
        f'open findings={len(open_findings)}, '
        f'next={next_step["command"]}'
    )

    status_payload = {
        'run_dir': str(run_dir),
        'run_id': state['run_id'],
        'repo': state['repo'],
        'harness': state['harness'],
        'closeout_mode': closeout_mode,
        'round': round_num,
        'round_kind': round_kind,
        'mode': mode,
        'round_open': round_open,
        'invalidated': invalidated,
        'pending_results': pending_results,
        'pending_retries': pending_retries,
        'retry_mode': retry_mode,
        'coverage_retries': coverage_retries,
        'acceptance_retries': acceptance_retries,
        'correctness_passes': state['correctness_passes'],
        'max_correctness_passes': state['max_correctness_passes'],
        'passes_left': passes_left,
        'gate': state['gate'],
        'gate_approved': state['gate_approved'],
        'no_commit': state['no_commit'],
        'documentation_only': state['documentation_only'],
        'round_scope': state['round_scope'],
        'excluded': state['excluded'],
        'fix_changed_files': fix_changed_files,
        'findings_count': len(dispositions['findings']),
        'findings_open': len(open_findings),
        'dispositions_path': str(dispositions_path),
        'dispositions_sha256': sha256_file(dispositions_path),
        'next': next_step,
        'summary': summary,
    }
    if state.get('verification_skipped') is not None:
        status_payload['verification_skipped'] = state['verification_skipped']
    if state.get('isolated_worktree'):
        status_payload['isolated_worktree'] = True
    if state.get('review_worktree') is not None:
        status_payload['review_worktree'] = state.get('review_worktree')
    return status_payload


def cmd_cleanup(args):
    run_dir, state_path, _ = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    cleanup_result = cleanup_review_worktree(state)
    state.pop('pending_worktree_cleanup', None)
    _record_last_action(state, 'cleanup')
    _write_json(state_path, state)
    return {
        'status': 'ok',
        'action': 'cleanup',
        'run_dir': str(run_dir),
        'run_id': state['run_id'],
        'repo': state['repo'],
        'cleaned': cleanup_result['cleaned'],
        'worktree_path': cleanup_result['worktree_path'],
        'review_worktree': state.get('review_worktree'),
    }
