import argparse
import concurrent.futures
import difflib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

from repository import DIFF_ENV_STRIP, clean_git_env

from .fixes import _partition_worker_batches, _record_round_findings
from .gates import (
    _check_acceptance_gate,
    _check_coverage_gate,
    _iter_acceptance_items,
    _run_or_reuse_style_gate,
)
from .manifest_core import (
    GIT_SUBPROCESS_TIMEOUT_SECONDS,
    MAX_GROUP_FILES,
    MAX_GROUP_LINES,
    baseline_diff_argv,
    build_protected_diff_argv,
    init_manifest,
    load_json_arg,
    owning_group,
    per_path_line_details,
    untracked_paths,
    validate_manifest,
)
from .prompts import render_dispatch_prompt
from .state import (
    DEFAULT_CLOSEOUT_MODE,
    SCRIPTS_DIR,
    _apply_added_paths,
    _closed_rounds,
    _fix_base_links_path,
    _format_utc,
    _group_ids,
    _load_dispositions,
    _next_flow,
    _next_for_open_round,
    _next_record_fixes,
    _next_result_commands,
    _next_run_check,
    _normalize_repo_path,
    _parse_utc,
    _pending_groups,
    _read_json,
    _record_last_action,
    _result_path,
    _state_paths,
    _utc_now,
    _write_json,
    run_script,
    sha256_file,
)


def _resolve_profiles(
    harness, profile_role, include_style, round_kind, provider, gate_path, repo, run_env
):
    batch = include_style and profile_role == 'reviewer'
    role_arg = 'reviewer,style-reviewer' if batch else profile_role
    cli_args = ['--harness', harness, '--role', role_arg, '--round-kind', round_kind]
    if provider:
        cli_args.extend(['--provider', provider])
    if gate_path is not None and (profile_role == 'style-reviewer' or batch):
        cli_args.extend(['--gate-report', str(gate_path), '--repo', repo])
    resolver_argv = [sys.executable, str(SCRIPTS_DIR / 'role-profile.py'), *cli_args]
    result = run_script('role-profile.py', cli_args, env=run_env)
    if result.returncode != 0:
        raise ValueError(
            f'role-profile.py ({role_arg}) failed: {result.stdout or result.stderr}'
        )
    payload = json.loads(result.stdout)
    if batch:
        profiles = payload['profiles']
        return profiles['reviewer'], profiles['style-reviewer'], resolver_argv
    return payload, None, resolver_argv


ACCEPTANCE_BINDING_REMEDY = (
    'bind the criterion to one group or carry it as evidence at flow.py init'
)
REGROUPED_BINDING_REMEDY = (
    'pass --full-scope for this round, or rebind the criterion by paths at flow.py init'
)
FOLLOW_UP_ROUND_KINDS = ('post-exit-correctness', 'final-style')
NARROWED_SCOPE_SOURCES = ('fix-changed', 'changed-since-last')


def _is_full_scope_round(record):
    if 'scope_source' in record:
        return record['scope_source'] not in NARROWED_SCOPE_SOURCES
    return record['round_kind'] == 'initial-correctness'


def _initial_group_paths(rounds):
    full_scope = [
        rounds[key]
        for key in sorted(rounds, key=int)
        if _is_full_scope_round(rounds[key])
    ]
    valid = [record for record in full_scope if not record.get('invalidated')]
    candidates = valid or full_scope
    if not candidates:
        return {}
    return {gid: g['paths'] for gid, g in candidates[0]['groups'].items()}


def _paths_group(criterion_id, paths, owner_by_path):
    try:
        return owning_group(criterion_id, paths, owner_by_path)
    except ValueError as error:
        owners = sorted({owner_by_path[p] for p in paths if p in owner_by_path})
        raise ValueError(f'{error} (owning groups: {owners})') from error


class RegroupedBindingError(ValueError):
    pass


def _recorded_group_binding(criterion_id, group, paths, owner_by_path):
    if paths is None or not all(p in owner_by_path for p in paths):
        return None
    owners = sorted({owner_by_path[p] for p in paths})
    if len(owners) > 1:
        raise RegroupedBindingError(
            f'criterion {criterion_id}: group {group} recorded paths {paths} '
            f'span groups {owners} of this narrowed round'
        )
    return owners[0]


def _unbound_criterion_error(entry):
    return ValueError(f'criterion {entry["id"]}: no group, paths, or evidence binding')


def _narrowed_binding_group(entry, owner_by_path, recorded_group_paths):
    criterion_id = entry['id']
    paths = entry.get('paths')
    group = entry.get('group')
    if paths:
        if not all(p in owner_by_path for p in paths):
            return None
        return _paths_group(criterion_id, paths, owner_by_path)
    if group is not None:
        return _recorded_group_binding(
            criterion_id, group, recorded_group_paths.get(group), owner_by_path
        )
    raise _unbound_criterion_error(entry)


def _full_scope_binding_group(entry, group_ids, owner_by_path):
    criterion_id = entry['id']
    paths = entry.get('paths')
    group = entry.get('group')
    if group in group_ids:
        return group
    if paths:
        return _paths_group(criterion_id, paths, owner_by_path)
    if group is not None:
        raise ValueError(
            f'criterion {criterion_id}: group {group} '
            f'matches no group of this round: {group_ids}'
        )
    if entry.get('evidence'):
        return group_ids[0]
    raise _unbound_criterion_error(entry)


def _bind_acceptance_for_manifest(state, groups, round_kind, scope_source):
    group_ids = [g['id'] for g in groups]
    owner_by_path = {p: g['id'] for g in groups for p in g['paths']}
    narrowed = scope_source in NARROWED_SCOPE_SOURCES
    recorded_group_paths = _initial_group_paths(state['rounds']) if narrowed else None
    bound = []
    binding_errors = []
    remedies = {}
    for entry in state['acceptance']:
        item = {
            'id': entry['id'],
            'text': entry['text'],
            'source': entry['source'],
        }
        carried = entry.get('evidence') or [f'prior: {entry["id"]}']
        if round_kind == 'final-style' or (
            entry.get('evidence') and round_kind != 'initial-correctness'
        ):
            item['evidence'] = carried
            bound.append(item)
            continue
        try:
            if narrowed:
                group_id = _narrowed_binding_group(
                    entry, owner_by_path, recorded_group_paths
                )
            else:
                group_id = _full_scope_binding_group(entry, group_ids, owner_by_path)
        except RegroupedBindingError as error:
            binding_errors.append(str(error))
            remedies[REGROUPED_BINDING_REMEDY] = None
        except ValueError as error:
            binding_errors.append(str(error))
            remedies[ACCEPTANCE_BINDING_REMEDY] = None
        else:
            if group_id is None:
                item['evidence'] = carried
            else:
                item['group'] = group_id
        bound.append(item)
    if binding_errors:
        remedy_text = '; '.join(f'remedy: {remedy}' for remedy in remedies)
        raise ValueError(
            f'acceptance_binding: {"; ".join(binding_errors)}; {remedy_text}'
        )
    return bound


