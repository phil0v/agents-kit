from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

import markdown_fences
from repository import repository_identity, run_git

from .manifest_core import load_json_arg

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
FLOW_SCRIPT = str(SCRIPTS_DIR / 'flow.py')
RUN_CHECK_SCRIPT = str(SCRIPTS_DIR / 'run-check.py')
CLOSEOUT_MODES = ('fast', 'standard', 'thorough')
DEFAULT_CLOSEOUT_MODE = 'standard'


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


def _next_run_check(repo, run_id, then=None):
    payload = {
        'command': 'run-check',
        'argv': [
            sys.executable,
            RUN_CHECK_SCRIPT,
            '--cwd',
            repo,
            '--run-id',
            run_id,
            '--',
            '<check argv>',
        ],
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


def sha256_file(path):
    target = Path(path)
    if os.path.islink(target):
        return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _write_json(path, data):
    Path(path).write_text(
        json.dumps(data, ensure_ascii=True, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )


def _read_json(path, label='file'):
    target = Path(path)
    if not target.is_file():
        raise ValueError(f'missing {label}: {target}')
    try:
        return json.loads(target.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'invalid {label} {target}: {error}') from error


def _normalize_repo_path(path):
    if not isinstance(path, str) or not path or '\0' in path:
        raise ValueError(f'invalid repository path: {path!r}')
    cleaned = path.strip()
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


def classify_exclusions(repo, paths):
    patterns = discover_generated_paths(repo)
    terminal = []
    generated = []
    active = []
    lockfile_checks = []
    for path in sorted({_normalize_repo_path(p) for p in paths}):
        if _is_terminal_evidence(path):
            terminal.append(path)
            continue
        basename = path.rsplit('/', 1)[-1]
        is_lockfile = basename in LOCKFILE_CHECKS
        matches_pattern = any(
            fnmatch.fnmatch(path, pattern)
            or ('/' not in pattern and fnmatch.fnmatch(basename, pattern))
            for pattern in patterns
        )
        if is_lockfile or matches_pattern:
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
        'excluded': sorted(set(terminal) | set(generated)),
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
        if group is not None and (not isinstance(group, str) or not group.strip()):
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


def _apply_added_paths(state, raw_added):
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


def cmd_init(args):
    repo_root = repository_identity(args.repo)['root']
    if args.harness not in _valid_harnesses():
        raise ValueError(f'unknown harness: {args.harness}')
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
        loaded_constraints = load_json_arg(args.constraints, '--constraints')
        if not isinstance(loaded_constraints, list):
            raise ValueError('--constraints must be a JSON list')
        constraints = sorted({_normalize_repo_path(c) for c in loaded_constraints})

    exclusions = classify_exclusions(repo_root, original_scope)
    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
    else:
        run_dir = Path(tempfile.mkdtemp(prefix='code-flow-wrap-up.')).resolve()

    run_id = os.environ.get('AGENTS_RUN_ID') or uuid.uuid4().hex[:16]
    dispositions_path = run_dir / 'dispositions.json'
    state_path = run_dir / 'flow-state.json'
    _write_json(dispositions_path, {'findings': []})

    state = {
        'version': 1,
        'run_id': run_id,
        'repo': repo_root,
        'harness': args.harness,
        'provider': args.provider,
        'mode': args.mode,
        'baseline': baseline,
        'current_baseline': args.current_baseline,
        'gate': bool(args.gate),
        'gate_approved': False,
        'no_commit': bool(args.no_commit),
        'original_scope': original_scope,
        'round_scope': exclusions['active'],
        'added_paths': {},
        'excluded': exclusions['excluded'],
        'terminal_evidence': exclusions['terminal_evidence'],
        'generated_excluded': exclusions['generated'],
        'lockfile_checks': exclusions['lockfile_checks'],
        'constraints': constraints,
        'acceptance': acceptance,
        'round': 0,
        'correctness_passes': 0,
        'max_correctness_passes': 3,
        'rounds': {},
        'style_gate_report': None,
        'documentation_only': False,
        'last_fix_changed_files': [],
        'last_action': None,
    }
    _write_json(state_path, state)

    next_action = 'checks' if not exclusions['active'] else 'prepare_round'
    return {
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
        'original_scope': original_scope,
        'round_scope': exclusions['active'],
        'scope_files': len(exclusions['active']),
        'excluded': exclusions['excluded'],
        'terminal_evidence': exclusions['terminal_evidence'],
        'generated_excluded': exclusions['generated'],
        'lockfile_checks': exclusions['lockfile_checks'],
        'next_action': next_action,
    }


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

    return {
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