def _build_context_pack(
    run_dir, round_num, group_id, repo, paths, role_profile, run_env
):
    regular = [
        p
        for p in paths
        if (Path(repo) / p).is_file() and not (Path(repo) / p).is_symlink()
    ]
    if not regular:
        return None
    files_json = run_dir / f'round-{round_num}-{group_id}-pack-files.json'
    _write_json(files_json, regular)
    cli_args = [
        '--repo',
        repo,
        '--files-from',
        str(files_json),
        '--role',
        role_profile['name'],
        '--model',
        role_profile['model'],
        '--include-standards',
        '--slice-standards',
    ]
    result = run_script('context-pack.py', cli_args, env=run_env)
    if result.returncode != 0:
        raise ValueError(f'context-pack.py failed: {result.stdout or result.stderr}')
    pack_path = run_dir / f'round-{round_num}-{group_id}-pack.txt'
    pack_path.write_text(result.stdout, encoding='utf-8')
    return str(pack_path)


FIX_DELTA_MODES = ('standard', 'fast')
FIX_DELTA_DIFF_KIND = 'fix-delta'
FIX_DELTA_CONTEXT_LINES = 3
NULL_DIFF_LABEL = '/dev/null'
BINARY_DIFF_LINE = 'Binary files differ'


def _is_binary_bytes(data):
    if data is None:
        return False
    if b'\x00' in data:
        return True
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return True
    return False


def _last_closed_fix_base(state, round_kind):
    if round_kind != 'post-exit-correctness':
        return None, None
    run_mode = state.get('mode') or DEFAULT_CLOSEOUT_MODE
    if run_mode not in FIX_DELTA_MODES:
        return None, None
    closed = _closed_rounds(state)
    if not closed:
        return None, None
    record = closed[-1]
    fix_base_dir = record.get('fix_base_dir')
    if fix_base_dir and Path(fix_base_dir).is_dir():
        return int(record['round']), Path(fix_base_dir)
    return None, None


def _read_fix_base_entry(fix_base_dir, links, rel_path):
    if rel_path in links:
        return (links[rel_path] + '\n').encode('utf-8')
    copied = fix_base_dir / rel_path
    if copied.is_file():
        return copied.read_bytes()
    return None


def _read_current_entry(repo_root, rel_path):
    current = repo_root / rel_path
    if not os.path.lexists(current):
        return None
    if os.path.islink(current):
        return (os.readlink(current) + '\n').encode('utf-8')
    if current.is_file():
        return current.read_bytes()
    return None


def _render_fix_delta_entry(rel_path, old_bytes, new_bytes):
    if old_bytes == new_bytes:
        return ''
    fromfile = NULL_DIFF_LABEL if old_bytes is None else f'a/{rel_path}'
    tofile = NULL_DIFF_LABEL if new_bytes is None else f'b/{rel_path}'
    if _is_binary_bytes(old_bytes) or _is_binary_bytes(new_bytes):
        return f'--- {fromfile}\n+++ {tofile}\n{BINARY_DIFF_LINE}\n'
    old_lines = (
        old_bytes.decode('utf-8').splitlines(keepends=True)
        if old_bytes is not None
        else []
    )
    new_lines = (
        new_bytes.decode('utf-8').splitlines(keepends=True)
        if new_bytes is not None
        else []
    )
    chunk = ''.join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=fromfile,
            tofile=tofile,
            n=FIX_DELTA_CONTEXT_LINES,
        )
    )
    if chunk and not chunk.endswith('\n'):
        chunk += '\n'
    return chunk


def _execute_fix_delta_artifact(
    repo, run_dir, round_num, group_id, diff_baseline, paths, fix_base_dir
):
    base_argv = baseline_diff_argv(diff_baseline, paths)
    argv = build_protected_diff_argv(base_argv, paths)
    links_path = _fix_base_links_path(fix_base_dir)
    links = _read_json(links_path, 'fix base links') if links_path.is_file() else {}
    repo_root = Path(repo)
    chunks = [
        _render_fix_delta_entry(
            rel_path,
            _read_fix_base_entry(fix_base_dir, links, rel_path),
            _read_current_entry(repo_root, rel_path),
        )
        for rel_path in paths
    ]
    text = ''.join(chunks)
    diff_path = run_dir / f'round-{round_num}-{group_id}-fix.diff'
    diff_path.write_text(text, encoding='utf-8')
    return argv, {
        'path': str(diff_path),
        'sha256': sha256_file(diff_path),
        'lines': len(text.splitlines()),
    }


def _execute_diff_artifact(repo, run_dir, round_num, group_id, diff_baseline, paths):
    base_argv = baseline_diff_argv(diff_baseline, paths)
    argv = build_protected_diff_argv(base_argv, paths)
    try:
        result = subprocess.run(
            argv,
            cwd=repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS,
            env=clean_git_env(strip=DIFF_ENV_STRIP),
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f'git diff: timed out after {GIT_SUBPROCESS_TIMEOUT_SECONDS}s'
        ) from error
    if result.returncode != 0:
        raise ValueError(f'git diff failed: {os.fsdecode(result.stderr).strip()}')
    diff_path = run_dir / f'round-{round_num}-{group_id}-diff.patch'
    diff_path.write_bytes(result.stdout)
    text = os.fsdecode(result.stdout)
    return argv, {
        'path': str(diff_path),
        'sha256': sha256_file(diff_path),
        'lines': len(text.splitlines()),
    }


def _build_group_packs(run_dir, next_round, groups, repo, role_profile, run_env):
    if not groups:
        return {}, []
    max_workers = min(4, len(groups))
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(
                _build_context_pack,
                run_dir,
                next_round,
                group['id'],
                repo,
                group['paths'],
                role_profile,
                run_env,
            ): group['id']
            for group in groups
        }
        for future in concurrent.futures.as_completed(futures):
            group_id = futures[future]
            results[group_id] = future.result()
    packs_by_group = {}
    pack_args = []
    for group in groups:
        group_id = group['id']
        pack = results.get(group_id)
        if pack:
            packs_by_group[group_id] = pack
            pack_args.extend(['--context-pack', f'{group_id}={pack}'])
    return packs_by_group, pack_args


def _prepare_manifest(
    run_dir,
    state,
    next_round,
    round_kind,
    dispatch_scope,
    scope_source,
    role_profile,
    gate_pending,
    run_env,
):
    repo = state['repo']
    scope_file = run_dir / f'round-{next_round}-scope.json'
    excluded_file = run_dir / f'round-{next_round}-excluded.json'
    added_file = run_dir / f'round-{next_round}-added.json'
    _write_json(scope_file, state['original_scope'])
    _write_json(excluded_file, state['excluded'])
    _write_json(added_file, state['added_paths'])

    base_init_kwargs = {
        'repo': Path(repo),
        'scope_from': f'@{scope_file}',
        'round_scope': None,
        'added': f'@{added_file}',
        'exclude': f'@{excluded_file}',
        'round_kind': round_kind,
        'baseline': state['baseline'],
        'current_baseline': state['current_baseline'] or None,
        'context_pack': [],
        'group': None,
        'auto_groups': True,
        'constraints': json.dumps(state['constraints']),
        'acceptance': '[]',
    }
    if round_kind != 'initial-correctness':
        round_scope_file = run_dir / f'round-{next_round}-round-scope.json'
        _write_json(round_scope_file, dispatch_scope)
        base_init_kwargs['round_scope'] = f'@{round_scope_file}'

    probed_manifest = init_manifest(argparse.Namespace(**base_init_kwargs))
    groups = [{'id': g['id'], 'paths': g['paths']} for g in probed_manifest['groups']]

    packs_by_group, _ = (
        _build_group_packs(run_dir, next_round, groups, repo, role_profile, run_env)
        if not gate_pending
        else ({}, [])
    )

    bound_acceptance = _bind_acceptance_for_manifest(
        state, groups, round_kind, scope_source
    )
    acceptance_file = run_dir / f'round-{next_round}-acceptance.json'
    _write_json(acceptance_file, bound_acceptance)

    pack_specs = [
        f'{group["id"]}={packs_by_group[group["id"]]}'
        for group in groups
        if group['id'] in packs_by_group
    ]
    final_kwargs = dict(
        base_init_kwargs,
        acceptance=f'@{acceptance_file}',
        context_pack=pack_specs,
    )
    manifest = init_manifest(argparse.Namespace(**final_kwargs))
    if state.get('run_id'):
        manifest['run'] = state['run_id']
    validate_manifest(manifest, repo)
    manifest_path = run_dir / f'round-{next_round}-manifest.json'
    _write_json(manifest_path, manifest)
    return manifest_path, groups, packs_by_group, bound_acceptance


def _build_round_dispatches(
    run_dir,
    state,
    next_round,
    round_kind,
    mode,
    groups,
    manifest_path,
    role_profile,
    second_contract,
    resolver_argv,
    diff_baseline,
    scoped_untracked,
    packs_by_group,
    verified_gate,
    gate_path,
    dispositions_path,
    include_style,
    bound_acceptance,
    fix_base_dir=None,
    diff_base_round=None,
):
    repo = state['repo']
    dispositions_sha = sha256_file(dispositions_path)
    dispatches = []
    round_groups = {}
    carried_evidence = [item for item in bound_acceptance if item.get('group') is None]
    for group in groups:
        group_id = group['id']
        group_paths = group['paths']
        if fix_base_dir is not None:
            diff_argv, diff_artifact = _execute_fix_delta_artifact(
                repo,
                run_dir,
                next_round,
                group_id,
                diff_baseline,
                group_paths,
                fix_base_dir,
            )
        else:
            diff_argv, diff_artifact = _execute_diff_artifact(
                repo, run_dir, next_round, group_id, diff_baseline, group_paths
            )
        packet = {
            'round': next_round,
            'round_kind': round_kind,
            'mode': mode,
            'group_id': group_id,
            'manifest_path': str(manifest_path) if manifest_path else None,
            'role_profile': role_profile,
            'second_contract': second_contract,
            'assigned_paths': group_paths,
            'complete_scope': state['round_scope'],
            'scoped_untracked': sorted(set(group_paths) & set(scoped_untracked)),
            'diff_argv': diff_argv,
            'diff_artifact': diff_artifact,
            'context_pack': packs_by_group.get(group_id),
            'gate_report': str(gate_path) if verified_gate else None,
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'acceptance': [
                item for item in bound_acceptance if item.get('group') == group_id
            ],
            'carried_evidence': carried_evidence,
            'constraints': state['constraints'],
            'include_style_section': include_style,
        }
        if fix_base_dir is not None:
            packet['diff_kind'] = FIX_DELTA_DIFF_KIND
            packet['diff_base_round'] = diff_base_round
        packet_path = run_dir / f'round-{next_round}-{group_id}-packet.json'
        _write_json(packet_path, packet)
        packet_sha256 = sha256_file(packet_path)
        prompt_path = run_dir / f'round-{next_round}-{group_id}-prompt.md'
        prompt_text = render_dispatch_prompt(
            packet,
            str(packet_path),
            packet_sha256,
            repo,
            resolver_argv,
            str(_result_path(run_dir, next_round, group_id)),
        )
        prompt_path.write_text(prompt_text, encoding='utf-8')
        prompt_sha256 = sha256_file(prompt_path)
        round_groups[group_id] = {
            'id': group_id,
            'paths': group_paths,
            'packet_path': str(packet_path),
            'prompt_path': str(prompt_path),
        }
        dispatches.append(
            {
                'group': group_id,
                'role': role_profile['name'],
                'model': role_profile['model'],
                'effort': role_profile['effort'],
                'packet_path': str(packet_path),
                'prompt_path': str(prompt_path),
                'prompt_sha256': prompt_sha256,
                'manifest_path': str(manifest_path) if manifest_path else None,
                'diff_artifact': diff_artifact,
                'context_pack': packs_by_group.get(group_id),
            }
        )
    return dispatches, round_groups


def _require_inside_eligible(paths, eligible, source, remedy):
    outside = sorted(set(paths) - set(eligible))
    if outside:
        raise ValueError(
            f'{source} outside eligible scope: {outside}; remedy: {remedy}'
        )


def _resolve_dispatch_scope(args, state, round_kind):
    if args.changed_since_last is not None and args.full_scope:
        raise ValueError('--changed-since-last and --full-scope are mutually exclusive')
    if args.changed_since_last is not None:
        if round_kind == 'initial-correctness':
            raise ValueError(
                'initial-correctness cannot narrow via --changed-since-last'
            )
        changed = load_json_arg(args.changed_since_last, '--changed-since-last')
        if not isinstance(changed, list) or not changed:
            raise ValueError('--changed-since-last must be a non-empty JSON list')
        dispatch_scope = sorted({_normalize_repo_path(p) for p in changed})
        _require_inside_eligible(
            dispatch_scope,
            state['round_scope'],
            '--changed-since-last',
            'record new files with --added, or pass --full-scope '
            'instead of --changed-since-last',
        )
        return dispatch_scope, 'changed-since-last'
    if round_kind not in FOLLOW_UP_ROUND_KINDS or args.full_scope:
        return list(state['round_scope']), 'full-scope'
    if not state['fix_changed_files']:
        return list(state['round_scope']), 'empty-fix-record'
    dispatch_scope = sorted(set(state['fix_changed_files']) | set(state['added_paths']))
    _require_inside_eligible(
        dispatch_scope,
        state['round_scope'],
        'fix-changed files',
        'record new files with --added, or pass --full-scope or --changed-since-last',
    )
    return dispatch_scope, 'fix-changed'


def cmd_prepare_round(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    run_env = {'AGENTS_RUN_ID': state['run_id']}
    repo = state['repo']

    round_kind = args.round_kind or (
        'initial-correctness' if state['round'] == 0 else 'post-exit-correctness'
    )
    if (
        round_kind != 'final-style'
        and state['correctness_passes'] >= state['max_correctness_passes']
    ):
        raise ValueError('pass_budget_exhausted: max correctness passes reached')

    if args.added is not None:
        _apply_added_paths(state, load_json_arg(args.added, '--added'))

    if round_kind in FOLLOW_UP_ROUND_KINDS:
        state['fix_changed_files'] = sorted(
            set(state.get('fix_changed_files', []))
            | set(state['last_fix_changed_files'])
        )
    dispatch_scope, scope_source = _resolve_dispatch_scope(args, state, round_kind)

    if not dispatch_scope:
        raise ValueError('empty round scope: nothing to inspect')

    gate_pending = bool(state['gate'] and not state['gate_approved'])
    verified_gate = False
    gate_path = None
    documentation_only = False
    if not gate_pending:
        existing_all = [
            p
            for p in sorted(set(state['round_scope']) | set(dispatch_scope))
            if os.path.lexists(Path(repo) / p)
        ]
        fix_action, documentation_only, verified_gate, gate_path = (
            _run_or_reuse_style_gate(
                run_dir, state, existing_all, dispatch_scope, run_env
            )
        )
        state['style_gate_report'] = str(gate_path) if gate_path else None
        state['documentation_only'] = documentation_only
        if fix_action is not None:
            extra = ('--round-kind', args.round_kind) if args.round_kind else ()
            fix_action['round_kind'] = round_kind
            fix_action['next'] = _next_flow('prepare-round', run_dir, *extra)
            _record_last_action(state, fix_action['action'], fix_action['next'])
            _write_json(state_path, state)
            return fix_action

    next_round = state['round'] + 1
    diff_baseline = state['current_baseline'] or state['baseline']
    untracked = untracked_paths(repo)
    scoped_untracked = sorted(set(dispatch_scope) & untracked)
    counts, _ = per_path_line_details(
        repo,
        baseline_diff_argv(diff_baseline, dispatch_scope),
        set(scoped_untracked),
        dispatch_scope,
    )
    total_lines = sum(counts.values())
    max_file_lines = max(counts.values(), default=0)
    is_fast_path = (
        len(dispatch_scope) <= MAX_GROUP_FILES
        and total_lines <= MAX_GROUP_LINES
        and max_file_lines <= MAX_GROUP_LINES
    )

    diff_base_round, fix_base_dir = _last_closed_fix_base(state, round_kind)
    include_style = ((not documentation_only) or gate_pending) and fix_base_dir is None
    profile_role = 'style-reviewer' if round_kind == 'final-style' else 'reviewer'
    role_profile, second_contract, resolver_argv = _resolve_profiles(
        state['harness'],
        profile_role,
        include_style,
        round_kind,
        state['provider'],
        gate_path if verified_gate else None,
        repo,
        run_env,
    )

    if is_fast_path:
        mode = 'fast-path'
        manifest_path = None
        groups = [{'id': 'g1', 'paths': dispatch_scope}]
        bound_acceptance = _bind_acceptance_for_manifest(
            state, groups, round_kind, scope_source
        )
        packs_by_group, _ = (
            _build_group_packs(run_dir, next_round, groups, repo, role_profile, run_env)
            if not gate_pending
            else ({}, [])
        )
    else:
        mode = 'manifest'
        manifest_path, groups, packs_by_group, bound_acceptance = _prepare_manifest(
            run_dir,
            state,
            next_round,
            round_kind,
            dispatch_scope,
            scope_source,
            role_profile,
            gate_pending,
            run_env,
        )
    expected_acceptance_ids = [
        item['id'] for item in bound_acceptance if item.get('group') is not None
    ]

    capture_scope = sorted(
        (set(state['original_scope']) | set(state['added_paths']))
        - set(state['terminal_evidence'])
    )
    capture_scope_path = run_dir / f'round-{next_round}-capture-scope.json'
    _write_json(capture_scope_path, capture_scope)
    snapshot_result = run_script(
        'review-snapshot.py',
        ['--repo', repo, '--scope-from', str(capture_scope_path)],
        env=run_env,
    )
    if snapshot_result.returncode != 0:
        raise ValueError(
            f'review-snapshot.py capture failed: '
            f'{snapshot_result.stdout or snapshot_result.stderr}'
        )
    before_path = run_dir / f'round-{next_round}-before.json'
    before_path.write_text(snapshot_result.stdout, encoding='utf-8')

    dispatches, round_groups = _build_round_dispatches(
        run_dir,
        state,
        next_round,
        round_kind,
        mode,
        groups,
        manifest_path,
        role_profile,
        second_contract,
        resolver_argv,
        diff_baseline,
        scoped_untracked,
        packs_by_group,
        verified_gate,
        gate_path,
        dispositions_path,
        include_style,
        bound_acceptance,
        fix_base_dir=fix_base_dir,
        diff_base_round=diff_base_round,
    )

    state['round'] = next_round
    if round_kind != 'final-style':
        state['correctness_passes'] += 1
    dispatched_at = _format_utc(_utc_now())
    group_ids = [g['id'] for g in groups]
    round_record = {
        'round': next_round,
        'round_kind': round_kind,
        'scope_source': scope_source,
        'mode': mode,
        'manifest_path': str(manifest_path) if manifest_path else None,
        'capture_scope_path': str(capture_scope_path),
        'before_snapshot': str(before_path),
        'after_snapshot': None,
        'dispatched_at': dispatched_at,
        'role_profile': {
            'name': role_profile['name'],
            'model': role_profile['model'],
            'effort': role_profile.get('effort'),
        },
        'closed': False,
        'group_order': group_ids,
        'groups': round_groups,
        'results': {},
        'expected_acceptance_ids': expected_acceptance_ids,
        'coverage_retries': 0,
        'acceptance_retries': 0,
        'invalidated': False,
    }
    state['rounds'][str(next_round)] = round_record
    acceptance_by_group = {
        gid: [item for item in bound_acceptance if item.get('group') == gid]
        for gid in group_ids
    }
    next_step = _next_result_commands(
        run_dir,
        next_round,
        group_ids,
        round_record,
        criteria_by_group=acceptance_by_group,
    )
    _record_last_action(state, 'dispatch', next_step)
    _write_json(state_path, state)

    return {
        'action': 'dispatch',
        'round': next_round,
        'round_kind': round_kind,
        'mode': mode,
        'scope_source': scope_source,
        'documentation_only': documentation_only,
        'wave_size': 4,
        'scope_files': len(dispatch_scope),
        'scope_lines': total_lines,
        'groups': len(groups),
        'dispatch_count': len(dispatches),
        'opening_snapshot': str(before_path),
        'manifest_path': str(manifest_path) if manifest_path else None,
        'dispatches': dispatches,
        'next': next_step,
    }


def _validate_round_results(results, valid_groups, existing_finding_ids=()):
    by_group = {}
    existing_ids = set(existing_finding_ids)
    round_finding_ids = set()
    for result in results:
        if not isinstance(result, dict):
            raise ValueError('each result must be a JSON object')
        group_id = result.get('group')
        if not isinstance(group_id, str) or not group_id.strip():
            raise ValueError('each result must have a non-empty string group')
        if group_id not in valid_groups:
            raise ValueError(f'unknown group in results: {group_id}')
        if group_id in by_group:
            raise ValueError(f'duplicate group in results: {group_id}')
        if 'dispatch_seconds' in result:
            dispatch_seconds = result['dispatch_seconds']
            if (
                isinstance(dispatch_seconds, bool)
                or not isinstance(dispatch_seconds, (int, float))
                or not math.isfinite(dispatch_seconds)
                or dispatch_seconds < 0
            ):
                raise ValueError(
                    f'group {group_id}: dispatch_seconds must be a finite non-negative number'
                )
        for field_name in ('model', 'effort'):
            if field_name in result and result[field_name] is not None:
                value = result[field_name]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(
                        f'group {group_id}: {field_name} must be a non-empty string'
                    )
        if 'tool_calls' in result and result['tool_calls'] is not None:
            tool_calls = result['tool_calls']
            if (
                isinstance(tool_calls, bool)
                or not isinstance(tool_calls, int)
                or tool_calls < 0
            ):
                raise ValueError(
                    f'group {group_id}: tool_calls must be a non-negative integer'
                )
        findings = result.get('findings')
        if findings is not None:
            if not isinstance(findings, list) or not all(
                isinstance(item, dict) for item in findings
            ):
                raise ValueError(
                    f'group {group_id}: findings must be a list of JSON objects'
                )
            for item in findings:
                if 'id' in item:
                    finding_id = item['id']
                    if not isinstance(finding_id, str) or not finding_id.strip():
                        raise ValueError(
                            f'group {group_id}: finding id must be a non-empty string'
                        )
                    if finding_id in existing_ids:
                        raise ValueError(
                            f'group {group_id}: finding id already exists: {finding_id}'
                        )
                    if finding_id in round_finding_ids:
                        raise ValueError(
                            f'group {group_id}: duplicate finding id: {finding_id}'
                        )
                    round_finding_ids.add(finding_id)
                file_path = item.get('file')
                if file_path is not None and not isinstance(file_path, str):
                    raise ValueError(
                        f'group {group_id}: finding file must be a string or null'
                    )
                standard = item.get('standard')
                if standard is not None and not isinstance(standard, str):
                    raise ValueError(
                        f'group {group_id}: finding standard must be a string or null'
                    )
        by_group[group_id] = result
    return by_group


def _resolve_dispatch_seconds(result, round_record, received_dt, dispatched_at=None):
    if 'dispatch_seconds' in result:
        explicit = float(result['dispatch_seconds'])
        if explicit > 0:
            return explicit
    raw_dispatched_at = (
        round_record.get('dispatched_at') if dispatched_at is None else dispatched_at
    )
    dispatched_dt = _parse_utc(raw_dispatched_at)
    if dispatched_dt is None:
        return None
    return max(0.0, (received_dt - dispatched_dt).total_seconds())


def _merge_group_result(existing, incoming, retry_seconds, received_at):
    merged = dict(existing)
    existing_read = existing.get('read')
    incoming_read = incoming.get('read')
    if isinstance(existing_read, list) or isinstance(incoming_read, list):
        combined = []
        for item in (existing_read if isinstance(existing_read, list) else []) + (
            incoming_read if isinstance(incoming_read, list) else []
        ):
            if item not in combined:
                combined.append(item)
        merged['read'] = combined
    merged['findings'] = list(existing.get('findings') or [])

    merged_acceptance = [dict(item) for item in (existing.get('acceptance') or [])]
    index_by_id = {}
    for idx, item in enumerate(merged_acceptance):
        criterion_id = item.get('id')
        if criterion_id is not None and criterion_id not in index_by_id:
            index_by_id[criterion_id] = idx
    for item in incoming.get('acceptance') or []:
        criterion_id = item.get('id')
        if criterion_id is not None and criterion_id in index_by_id:
            merged_acceptance[index_by_id[criterion_id]] = dict(item)
        else:
            if criterion_id is not None:
                index_by_id[criterion_id] = len(merged_acceptance)
            merged_acceptance.append(dict(item))
    merged['acceptance'] = merged_acceptance

    if retry_seconds is not None:
        base_seconds = (
            float(existing['dispatch_seconds'])
            if 'dispatch_seconds' in existing
            else 0.0
        )
        merged['dispatch_seconds'] = base_seconds + retry_seconds
    merged['received_at'] = received_at
    return merged


def _build_acceptance_retry_dispatches(
    run_dir,
    state,
    round_num,
    round_record,
    results,
    blocked_evidence,
    not_reached,
    missing_acceptance,
    dispositions_path,
    run_env,
):
    repo = state['repo']
    group_ids = _group_ids(round_record)
    packets_by_group = {}
    packet_criterion_by_id = {}
    packet_order_by_id = {}
    for gid in group_ids:
        packet_path = Path(round_record['groups'][gid]['packet_path'])
        packet = _read_json(packet_path, 'dispatch packet')
        packets_by_group[gid] = (packet_path, packet)
        for idx, entry in enumerate(packet.get('acceptance') or []):
            cid = entry.get('id')
            if cid:
                packet_criterion_by_id[cid] = (gid, entry)
                packet_order_by_id[cid] = idx

    state_acceptance_by_id = {
        entry['id']: entry
        for entry in state.get('acceptance') or []
        if isinstance(entry, dict) and entry.get('id')
    }
    result_group_by_obj = {
        id(item): result['group']
        for result in results
        for item in (result.get('acceptance') or [])
    }

    gaps_by_group = {}
    seen_per_group = {}
    gap_sources = (
        ('blocked', blocked_evidence),
        ('not reached', not_reached),
        ('missing', missing_acceptance),
    )
    for default_reason, gap_list in gap_sources:
        for gap_item in gap_list:
            cid = gap_item.get('id')
            if cid and cid in packet_criterion_by_id:
                gid, packet_entry = packet_criterion_by_id[cid]
            else:
                gid = result_group_by_obj.get(id(gap_item)) or group_ids[0]
                packet_entry = {}
            seen = seen_per_group.setdefault(gid, set())
            if cid and cid in seen:
                continue
            if cid:
                seen.add(cid)
            state_entry = state_acceptance_by_id.get(cid, {}) if cid else {}
            carried_evidence = (
                list(state_entry['evidence'])
                if state_entry.get('evidence')
                else list(packet_entry.get('evidence') or [])
            )
            reason = (
                str(gap_item.get('reason') or gap_item.get('source') or '').strip()
                or default_reason
            )
            criterion = {
                'id': cid or '',
                'text': packet_entry.get('text') or gap_item.get('text', ''),
                'source': packet_entry.get('source') or gap_item.get('source', ''),
                'evidence': carried_evidence,
                'reason': reason,
                'status': gap_item.get('status') or default_reason,
            }
            gaps_by_group.setdefault(gid, []).append(criterion)

    retry_role_profile, _, retry_resolver_argv = _resolve_profiles(
        state['harness'],
        'reviewer',
        False,
        'targeted-correctness',
        state['provider'],
        None,
        repo,
        run_env,
    )
    retry_num = round_record['acceptance_retries']
    dispositions_sha = sha256_file(dispositions_path)
    retry_dispatches = []
    criteria_by_group = {}
    retry_group_ids = [gid for gid in group_ids if gid in gaps_by_group]
    for gid in retry_group_ids:
        group_criteria = sorted(
            gaps_by_group[gid],
            key=lambda item: (
                packet_order_by_id.get(item['id'], len(packet_order_by_id)),
                item['id'],
            ),
        )
        criteria_by_group[gid] = group_criteria
        orig_packet_path, orig_packet = packets_by_group[gid]
        retry_packet_path = run_dir / f'round-{round_num}-{gid}-retry-{retry_num}.json'
        retry_packet = {
            'round': round_num,
            'round_kind': 'targeted-correctness',
            'group_id': gid,
            'packet_path': str(orig_packet_path),
            'packet_sha256': sha256_file(orig_packet_path),
            'criteria': group_criteria,
            'role_profile': retry_role_profile,
            'budget': 20,
            'diff_artifact': orig_packet.get('diff_artifact'),
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'repository': repo,
        }
        _write_json(retry_packet_path, retry_packet)
        retry_packet_sha256 = sha256_file(retry_packet_path)
        retry_prompt_path = (
            run_dir / f'round-{round_num}-{gid}-retry-{retry_num}-prompt.md'
        )
        retry_prompt_text = render_dispatch_prompt(
            retry_packet,
            str(retry_packet_path),
            retry_packet_sha256,
            repo,
            retry_resolver_argv,
            str(_result_path(run_dir, round_num, gid, merge=True, retry_num=retry_num)),
            mode=round_record.get('mode'),
        )
        retry_prompt_path.write_text(retry_prompt_text, encoding='utf-8')
        retry_prompt_sha256 = sha256_file(retry_prompt_path)
        retry_dispatches.append(
            {
                'group': gid,
                'packet_path': str(retry_packet_path),
                'prompt_path': str(retry_prompt_path),
                'prompt_sha256': retry_prompt_sha256,
                'criteria_ids': [item['id'] for item in group_criteria],
                'role_profile': {
                    'name': retry_role_profile['name'],
                    'model': retry_role_profile['model'],
                    'effort': retry_role_profile['effort'],
                },
                'round_kind': 'targeted-correctness',
            }
        )
    return retry_dispatches, retry_group_ids, criteria_by_group


def _round_profile(round_record, group_id):
    profile = round_record.get('role_profile')
    if isinstance(profile, dict):
        return profile
    packet_path = (
        (round_record.get('groups') or {}).get(group_id, {}).get('packet_path')
    )
    if packet_path and Path(packet_path).is_file():
        packet = _read_json(packet_path, 'dispatch packet')
        packet_profile = packet.get('role_profile')
        if isinstance(packet_profile, dict):
            return packet_profile
    return {}


def cmd_result(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    round_num = state['round']
    if round_num <= 0:
        raise ValueError('no active round; remedy: run flow.py prepare-round first')
    round_record = state['rounds'][str(round_num)]
    if round_record.get('closed'):
        raise ValueError(
            f'round {round_num} is closed; remedy: run flow.py prepare-round'
        )
    if round_record.get('invalidated'):
        raise ValueError(
            f'round {round_num} is invalidated; remedy: run flow.py prepare-round'
        )

    raw_result = load_json_arg(args.result, '--result')
    if not isinstance(raw_result, dict):
        raise ValueError('--result must be a JSON object')

    dispositions = _load_dispositions(dispositions_path)
    existing_finding_ids = {
        finding['id'] for finding in dispositions['findings'] if 'id' in finding
    }
    stored_results = round_record.setdefault('results', {})
    incoming_group = raw_result.get('group')
    for other_group, other_result in stored_results.items():
        if other_group == incoming_group:
            continue
        for finding in other_result.get('findings') or []:
            if isinstance(finding, dict) and finding.get('id'):
                existing_finding_ids.add(finding['id'])

    by_group = _validate_round_results(
        [raw_result], set(round_record['groups']), existing_finding_ids
    )
    _iter_acceptance_items([raw_result])
    group_id = next(iter(by_group))

    received_dt = _utc_now()
    received_at = _format_utc(received_dt)
    dispatched_at = (
        round_record.get('retry_dispatched_at') or round_record.get('dispatched_at')
        if args.merge
        else round_record.get('dispatched_at')
    )
    duration = _resolve_dispatch_seconds(
        raw_result, round_record, received_dt, dispatched_at=dispatched_at
    )

    if args.merge:
        if group_id not in stored_results:
            raise ValueError(
                f'group {group_id}: --merge requires an existing stored result'
            )
        stored = _merge_group_result(
            stored_results[group_id], raw_result, duration, received_at
        )
    else:
        stored = dict(raw_result)
        if duration is not None:
            stored['dispatch_seconds'] = duration
        stored['received_at'] = received_at

    stored_results[group_id] = stored
    round_record['groups'][group_id]['received_at'] = received_at
    if duration is not None:
        round_record['groups'][group_id]['dispatch_seconds'] = stored[
            'dispatch_seconds'
        ]

    pending_retries = round_record.get('pending_retries')
    if isinstance(pending_retries, list) and group_id in pending_retries:
        round_record['pending_retries'] = [
            gid for gid in pending_retries if gid != group_id
        ]
        retry_criteria = round_record.get('retry_criteria')
        if isinstance(retry_criteria, dict):
            retry_criteria.pop(group_id, None)
        if not round_record['pending_retries']:
            round_record.pop('retry_mode', None)
            round_record.pop('retry_criteria', None)

    pending = _pending_groups(round_record)
    next_step = _next_for_open_round(run_dir, round_num, round_record, pending)
    _record_last_action(state, 'result', next_step)
    _write_json(state_path, state)

    profile = _round_profile(round_record, group_id)
    model = raw_result.get('model') or profile.get('model')
    effort = raw_result.get('effort') or profile.get('effort')
    payload = {
        'action': 'result',
        'round': round_num,
        'round_kind': round_record.get('round_kind'),
        'received': group_id,
        'pending': pending,
        'next': next_step,
    }
    if isinstance(profile.get('name'), str) and profile['name'].strip():
        payload['role'] = profile['name'].strip()
    if isinstance(model, str) and model.strip():
        payload['model'] = model.strip()
    if isinstance(effort, str) and effort.strip():
        payload['effort'] = effort.strip()
    if duration is not None:
        payload['dispatch_seconds'] = duration
    if raw_result.get('tool_calls') is not None:
        payload['tool_calls'] = raw_result['tool_calls']
    return payload


def _copy_fix_base(run_dir, round_num, repo, capture_scope_path):
    capture_scope = _read_json(capture_scope_path, 'capture scope')
    base_dir = run_dir / f'round-{round_num}-pre'
    if base_dir.exists():
        shutil.rmtree(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    repo_root = Path(repo)
    links = {}
    for rel_path in capture_scope:
        source = repo_root / rel_path
        if not os.path.lexists(source):
            continue
        if os.path.islink(source):
            links[rel_path] = os.readlink(source)
            continue
        if source.is_file():
            target = base_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    _write_json(_fix_base_links_path(base_dir), links)
    return str(base_dir)


def _close_round(
    round_record, action=None, critical_count=0, major_count=0, unmet_count=0
):
    round_record['closed'] = True
    round_record['critical_count'] = critical_count
    round_record['major_count'] = major_count
    round_record['unmet_count'] = unmet_count
    if action is not None:
        round_record['action'] = action
    round_record.pop('pending_retries', None)
    round_record.pop('retry_mode', None)
    round_record.pop('retry_criteria', None)


def cmd_ingest_round(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    run_env = {'AGENTS_RUN_ID': state['run_id']}
    round_num = state['round']
    if round_num <= 0:
        raise ValueError('no active round to ingest')
    round_record = state['rounds'][str(round_num)]
    repo = state['repo']
    group_ids = _group_ids(round_record)
    from_stored = args.results is None

    if from_stored:
        pending = _pending_groups(round_record)
        if pending:
            raise ValueError(
                f'pending group results: {", ".join(pending)}; '
                f'remedy: run flow.py result --result <json> --run-dir {run_dir}'
            )
        stored_results = round_record.get('results') or {}
        results = [stored_results[gid] for gid in group_ids]
    else:
        results = load_json_arg(args.results, '--results')
        if not isinstance(results, list):
            raise ValueError('--results must be a JSON list of group results')

    dispositions = _load_dispositions(dispositions_path)
    existing_finding_ids = {
        finding['id'] for finding in dispositions['findings'] if 'id' in finding
    }
    by_group = _validate_round_results(
        results, set(round_record['groups']), existing_finding_ids
    )
    received_dt = _utc_now()
    received_at = _format_utc(received_dt)
    dispatch_durations = []
    resolved_results = {}
    for group_id, result in by_group.items():
        entry = dict(result)
        duration = _resolve_dispatch_seconds(entry, round_record, received_dt)
        if duration is not None:
            entry['dispatch_seconds'] = duration
            round_record['groups'][group_id]['dispatch_seconds'] = duration
            dispatch_durations.append(duration)
        if 'received_at' not in entry:
            entry['received_at'] = received_at
        resolved_results[group_id] = entry
    if not from_stored:
        stored_results = round_record.setdefault('results', {})
        for group_id, entry in resolved_results.items():
            stored_results[group_id] = entry
    round_kind = round_record['round_kind']
    dispatch_metrics = {
        'dispatch_count': len(dispatch_durations),
        'dispatch_seconds': sum(dispatch_durations),
        'dispatch_seconds_max': max(dispatch_durations, default=0.0),
    }

    after_result = run_script(
        'review-snapshot.py',
        ['--repo', repo, '--scope-from', round_record['capture_scope_path']],
        env=run_env,
    )
    if after_result.returncode != 0:
        raise ValueError(
            f'review-snapshot.py capture failed: '
            f'{after_result.stdout or after_result.stderr}'
        )
    after_path = run_dir / f'round-{round_num}-after.json'
    after_path.write_text(after_result.stdout, encoding='utf-8')
    round_record['after_snapshot'] = str(after_path)

    compare_result = run_script(
        'review-snapshot.py',
        ['compare', round_record['before_snapshot'], str(after_path)],
        env=run_env,
    )
    if compare_result.returncode == 2:
        raise ValueError(
            f'review-snapshot.py compare failed: '
            f'{compare_result.stdout or compare_result.stderr}'
        )
    if compare_result.returncode == 1:
        round_record['invalidated'] = True
        _close_round(round_record, 'mutation_detected')
        _record_last_action(state, 'mutation_detected')
        _write_json(state_path, state)
        return {
            'action': 'mutation_detected',
            'round': round_num,
            'round_kind': round_kind,
            'comparison': json.loads(compare_result.stdout),
            **dispatch_metrics,
        }

    gaps = _check_coverage_gate(round_record['groups'], by_group)
    if gaps:
        round_record['coverage_retries'] += 1
        action = (
            'retry_coverage'
            if round_record['coverage_retries'] <= 1
            else 'stop_coverage_gap'
        )
        if action == 'retry_coverage':
            gap_set = {gap['group'] for gap in gaps}
            gap_groups = [gid for gid in group_ids if gid in gap_set]
            round_record['pending_retries'] = gap_groups
            round_record['retry_mode'] = 'coverage'
            round_record['retry_dispatched_at'] = _format_utc(_utc_now())
            round_record.pop('retry_criteria', None)
            next_step = _next_result_commands(
                run_dir, round_num, gap_groups, round_record
            )
            _record_last_action(state, action, next_step)
            _write_json(state_path, state)
            return {
                'action': action,
                'round': round_num,
                'round_kind': round_kind,
                'gaps': gaps,
                'next': next_step,
                **dispatch_metrics,
            }
        _close_round(round_record, action)
        _record_last_action(state, action)
        _write_json(state_path, state)
        return {
            'action': action,
            'round': round_num,
            'round_kind': round_kind,
            'gaps': gaps,
            **dispatch_metrics,
        }

    if round_kind == 'final-style':
        expected_ids = []
    elif round_record.get('expected_acceptance_ids') is not None:
        expected_ids = list(round_record['expected_acceptance_ids'])
    else:
        expected_ids = [entry['id'] for entry in state['acceptance']]
    (
        all_acceptance,
        user_decisions,
        blocked_evidence,
        not_reached,
        missing_acceptance,
    ) = _check_acceptance_gate(results, expected_ids)
    unmet_items = [item for item in all_acceptance if item.get('status') == 'unmet']
    unmet_count = len(unmet_items)
    if user_decisions:
        _close_round(round_record, 'stop_user_decision', unmet_count=unmet_count)
        _record_last_action(state, 'stop_user_decision')
        _write_json(state_path, state)
        return {
            'action': 'stop_user_decision',
            'round': round_num,
            'round_kind': round_kind,
            'items': user_decisions,
            **dispatch_metrics,
        }
    if blocked_evidence or not_reached or missing_acceptance:
        round_record['acceptance_retries'] += 1
        action = (
            'retry_acceptance'
            if round_record['acceptance_retries'] <= 1
            else 'stop_acceptance_gap'
        )
        if action == 'retry_acceptance':
            retry_dispatches, retry_group_ids, criteria_by_group = (
                _build_acceptance_retry_dispatches(
                    run_dir,
                    state,
                    round_num,
                    round_record,
                    results,
                    blocked_evidence,
                    not_reached,
                    missing_acceptance,
                    dispositions_path,
                    run_env,
                )
            )
            round_record['pending_retries'] = retry_group_ids
            round_record['retry_mode'] = 'acceptance'
            round_record['retry_criteria'] = criteria_by_group
            round_record['retry_dispatched_at'] = _format_utc(_utc_now())
            next_step = _next_result_commands(
                run_dir,
                round_num,
                retry_group_ids,
                round_record,
                merge_groups=retry_group_ids,
                criteria_by_group=criteria_by_group,
                retry_num=round_record['acceptance_retries'],
            )
            _record_last_action(state, action, next_step)
            _write_json(state_path, state)
            return {
                'action': action,
                'round': round_num,
                'round_kind': round_kind,
                'items': blocked_evidence + not_reached + missing_acceptance,
                'retry_dispatches': retry_dispatches,
                'next': next_step,
                **dispatch_metrics,
            }
        _close_round(round_record, action, unmet_count=unmet_count)
        _record_last_action(state, action)
        _write_json(state_path, state)
        return {
            'action': action,
            'round': round_num,
            'round_kind': round_kind,
            'items': blocked_evidence + not_reached + missing_acceptance,
            **dispatch_metrics,
        }

    round_findings = _record_round_findings(results, dispositions, round_num)
    _write_json(dispositions_path, dispositions)
    dispositions_sha = sha256_file(dispositions_path)
    critical_count = sum(
        1
        for finding in round_findings
        if str(finding.get('severity') or '').strip().lower() == 'critical'
    )
    major_count = sum(
        1
        for finding in round_findings
        if str(finding.get('severity') or '').strip().lower() == 'major'
    )

    if state['gate'] and not state['gate_approved']:
        round_record['fix_base_dir'] = _copy_fix_base(
            run_dir, round_num, repo, round_record['capture_scope_path']
        )
        next_step = _next_flow('approve-gate', run_dir)
        _close_round(
            round_record,
            'ask_gate_approval',
            critical_count=critical_count,
            major_count=major_count,
            unmet_count=unmet_count,
        )
        _record_last_action(state, 'ask_gate_approval', next_step)
        _write_json(state_path, state)
        return {
            'action': 'ask_gate_approval',
            'round': round_num,
            'round_kind': round_kind,
            'findings': round_findings,
            'unmet': unmet_items,
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'next': next_step,
            **dispatch_metrics,
        }

    if not round_findings and not unmet_items:
        next_step = _next_run_check(state['repo'], state['run_id'])
        _close_round(
            round_record,
            'checks_and_ready',
            critical_count=critical_count,
            major_count=major_count,
            unmet_count=unmet_count,
        )
        _record_last_action(state, 'checks_and_ready', next_step)
        _write_json(state_path, state)
        return {
            'action': 'checks_and_ready',
            'round': round_num,
            'round_kind': round_kind,
            'no_commit': state['no_commit'],
            'lockfile_checks': state['lockfile_checks'],
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'next': next_step,
            **dispatch_metrics,
        }

    has_blocking_finding = critical_count > 0 or major_count > 0
    if (
        round_kind != 'final-style'
        and state['correctness_passes'] >= state['max_correctness_passes']
        and (unmet_items or has_blocking_finding)
    ):
        _close_round(
            round_record,
            'stop_budget_exhausted',
            critical_count=critical_count,
            major_count=major_count,
            unmet_count=unmet_count,
        )
        _record_last_action(state, 'stop_budget_exhausted')
        _write_json(state_path, state)
        return {
            'action': 'stop_budget_exhausted',
            'round': round_num,
            'round_kind': round_kind,
            'unresolved_findings': round_findings,
            'unmet': unmet_items,
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            **dispatch_metrics,
        }

    run_mode = state.get('mode') or DEFAULT_CLOSEOUT_MODE
    allow_code_design_terminal = (
        run_mode in FIX_DELTA_MODES and round_kind == 'post-exit-correctness'
    )
    has_code_design = any(
        'code-design' in str(f.get('standard') or '').lower() for f in round_findings
    )
    is_terminal_fix = (
        bool(round_findings)
        and unmet_count == 0
        and not has_blocking_finding
        and (allow_code_design_terminal or not has_code_design)
    )
    action = 'fix_terminal' if is_terminal_fix else 'fix'
    next_step = _next_record_fixes(run_dir, round_num, round_findings)
    round_record['fix_base_dir'] = _copy_fix_base(
        run_dir, round_num, repo, round_record['capture_scope_path']
    )
    _close_round(
        round_record,
        action,
        critical_count=critical_count,
        major_count=major_count,
        unmet_count=unmet_count,
    )
    _record_last_action(state, action, next_step)
    _write_json(state_path, state)

    return {
        'action': action,
        'round': round_num,
        'round_kind': round_kind,
        'worker_batches': _partition_worker_batches(round_findings),
        'unmet': unmet_items,
        'dispositions_path': str(dispositions_path),
        'dispositions_sha256': dispositions_sha,
        'next': next_step,
        **dispatch_metrics,
    }
