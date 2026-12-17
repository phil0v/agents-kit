import argparse
import concurrent.futures
import contextlib
import difflib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None

from repository import DIFF_ENV_STRIP, clean_git_env

from .delta_context import bound_fix_delta
from .diff_format import (
    BINARY_DIFF_LINE,
    NO_NEWLINE_DIFF_LINE,
    NULL_DIFF_LABEL,
    split_lines_at_newline,
)
from .fixes import (
    _derive_fix_changed_files,
    _partition_worker_batches,
    _record_round_findings,
)
from .gates import (
    _check_acceptance_gate,
    _check_coverage_gate,
    _iter_acceptance_items,
    _run_or_reuse_style_gate,
    run_sync_check,
)
from .manifest_core import (
    GIT_SUBPROCESS_TIMEOUT_SECONDS,
    MAX_GROUP_LINES,
    baseline_diff_argv,
    build_protected_diff_argv,
    effective_max_group_files,
    group_matches_criterion,
    init_manifest,
    load_json_arg,
    per_path_line_details,
    untracked_paths,
    validate_manifest,
)
from .prompts import (
    INLINE_DIFF_MAX_LINES,
    INLINE_PACK_MAX_BYTES,
    _read_bounded_text,
    extract_diff_baseline,
    render_dispatch_prompt,
    render_post_exit_resume_prompt,
    render_resume_retry_prompt,
    render_worker_fix_prompt,
)
from .verify_findings import deduplicate_findings, verify_findings
from .state import (
    DEFAULT_CLOSEOUT_MODE,
    SCRIPTS_DIR,
    _acceptance_pinned_paths,
    _apply_added_paths,
    _cleanup_worktree_if_active,
    _closed_rounds,
    _default_cache_dir,
    _fix_base_links_path,
    _format_utc,
    _group_ids,
    _load_dispositions,
    _merge_check_results,
    _next_flow,
    _next_for_open_round,
    _next_record_fixes,
    _next_result_commands,
    _next_run_check,
    _normalize_added_arg,
    _normalize_repo_path,
    _parse_utc,
    _pending_groups,
    _read_json,
    _record_last_action,
    _repo_verdicts_cache_path,
    _result_path,
    _state_paths,
    _unevaluated_acceptance,
    _utc_now,
    _write_json,
    auto_check_signals,
    collect_async_checks,
    execute_check_specs,
    INGEST_CHECK_WAIT_SECONDS,
    is_failed_check,
    launch_async_checks,
    load_fix_base_links,
    record_engine_checks,
    round_check_failures,
    run_inline_checks,
    run_script,
    select_auto_checks,
    sha256_file,
    verdicts_for_baseline,
)
from .verification_skip import (
    SKIP_REASON,
    assess_mechanical_delta,
    post_fix_checks_blocker,
)
from .worktree import (
    active_worktree_path,
    create_review_worktree,
    materialize_scope,
)


def _active_review_repo(state):
    return active_worktree_path(state) or state['repo']


def _ensure_review_worktree(state, newly_added=()):
    if not state.get('isolated_worktree'):
        return state['repo']
    wt_path = active_worktree_path(state)
    blocked = set(state.get('blocked_secrets') or ())
    materialize_paths = sorted(
        (set(state['original_scope']) | set(state['added_paths'])) - blocked
    )
    if wt_path is None:
        state['review_worktree'] = create_review_worktree(
            state['repo'],
            state['baseline'],
            state.get('baseline_commit'),
            materialize_paths,
        )
        return state['review_worktree']['path']
    if (
        state.get('round', 0) > 0
        or (state.get('last_action') or {}).get('action') == 'fix_style_gate'
    ):
        materialize_scope(state['repo'], wt_path, materialize_paths)
    elif newly_added:
        allowed_added = [path for path in newly_added if path not in blocked]
        if allowed_added:
            materialize_scope(state['repo'], wt_path, allowed_added)
    return wt_path


def _effective_diff_baseline(state, active_repo):
    diff_baseline = state['current_baseline'] or state['baseline']
    if (
        active_repo != state['repo']
        and not state['current_baseline']
        and diff_baseline != '--cached'
        and state.get('baseline_commit')
    ):
        return state['baseline_commit']
    return diff_baseline


def _resolve_profiles(
    harness,
    profile_role,
    include_style,
    round_kind,
    provider,
    gate_path,
    repo,
    run_env,
    supported_efforts=None,
):
    batch = include_style and profile_role == 'reviewer'
    role_arg = 'reviewer,style-reviewer' if batch else profile_role
    cli_args = ['--harness', harness, '--role', role_arg, '--round-kind', round_kind]
    if provider:
        cli_args.extend(['--provider', provider])
    if gate_path is not None and (profile_role == 'style-reviewer' or batch):
        cli_args.extend(['--gate-report', str(gate_path), '--repo', repo])
    if supported_efforts:
        cli_args.extend(['--supported-efforts', ','.join(supported_efforts)])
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


FOLLOW_UP_ROUND_KINDS = ('post-exit-correctness', 'final-style')
NARROWED_SCOPE_SOURCES = ('fix-changed', 'changed-since-last', 'prior-verdicts')
CLOSED_DISPOSITIONS = frozenset({'fixed', 'declined'})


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


def _owner_value(owners):
    if not owners:
        return None
    return owners[0] if len(owners) == 1 else owners


def _paths_groups(paths, owner_by_path):
    return _owner_value(sorted({owner_by_path[p] for p in paths if p in owner_by_path}))


def _recorded_group_binding(paths, owner_by_path):
    if paths is None or not all(p in owner_by_path for p in paths):
        return None
    return _paths_groups(paths, owner_by_path)


def _narrowed_binding_group(entry, group_ids, owner_by_path, recorded_group_paths):
    paths = entry.get('paths')
    group = entry.get('group')
    if paths:
        return _paths_groups(paths, owner_by_path)
    if group is not None:
        if isinstance(group, list):
            return _owner_value([gid for gid in group if gid in group_ids])
        recorded = _recorded_group_binding(
            recorded_group_paths.get(group), owner_by_path
        )
        if recorded is not None:
            return recorded
        if recorded_group_paths:
            return None
        return group if group in group_ids else None
    return None


def _full_scope_binding_group(entry, group_ids, owner_by_path):
    group = entry.get('group')
    paths = entry.get('paths')
    if isinstance(group, list):
        matched = _owner_value([gid for gid in group if gid in group_ids])
        if matched is not None:
            return matched
    if isinstance(group, str) and group in group_ids:
        return group
    if paths:
        owners = _paths_groups(paths, owner_by_path)
        if owners is not None:
            return owners
    if entry.get('evidence'):
        return group_ids[0]
    return _owner_value(list(group_ids))


def _bind_acceptance_for_manifest(state, groups, round_kind, scope_source):
    group_ids = [g['id'] for g in groups]
    owner_by_path = {p: g['id'] for g in groups for p in g['paths']}
    narrowed = scope_source in NARROWED_SCOPE_SOURCES
    recorded_group_paths = _initial_group_paths(state['rounds']) if narrowed else None
    bound = []
    for entry in state['acceptance']:
        item = {
            'id': entry['id'],
            'text': entry['text'],
            'source': entry['source'],
        }
        carried = entry.get('evidence') or [f'prior: {entry["id"]}']
        if round_kind == 'final-style' or (
            entry.get('evidence')
            and (
                round_kind != 'initial-correctness' or scope_source == 'prior-verdicts'
            )
        ):
            item['evidence'] = carried
            bound.append(item)
            continue
        if narrowed:
            group_id = _narrowed_binding_group(
                entry, group_ids, owner_by_path, recorded_group_paths
            )
            if (
                group_id is None
                and scope_source == 'prior-verdicts'
                and not entry.get('evidence')
                and not entry.get('paths')
                and entry.get('group') is None
            ):
                group_id = _owner_value(list(group_ids))
        else:
            group_id = _full_scope_binding_group(entry, group_ids, owner_by_path)
        if group_id is None:
            item['evidence'] = carried
        else:
            item['group'] = group_id
        bound.append(item)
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
    cache_dir = _default_cache_dir(
        'AGENTS_CONTEXT_PACK_CACHE_DIR',
        'context-pack',
        Path(run_dir) / 'context-pack-cache',
    )
    cli_args = [
        '--repo',
        repo,
        '--files-from',
        str(files_json),
        '--cache-dir',
        cache_dir,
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
        split_lines_at_newline(old_bytes.decode('utf-8'))
        if old_bytes is not None
        else []
    )
    new_lines = (
        split_lines_at_newline(new_bytes.decode('utf-8'))
        if new_bytes is not None
        else []
    )
    return ''.join(
        line if line.endswith('\n') else f'{line}\n{NO_NEWLINE_DIFF_LINE}\n'
        for line in difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=fromfile,
            tofile=tofile,
            n=FIX_DELTA_CONTEXT_LINES,
        )
    )


def _execute_fix_delta_artifact(
    repo, run_dir, round_num, group_id, diff_baseline, paths, fix_base_dir
):
    base_argv = baseline_diff_argv(diff_baseline, paths)
    argv = build_protected_diff_argv(base_argv, paths)
    links = load_fix_base_links(fix_base_dir)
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
    active_repo=None,
    diff_baseline=None,
):
    repo = active_repo or state['repo']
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
        'baseline': diff_baseline or state['baseline'],
        'current_baseline': state['current_baseline'] or None,
        'context_pack': [],
        'group': None,
        'auto_groups': True,
        'balanced_groups': True,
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


LENS_SPECS = (
    (
        'core',
        'Correctness, logic errors, security vulnerabilities, data-flow integrity, and invariants.',
    ),
    (
        'verify',
        'Test coverage, edge cases, error paths, boundary conditions, and acceptance contracts.',
    ),
)


def _expand_lens_groups(groups, packs_by_group, bound_acceptance):
    group_ids = {group['id'] for group in groups}
    expanded_groups = []
    expanded_packs = {}
    for group in groups:
        gid = group['id']
        for lens_name, lens_focus in LENS_SPECS:
            lid = f'{gid}-{lens_name}'
            expanded_groups.append(
                {
                    'id': lid,
                    'base_group': gid,
                    'paths': group['paths'],
                    'lens': lens_name,
                    'lens_focus': lens_focus,
                }
            )
            if gid in packs_by_group:
                expanded_packs[lid] = packs_by_group[gid]
    expanded_acceptance = []
    for item in bound_acceptance:
        updated = dict(item)
        owner = updated.get('group')
        if isinstance(owner, str) and owner in group_ids:
            updated['group'] = f'{owner}-verify'
        elif isinstance(owner, list):
            updated['group'] = [
                f'{gid}-verify' if gid in group_ids else gid for gid in owner
            ]
        expanded_acceptance.append(updated)
    return expanded_groups, expanded_packs, expanded_acceptance


def _consolidate_lens_results(results):
    tagged = []
    for result in results:
        gid = result['group']
        for finding in result.get('findings') or []:
            copy_item = dict(finding)
            copy_item['_lens_group'] = gid
            tagged.append(copy_item)
    deduped = deduplicate_findings(tagged)
    kept_by_group = {result['group']: [] for result in results}
    for item in deduped:
        gid = item.pop('_lens_group')
        kept_by_group.setdefault(gid, []).append(item)
    return [
        {**result, 'findings': kept_by_group[result['group']]} for result in results
    ]


def _eligible_post_exit_resume(state, dispositions_path, dispatch_scope, groups):
    if (state.get('mode') or DEFAULT_CLOSEOUT_MODE) == 'thorough':
        return None
    if not dispatch_scope or len(dispatch_scope) > 2 or len(groups) != 1:
        return None
    closed = _closed_rounds(state)
    if not closed:
        return None
    prior = closed[-1]
    if prior.get('lenses'):
        return None
    if prior.get('critical_count', 0) > 0:
        return None
    dispositions = _load_dispositions(dispositions_path)
    prior_round = prior.get('round')
    for item in dispositions.get('findings') or []:
        if item.get('round') != prior_round:
            continue
        severity = str(item.get('severity') or '').strip().lower()
        standard = str(item.get('standard') or '').lower()
        if severity == 'critical' or 'code-design' in standard:
            return None
        if severity == 'major' and not standard:
            return None
    scope_set = set(dispatch_scope)
    prior_groups = prior.get('groups') or {}
    for gid, group_rec in prior_groups.items():
        if scope_set.issubset(set(group_rec.get('paths') or [])):
            agent_id = _group_agent_id(prior, gid)
            if agent_id:
                return agent_id
    return None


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
    resume_agent_id=None,
    active_repo=None,
):
    repo = active_repo or state['repo']
    dispositions_sha = sha256_file(dispositions_path)
    dispatches = []
    round_groups = {}
    carried_evidence = [item for item in bound_acceptance if item.get('group') is None]
    fix_base_symlinks = set()
    if fix_base_dir is not None:
        fix_base_symlinks = set(load_fix_base_links(fix_base_dir))

    diff_results = {}
    if fix_base_dir is None and len(groups) > 1:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(4, len(groups))
        ) as executor:
            futures = {
                executor.submit(
                    _execute_diff_artifact,
                    repo,
                    run_dir,
                    next_round,
                    group['id'],
                    diff_baseline,
                    group['paths'],
                ): group['id']
                for group in groups
            }
            for future in concurrent.futures.as_completed(futures):
                gid = futures[future]
                diff_results[gid] = future.result()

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
        elif group_id in diff_results:
            diff_argv, diff_artifact = diff_results[group_id]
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
                item
                for item in bound_acceptance
                if group_matches_criterion(item, group_id)
            ],
            'carried_evidence': carried_evidence,
            'constraints': state['constraints'],
            'check_results': state.get('check_results') or [],
            'include_style_section': include_style,
        }
        if group.get('lens'):
            packet['lens'] = group['lens']
            packet['lens_focus'] = group.get('lens_focus')
        diff_text = None
        if (
            isinstance(diff_artifact, dict)
            and (diff_artifact.get('lines') or 0) <= INLINE_DIFF_MAX_LINES
        ):
            diff_text = _read_bounded_text(diff_artifact.get('path'))
        if fix_base_dir is not None:
            packet['diff_kind'] = FIX_DELTA_DIFF_KIND
            packet['diff_base_round'] = diff_base_round
            packet['delta_context'] = bound_fix_delta(
                diff_text, repo, fix_base_symlinks, group_paths
            )
        packet['repository'] = repo
        packet_path = run_dir / f'round-{next_round}-{group_id}-packet.json'
        _write_json(packet_path, packet)
        packet_sha256 = sha256_file(packet_path)
        prompt_path = run_dir / f'round-{next_round}-{group_id}-prompt.md'
        result_out = str(_result_path(run_dir, next_round, group_id))
        use_resume = bool(resume_agent_id and len(groups) == 1)
        if use_resume:
            prompt_text = render_post_exit_resume_prompt(
                packet,
                result_out,
                diff_text,
                packet['check_results'],
                dispositions_path,
            )
        else:
            prompt_text = render_dispatch_prompt(
                packet,
                str(packet_path),
                packet_sha256,
                repo,
                resolver_argv,
                result_out,
            )
        prompt_path.write_text(prompt_text, encoding='utf-8')
        prompt_sha256 = sha256_file(prompt_path)
        round_groups[group_id] = {
            'id': group_id,
            'base_group': group.get('base_group', group_id),
            'lens': group.get('lens'),
            'paths': group_paths,
            'packet_path': str(packet_path),
            'prompt_path': str(prompt_path),
            'context_pack': packs_by_group.get(group_id),
        }
        if use_resume:
            round_groups[group_id]['agent_id'] = resume_agent_id
        dispatch_item = {
            'group': group_id,
            'role': role_profile['name'],
            'model': role_profile['model'],
            'effort': role_profile['effort'],
            'dispatch_mode': 'resume' if use_resume else 'fresh',
            'packet_path': str(packet_path),
            'prompt_path': str(prompt_path),
            'prompt_sha256': prompt_sha256,
            'result_path': result_out,
            'manifest_path': str(manifest_path) if manifest_path else None,
            'diff_artifact': diff_artifact,
            'context_pack': packs_by_group.get(group_id),
        }
        if use_resume:
            dispatch_item['resume_agent_id'] = resume_agent_id
        if 'routed_effort' in role_profile:
            dispatch_item['routed_effort'] = role_profile['routed_effort']
        if 'delta_context' in packet:
            dispatch_item['review_scope'] = packet['delta_context']['review_scope']
        if group.get('lens'):
            dispatch_item['lens'] = group['lens']
        if repo != state['repo']:
            dispatch_item['review_worktree'] = repo
        dispatches.append(dispatch_item)
    return dispatches, round_groups


def _require_inside_eligible(paths, eligible, source, remedy):
    outside = sorted(set(paths) - set(eligible))
    if outside:
        raise ValueError(
            f'{source} outside eligible scope: {outside}; remedy: {remedy}'
        )


def _resolve_dispatch_scope(args, state, round_kind, active_repo=None):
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
            'record the path with --added, or pass --full-scope '
            'instead of --changed-since-last',
        )
        return dispatch_scope, 'changed-since-last'
    if (
        round_kind == 'initial-correctness'
        and not args.full_scope
        and state.get('prior_verdicts')
    ):
        repo_root = Path(active_repo or state['repo'])
        prior_verdicts = state['prior_verdicts']
        pinned_paths = _acceptance_pinned_paths(state.get('acceptance'))
        remaining = []
        skipped = []
        for rel_path in state['round_scope']:
            if rel_path not in pinned_paths:
                expected_sha = prior_verdicts.get(rel_path)
                if expected_sha and os.path.lexists(repo_root / rel_path):
                    try:
                        if sha256_file(repo_root / rel_path) == expected_sha:
                            skipped.append(rel_path)
                            continue
                    except OSError:
                        pass
            remaining.append(rel_path)
        if skipped and (
            remaining or not _unevaluated_acceptance(state.get('acceptance'))
        ):
            return remaining, 'prior-verdicts'
    if round_kind not in FOLLOW_UP_ROUND_KINDS or args.full_scope:
        return list(state['round_scope']), 'full-scope'
    if not state['fix_changed_files']:
        return list(state['round_scope']), 'empty-fix-record'
    dispatch_scope = sorted(set(state['fix_changed_files']) | set(state['added_paths']))
    _require_inside_eligible(
        dispatch_scope,
        state['round_scope'],
        'fix-changed files',
        'record the path with --added, or pass --full-scope or --changed-since-last',
    )
    return dispatch_scope, 'fix-changed'


def _blocking_finding_paths(findings, last_round, eligible):
    """Return paths that open or last-round findings pin, or None when a pinned path is unknown."""
    blocked = set()
    for item in findings:
        is_open = item.get('disposition') not in CLOSED_DISPOSITIONS
        if not is_open and item.get('round') != last_round:
            continue
        try:
            rel_path = _normalize_repo_path(item.get('file') or '')
        except ValueError:
            return None
        if rel_path not in eligible:
            return None
        blocked.add(rel_path)
    return blocked


def _is_unchanged_file(base_dir, links, repo_root, rel_path):
    if rel_path in links:
        return False
    old_path = base_dir / rel_path
    new_path = repo_root / rel_path
    if old_path.is_symlink() or new_path.is_symlink():
        return False
    if not (old_path.is_file() and new_path.is_file()):
        return False
    try:
        return sha256_file(old_path) == sha256_file(new_path)
    except OSError:
        return False


def _reviewed_style(record):
    return bool(record.get('include_style_section')) or (
        record.get('round_kind') == 'final-style'
    )


def unchanged_reviewed_paths(state, paths, findings, active_repo, round_kind, keep=()):
    """Return the paths the last closed round reviewed that still hold its content and carry no open or last-round finding.

    A final-style round counts only a last round that reviewed style, and only the files that round dispatched.
    """
    closed = _closed_rounds(state)
    if not closed:
        return []
    record = closed[-1]
    final_style = round_kind == 'final-style'
    if final_style and not _reviewed_style(record):
        return []
    fix_base_dir = record.get('fix_base_dir')
    if not fix_base_dir or not Path(fix_base_dir).is_dir():
        return []
    blocked = _blocking_finding_paths(
        findings, record.get('round'), set(state['round_scope'])
    )
    if blocked is None:
        return []
    reviewed = {
        rel_path
        for group in (record.get('groups') or {}).values()
        for rel_path in group.get('paths') or ()
    }
    if not final_style:
        reviewed |= set(record.get('unchanged_skipped') or ())
    base_dir = Path(fix_base_dir)
    links = load_fix_base_links(base_dir)
    held = blocked | set(keep) | _acceptance_pinned_paths(state.get('acceptance'))
    return [
        rel_path
        for rel_path in paths
        if rel_path in reviewed
        and rel_path not in held
        and _is_unchanged_file(base_dir, links, Path(active_repo), rel_path)
    ]


def decorative_tests_blocker(vr_payload, report_path=None):
    blocker = {
        'code': 'decorative_tests',
        'message': (
            'Scoped tests passed at baseline without production edits; '
            'add a test that fails without the fix.'
        ),
        'prod_paths': vr_payload.get('prod_paths') or [],
        'test_paths': vr_payload.get('test_paths') or [],
        'checks': vr_payload.get('checks') or [],
    }
    if report_path is not None:
        blocker['report_path'] = str(report_path)
    return blocker


def run_verify_regression(
    repo,
    scope_paths,
    report_path,
    baseline='HEAD',
    run_id=None,
    run_env=None,
):
    report_target = Path(report_path)
    report_target.parent.mkdir(parents=True, exist_ok=True)
    scope_target = report_target.with_name(f'{report_target.stem}-scope.json')
    _write_json(scope_target, list(scope_paths or []))
    effective_baseline = 'HEAD' if not baseline or baseline == '--cached' else baseline
    vr_args = [
        '--repo',
        repo,
        '--baseline',
        effective_baseline,
        '--scope-from',
        f'@{scope_target}',
    ]
    if run_id:
        vr_args.extend(['--run-id', run_id])
    proc = run_script('verify-regression.py', vr_args, env=run_env)
    if proc.returncode not in (0, 1) or not proc.stdout.strip():
        raise ValueError(
            f'verify-regression.py failed (rc={proc.returncode}): '
            f'{proc.stdout or proc.stderr}'
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f'invalid verify-regression.py output: {exc}') from exc
    if not isinstance(payload, dict) or 'status' not in payload:
        raise ValueError('incomplete verify-regression.py payload')
    report_target.write_text(
        json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )
    check_entry = {
        'command': [
            sys.executable,
            str(SCRIPTS_DIR / 'verify-regression.py'),
            *vr_args,
        ],
        'exit_status': proc.returncode,
        'log_path': str(report_target),
        'cached': False,
    }
    return check_entry, payload


def _record_verify_regression_result(state, vr_check_entry, vr_payload):
    _merge_check_results(state, [vr_check_entry])
    state['regression_verification'] = vr_payload
    log_path = vr_check_entry['log_path']
    for item in reversed(state.get('check_results') or []):
        if item.get('log_path') == log_path:
            return item
    return vr_check_entry


def run_state_regression(state, run_dir, report_name, scope_paths, baseline, run_env):
    """Run verify-regression on the main checkout and record it in `state`."""
    vr_check_entry, vr_payload = run_verify_regression(
        state['repo'],
        scope_paths,
        Path(run_dir) / report_name,
        baseline=baseline,
        run_id=state['run_id'],
        run_env=run_env,
    )
    return _record_verify_regression_result(
        state, vr_check_entry, vr_payload
    ), vr_payload


def is_decorative(vr_payload):
    return (
        isinstance(vr_payload, dict) and vr_payload.get('status') == 'decorative_tests'
    )


def decorative_stop_output(vr_payload, report_path=None, **fields):
    return {
        'action': 'stop_decorative_tests',
        **fields,
        'regression_verification': vr_payload,
        'blocker': decorative_tests_blocker(vr_payload, report_path),
    }


def run_initial_regression(init_output):
    """Verify regression for a `start` run that needs no review round."""
    run_dir, state_path, _ = _state_paths(init_output['run_dir'])
    state = _read_json(state_path, 'flow-state.json')
    vr_entry, vr_payload = run_state_regression(
        state,
        run_dir,
        'round-0-verify-regression.json',
        state.get('round_scope') or [],
        state.get('current_baseline') or state.get('baseline'),
        {'AGENTS_RUN_ID': state['run_id']},
    )
    if is_decorative(vr_payload):
        _record_last_action(state, 'stop_decorative_tests')
        _write_json(state_path, state)
        return decorative_stop_output(
            vr_payload,
            vr_entry['log_path'],
            run_dir=init_output['run_dir'],
            run_id=init_output['run_id'],
            repo=init_output['repo'],
            harness=init_output['harness'],
            check_results=state['check_results'],
            init=init_output,
        )
    _write_json(state_path, state)
    return {
        **init_output,
        'regression_verification': vr_payload,
        'check_results': state['check_results'],
    }


def _hash_existing(repo, paths):
    digests = {}
    for rel_path in paths:
        try:
            digests[rel_path] = sha256_file(Path(repo) / rel_path)
        except OSError:
            continue
    return digests


def _run_style_gate_on_checkout(
    run_dir, state, review_repo, paths, dispatch_scope, run_env
):
    """Run the mutating style gate on the main checkout, then copy its edits into the review worktree."""
    existing = [p for p in paths if os.path.lexists(Path(state['repo']) / p)]
    isolated = review_repo != state['repo']
    before = _hash_existing(state['repo'], existing) if isolated else {}
    gate_result = _run_or_reuse_style_gate(
        run_dir, state, existing, dispatch_scope, run_env
    )
    if isolated:
        after = _hash_existing(state['repo'], existing)
        formatted = sorted(p for p, digest in after.items() if before.get(p) != digest)
        if formatted:
            materialize_scope(state['repo'], review_repo, formatted)
    return gate_result


def cmd_prepare_round(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    run_env = {'AGENTS_RUN_ID': state['run_id']}

    round_kind = args.round_kind or (
        'initial-correctness' if state['round'] == 0 else 'post-exit-correctness'
    )
    if (
        round_kind != 'final-style'
        and state['correctness_passes'] >= state['max_correctness_passes']
    ):
        raise ValueError('pass_budget_exhausted: max correctness passes reached')

    newly_added = []
    if args.added is not None:
        raw_added = load_json_arg(args.added, '--added')
        _apply_added_paths(state, raw_added)
        normalized = _normalize_added_arg(raw_added)
        if isinstance(normalized, dict):
            newly_added = sorted({_normalize_repo_path(p) for p in normalized})

    incoming_checks = []
    if getattr(args, 'check_results', None) is not None:
        raw_check_results = load_json_arg(args.check_results, '--check-results')
        incoming_checks = _merge_check_results(state, raw_check_results)

    if round_kind in FOLLOW_UP_ROUND_KINDS:
        state['fix_changed_files'] = sorted(
            set(state.get('fix_changed_files', []))
            | set(state['last_fix_changed_files'])
        )
        current_record = state['rounds'].get(str(state['round'])) or {}
        if current_record.get('superseded_by_checks') or current_record.get(
            'delta_check_failures'
        ):
            state['fix_changed_files'] = sorted(
                set(state['fix_changed_files'])
                | (_derive_fix_changed_files(state) & set(state['round_scope']))
            )
    repo = _ensure_review_worktree(state, newly_added=newly_added)
    dispatch_scope, scope_source = _resolve_dispatch_scope(
        args, state, round_kind, active_repo=repo
    )
    unchanged_skipped = []
    if scope_source == 'fix-changed':
        unchanged_skipped = unchanged_reviewed_paths(
            state,
            dispatch_scope,
            _load_dispositions(dispositions_path)['findings'],
            repo,
            round_kind,
            keep=newly_added,
        )
        if len(unchanged_skipped) < len(dispatch_scope):
            dispatch_scope = [p for p in dispatch_scope if p not in unchanged_skipped]
        else:
            unchanged_skipped = []

    # Checks and regression run on the main checkout: an isolated review
    # worktree lacks gitignored dependencies and build state.
    check_repo = state['repo']
    check_specs = list(getattr(args, 'check', None) or [])
    auto_selection = None
    if getattr(args, 'auto_checks', False):
        target_paths = dispatch_scope or state.get('round_scope') or []
        auto_selection = select_auto_checks(check_repo, target_paths, run_env=run_env)
        check_specs.extend(auto_selection['checks'])
    async_mode = bool(getattr(args, 'async_checks', False))
    if getattr(args, 'verify_regression', False):
        state['verify_regression'] = True
    verify_reg = bool(state.get('verify_regression'))
    diff_baseline = _effective_diff_baseline(state, repo)
    reg_scope = sorted(set(state.get('round_scope') or ()) | set(dispatch_scope or ()))
    vr_payload = None
    verification_skipped, skip_checks, stop_action = _assess_verification_skip(
        run_dir,
        state,
        state_path,
        dispositions_path,
        round_kind,
        eligible=bool(dispatch_scope) and not newly_added and not async_mode,
        check_repo=check_repo,
        check_specs=check_specs,
        incoming_checks=incoming_checks,
        run_env=run_env,
    )
    if stop_action is not None:
        return stop_action
    if skip_checks:
        check_specs = []
    if not dispatch_scope or verification_skipped is not None:
        if verification_skipped is not None or (
            scope_source == 'prior-verdicts'
            and not _unevaluated_acceptance(state.get('acceptance'))
        ):
            inline_checks, launched_async = execute_check_specs(
                check_repo,
                state['run_id'],
                run_dir,
                state,
                check_specs,
                async_mode,
                run_env=run_env,
            )
            inline_checks = skip_checks + inline_checks
            vr_entry = None
            if verify_reg:
                vr_entry, vr_payload = run_state_regression(
                    state,
                    run_dir,
                    f'round-{state["round"]}-verify-regression.json',
                    reg_scope,
                    diff_baseline,
                    run_env,
                )
                inline_checks.append(vr_entry)
            _cleanup_worktree_if_active(state)
            if is_decorative(vr_payload):
                _record_last_action(state, 'stop_decorative_tests')
                out = decorative_stop_output(
                    vr_payload,
                    vr_entry['log_path'],
                    round=state['round'],
                    round_kind=round_kind,
                    scope_source=scope_source,
                    prior_verified_paths=state.get('prior_verified_paths') or [],
                )
            else:
                next_step = (
                    _next_flow('collect-checks', run_dir)
                    if state.get('async_checks')
                    else _next_run_check(check_repo, state['run_id'], run_dir=run_dir)
                )
                _record_last_action(state, 'checks_and_ready', next_step)
                out = {
                    'action': 'checks_and_ready',
                    'round': state['round'],
                    'round_kind': round_kind,
                    'scope_source': scope_source,
                    'prior_verified_paths': state.get('prior_verified_paths') or [],
                    'next': next_step,
                }
                if verification_skipped is not None:
                    out['verification_skipped'] = verification_skipped
                    state['verification_skipped'] = verification_skipped
                if unchanged_skipped:
                    out['unchanged_skipped'] = unchanged_skipped
                if vr_payload is not None:
                    out['regression_verification'] = vr_payload
            _write_json(state_path, state)
            if inline_checks:
                out['check_results'] = inline_checks
            if launched_async:
                out['async_checks'] = launched_async
            if auto_selection is not None:
                out['auto_checks'] = auto_check_signals(auto_selection)
            return out
        raise ValueError('empty round scope: nothing to inspect')

    gate_pending = bool(state['gate'] and not state['gate_approved'])
    gate_checks = []
    verified_gate = False
    gate_path = None
    documentation_only = False
    if not gate_pending:
        fix_action, documentation_only, verified_gate, gate_path = (
            _run_style_gate_on_checkout(
                run_dir,
                state,
                repo,
                sorted(set(state['round_scope']) | set(dispatch_scope)),
                dispatch_scope,
                run_env,
            )
        )
        state['style_gate_report'] = str(gate_path) if gate_path else None
        state['documentation_only'] = documentation_only
        if fix_action is None:
            fix_action, sync_result = run_sync_check(run_dir, state, run_env)
            if sync_result is not None:
                gate_checks.append(sync_result)
        if fix_action is not None:
            extra = ('--round-kind', args.round_kind) if args.round_kind else ()
            fix_action['round_kind'] = round_kind
            fix_action['next'] = _next_flow('prepare-round', run_dir, *extra)
            if gate_checks:
                fix_action['check_results'] = gate_checks
            _record_last_action(state, fix_action['action'], fix_action['next'])
            _write_json(state_path, state)
            return fix_action

    next_round = state['round'] + 1
    capture_scope = sorted(
        (set(state['original_scope']) | set(state['added_paths']))
        - set(state['terminal_evidence'])
    )
    capture_scope_path = run_dir / f'round-{next_round}-capture-scope.json'
    _write_json(capture_scope_path, capture_scope)

    inline_checks = skip_checks + gate_checks
    delta_check_failures = []
    launched_async = []
    sync_checks = check_specs if (check_specs and not async_mode) else []
    if check_specs and async_mode and not gate_pending:
        launched_async = launch_async_checks(
            check_repo,
            state['run_id'],
            run_dir,
            state,
            check_specs,
            run_env=run_env,
        )
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=2 + int(bool(sync_checks)) + int(verify_reg)
    ) as prep_pool:
        snapshot_future = prep_pool.submit(
            run_script,
            'review-snapshot.py',
            ['--repo', repo, '--scope-from', str(capture_scope_path)],
            env=run_env,
        )
        checks_future = (
            prep_pool.submit(
                run_inline_checks,
                check_repo,
                state['run_id'],
                run_dir,
                sync_checks,
                run_env=run_env,
            )
            if sync_checks
            else None
        )
        regression_future = (
            prep_pool.submit(
                run_verify_regression,
                check_repo,
                reg_scope,
                run_dir / f'round-{next_round}-verify-regression.json',
                baseline=diff_baseline,
                run_id=state['run_id'],
                run_env=run_env,
            )
            if verify_reg
            else None
        )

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
            len(dispatch_scope) <= effective_max_group_files(total_lines)
            and total_lines <= MAX_GROUP_LINES
            and max_file_lines <= MAX_GROUP_LINES
        )

        diff_base_round, fix_base_dir = _last_closed_fix_base(state, round_kind)
        include_style = (
            (not documentation_only) or gate_pending
        ) and fix_base_dir is None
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
            supported_efforts=state.get('supported_efforts'),
        )

        if is_fast_path:
            mode = 'fast-path'
            manifest_path = None
            groups = [{'id': 'g1', 'paths': dispatch_scope}]
            bound_acceptance = _bind_acceptance_for_manifest(
                state, groups, round_kind, scope_source
            )
            packs_by_group, _ = (
                _build_group_packs(
                    run_dir, next_round, groups, repo, role_profile, run_env
                )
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
                active_repo=repo,
                diff_baseline=diff_baseline,
            )

        snapshot_result = snapshot_future.result()
        if checks_future is not None:
            check_spec_results = checks_future.result()
            record_engine_checks(state, check_spec_results)
            inline_checks = inline_checks + check_spec_results
            delta_check_failures = _failed_checks(check_spec_results)
        if regression_future is not None:
            vr_check_entry, vr_payload = regression_future.result()
            inline_checks.append(
                _record_verify_regression_result(state, vr_check_entry, vr_payload)
            )

    if delta_check_failures and round_kind in FOLLOW_UP_ROUND_KINDS:
        return _stop_for_delta_check_failures(
            run_dir, state, state_path, round_kind, delta_check_failures
        )
    if snapshot_result.returncode != 0:
        raise ValueError(
            f'review-snapshot.py capture failed: '
            f'{snapshot_result.stdout or snapshot_result.stderr}'
        )
    before_path = run_dir / f'round-{next_round}-before.json'
    before_path.write_text(snapshot_result.stdout, encoding='utf-8')

    auto_lens_keywords = (
        'auth',
        'security',
        'crypto',
        'token',
        'session',
        'sql',
        'db',
        'perm',
        'oauth',
        'jwt',
    )
    auto_lens_trigger = getattr(args, 'auto_lenses', False) and (
        total_lines >= 250
        or any(
            kw in path_str.lower()
            for path_str in dispatch_scope
            for kw in auto_lens_keywords
        )
    )
    use_lenses = bool(
        (getattr(args, 'lenses', False) or auto_lens_trigger)
        and round_kind == 'initial-correctness'
        and not documentation_only
    )
    if use_lenses:
        groups, packs_by_group, bound_acceptance = _expand_lens_groups(
            groups, packs_by_group, bound_acceptance
        )

    expected_acceptance_ids = [
        item['id'] for item in bound_acceptance if item.get('group') is not None
    ]

    resume_agent_id = (
        _eligible_post_exit_resume(state, dispositions_path, dispatch_scope, groups)
        if round_kind == 'post-exit-correctness'
        else None
    )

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
        resume_agent_id=resume_agent_id,
        active_repo=repo,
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
        'lenses': use_lenses,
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
        'include_style_section': include_style,
        'coverage_retries': 0,
        'acceptance_retries': 0,
        'invalidated': False,
    }
    if unchanged_skipped:
        round_record['unchanged_skipped'] = unchanged_skipped
    if vr_payload is not None:
        round_record['regression_verification'] = vr_payload
    state['rounds'][str(next_round)] = round_record
    acceptance_by_group = {
        gid: [item for item in bound_acceptance if group_matches_criterion(item, gid)]
        for gid in group_ids
    }
    next_step = _next_result_commands(
        run_dir,
        next_round,
        group_ids,
        round_record,
        criteria_by_group=acceptance_by_group,
    )
    state.pop('verification_skipped', None)
    _record_last_action(state, 'dispatch', next_step)
    _write_json(state_path, state)

    output = {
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
    if unchanged_skipped:
        output['unchanged_skipped'] = unchanged_skipped
    if round_kind == 'initial-correctness':
        output['parallel_checks_hint'] = _next_run_check(
            check_repo, state['run_id'], run_dir=run_dir
        )
    if state.get('review_worktree') is not None:
        output['review_worktree'] = state['review_worktree']
    if vr_payload is not None:
        output['regression_verification'] = vr_payload
    if inline_checks:
        output['check_results'] = inline_checks
    if launched_async:
        output['async_checks'] = launched_async
    if auto_selection is not None:
        output['auto_checks'] = auto_check_signals(auto_selection)
    return output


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
                    if finding_id is None or (
                        isinstance(finding_id, str) and not finding_id.strip()
                    ):
                        item.pop('id', None)
                    else:
                        if isinstance(finding_id, int) and not isinstance(
                            finding_id, bool
                        ):
                            finding_id = str(finding_id)
                            item['id'] = finding_id
                        if not isinstance(finding_id, str):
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
    active_repo=None,
):
    repo = active_repo or state['repo']
    group_ids = _group_ids(round_record)
    packets_by_group = {}
    packet_criterion_by_key = {}
    packet_groups_by_id = {}
    packet_order_by_key = {}
    for gid in group_ids:
        packet_path = Path(round_record['groups'][gid]['packet_path'])
        packet = _read_json(packet_path, 'dispatch packet')
        packets_by_group[gid] = (packet_path, packet)
        for idx, entry in enumerate(packet.get('acceptance') or []):
            cid = entry.get('id')
            if cid:
                packet_criterion_by_key[(gid, cid)] = entry
                packet_groups_by_id.setdefault(cid, []).append(gid)
                packet_order_by_key[(gid, cid)] = idx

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
            result_gid = result_group_by_obj.get(id(gap_item))
            if result_gid:
                target_gids = [result_gid]
            elif cid and cid in packet_groups_by_id:
                target_gids = packet_groups_by_id[cid]
            else:
                target_gids = [group_ids[0]]
            for gid in target_gids:
                packet_entry = (
                    packet_criterion_by_key.get((gid, cid), {}) if cid else {}
                )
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
        supported_efforts=state.get('supported_efforts'),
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
                packet_order_by_key.get((gid, item['id']), len(packet_order_by_key)),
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
            'diff_baseline': extract_diff_baseline(orig_packet),
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'check_results': state.get('check_results') or [],
            'repository': repo,
        }
        _write_json(retry_packet_path, retry_packet)
        retry_packet_sha256 = sha256_file(retry_packet_path)
        retry_prompt_path = (
            run_dir / f'round-{round_num}-{gid}-retry-{retry_num}-prompt.md'
        )
        group_agent_id = _group_agent_id(round_record, gid)
        result_out_path = str(
            _result_path(run_dir, round_num, gid, merge=True, retry_num=retry_num)
        )
        if group_agent_id:
            dispatch_mode = 'resume'
            retry_prompt_text = render_resume_retry_prompt(
                retry_packet, result_out_path, gap_kind='acceptance'
            )
        else:
            dispatch_mode = 'fresh'
            retry_prompt_text = render_dispatch_prompt(
                retry_packet,
                str(retry_packet_path),
                retry_packet_sha256,
                repo,
                retry_resolver_argv,
                result_out_path,
                mode=round_record.get('mode'),
            )
        retry_prompt_path.write_text(retry_prompt_text, encoding='utf-8')
        retry_prompt_sha256 = sha256_file(retry_prompt_path)
        entry = {
            'group': gid,
            'dispatch_mode': dispatch_mode,
            'packet_path': str(retry_packet_path),
            'prompt_path': str(retry_prompt_path),
            'prompt_sha256': retry_prompt_sha256,
            'result_path': result_out_path,
            'criteria_ids': [item['id'] for item in group_criteria],
            'role_profile': {
                'name': retry_role_profile['name'],
                'model': retry_role_profile['model'],
                'effort': retry_role_profile['effort'],
            },
            'round_kind': 'targeted-correctness',
        }
        if dispatch_mode == 'resume':
            entry['resume_agent_id'] = group_agent_id
        retry_dispatches.append(entry)
    return retry_dispatches, retry_group_ids, criteria_by_group


def _group_agent_id(round_record, gid):
    agent_id = (round_record.get('groups') or {}).get(gid, {}).get('agent_id')
    if isinstance(agent_id, str) and agent_id.strip():
        return agent_id.strip()
    return None


def _build_coverage_retry_dispatches(
    run_dir, round_num, round_kind, round_record, gaps
):
    dispatches = []
    for gap in gaps:
        gid = gap['group']
        group_record = (round_record.get('groups') or {}).get(gid, {})
        group_agent_id = _group_agent_id(round_record, gid)
        result_out = str(_result_path(run_dir, round_num, gid))
        if not group_agent_id:
            prompt_path = group_record.get('prompt_path')
            dispatches.append(
                {
                    'group': gid,
                    'dispatch_mode': 'fresh',
                    'packet_path': group_record.get('packet_path'),
                    'prompt_path': prompt_path,
                    'prompt_sha256': sha256_file(prompt_path) if prompt_path else None,
                    'result_path': result_out,
                }
            )
            continue
        prompt_path = run_dir / f'round-{round_num}-{gid}-coverage-retry-prompt.md'
        prompt = render_resume_retry_prompt(
            {
                'round': round_num,
                'group_id': gid,
                'round_kind': round_kind,
                'missing_paths': gap.get('missing') or [],
                'unexpected_paths': gap.get('unexpected') or [],
            },
            result_out,
            gap_kind='coverage',
        )
        prompt_path.write_text(prompt, encoding='utf-8')
        dispatches.append(
            {
                'group': gid,
                'dispatch_mode': 'resume',
                'resume_agent_id': group_agent_id,
                'prompt_path': str(prompt_path),
                'prompt_sha256': sha256_file(prompt_path),
                'result_path': result_out,
            }
        )
    return dispatches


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

    raw_single = getattr(args, 'result', None)
    raw_batch = getattr(args, 'results', None)
    if raw_single is not None and raw_batch is not None:
        raise ValueError('--result and --results are mutually exclusive')
    if raw_batch is not None:
        batch_loaded = load_json_arg(raw_batch, '--results')
        if not isinstance(batch_loaded, list) or not batch_loaded:
            raise ValueError('--results must be a non-empty JSON list of group results')
        incoming_items = batch_loaded
    elif raw_single is not None:
        loaded = load_json_arg(raw_single, '--result')
        if not isinstance(loaded, dict):
            raise ValueError('--result must be a JSON object')
        incoming_items = [loaded]
    else:
        raise ValueError('expected --result or --results')

    dispositions = _load_dispositions(dispositions_path)
    existing_finding_ids = {
        finding['id'] for finding in dispositions['findings'] if 'id' in finding
    }
    stored_results = round_record.setdefault('results', {})
    incoming_groups = {
        item.get('group') for item in incoming_items if isinstance(item, dict)
    }
    for other_group, other_result in stored_results.items():
        if other_group in incoming_groups:
            continue
        for finding in other_result.get('findings') or []:
            if isinstance(finding, dict) and finding.get('id'):
                existing_finding_ids.add(finding['id'])

    _validate_round_results(
        incoming_items, set(round_record['groups']), existing_finding_ids
    )
    _iter_acceptance_items(incoming_items)

    received_dt = _utc_now()
    received_at = _format_utc(received_dt)
    dispatched_at = (
        round_record.get('retry_dispatched_at') or round_record.get('dispatched_at')
        if args.merge
        else round_record.get('dispatched_at')
    )
    last_group_id = None
    last_raw = None
    last_duration = None
    received_ids = []
    for raw_result in incoming_items:
        group_id = raw_result['group']
        last_group_id = group_id
        last_raw = raw_result
        received_ids.append(group_id)
        duration = _resolve_dispatch_seconds(
            raw_result, round_record, received_dt, dispatched_at=dispatched_at
        )
        last_duration = duration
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
        agent_id = raw_result.get('agent_id') or raw_result.get('session_id')
        if isinstance(agent_id, str) and agent_id.strip():
            round_record['groups'][group_id]['agent_id'] = agent_id.strip()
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
    if getattr(args, 'auto_ingest', False) and not pending:
        _write_json(state_path, state)
        return cmd_ingest_round(argparse.Namespace(run_dir=args.run_dir, results=None))

    next_step = _next_for_open_round(run_dir, round_num, round_record, pending)
    _record_last_action(state, 'result', next_step)
    _write_json(state_path, state)

    profile = _round_profile(round_record, last_group_id)
    model = last_raw.get('model') or profile.get('model')
    effort = last_raw.get('effort') or profile.get('effort')
    payload = {
        'action': 'result',
        'round': round_num,
        'round_kind': round_record.get('round_kind'),
        'received': received_ids if raw_batch is not None else last_group_id,
        'pending': pending,
        'next': next_step,
    }
    if isinstance(profile.get('name'), str) and profile['name'].strip():
        payload['role'] = profile['name'].strip()
    if isinstance(model, str) and model.strip():
        payload['model'] = model.strip()
    if isinstance(effort, str) and effort.strip():
        payload['effort'] = effort.strip()
    if last_duration is not None and raw_batch is None:
        payload['dispatch_seconds'] = last_duration
    if raw_batch is None and last_raw.get('tool_calls') is not None:
        payload['tool_calls'] = last_raw['tool_calls']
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


def _save_verified_verdicts(run_dir, state, source_repo=None):
    repo_root = Path(state['repo'])
    hash_root = Path(source_repo or state['repo'])
    verdicts = {}
    for rel_path in state.get('round_scope') or []:
        canonical = _normalize_repo_path(rel_path)
        candidate = hash_root / canonical
        if os.path.lexists(candidate):
            try:
                verdicts[canonical] = sha256_file(candidate)
            except OSError:
                continue
    payload = {'baseline_commit': state.get('baseline_commit'), 'verdicts': verdicts}
    local_path = Path(run_dir) / 'verified-verdicts.json'
    _write_json(local_path, payload)
    repo_cache = _repo_verdicts_cache_path(repo_root, fallback_dir=run_dir)
    try:
        with _exclusive_lock(repo_cache):
            merged_verdicts = dict(verdicts)
            for key, digest in _cached_verdicts(
                repo_cache, state.get('baseline_commit')
            ).items():
                if isinstance(key, str) and isinstance(digest, str):
                    try:
                        norm_key = _normalize_repo_path(key)
                    except ValueError:
                        continue
                    merged_verdicts.setdefault(norm_key, digest)
            _write_json(
                repo_cache,
                {
                    'baseline_commit': state.get('baseline_commit'),
                    'verdicts': merged_verdicts,
                },
            )
    except OSError:
        pass
    return str(local_path)


def _cached_verdicts(repo_cache, baseline_commit):
    """Return the cached verdict map, or an empty map for a missing or corrupt cache."""
    try:
        existing = _read_json(repo_cache, 'verified-verdicts.json')
    except (OSError, ValueError):
        return {}
    return verdicts_for_baseline(existing, baseline_commit)


VERDICT_CACHE_LOCK_WAIT_SECONDS = 5.0
VERDICT_CACHE_LOCK_POLL_SECONDS = 0.05


@contextlib.contextmanager
def _exclusive_lock(target):
    """Serialize read-merge-write cycles on `target` across processes."""
    lock_path = Path(target).with_name(Path(target).name + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, 'a', encoding='utf-8') as handle:
        if fcntl is not None:
            deadline = time.monotonic() + VERDICT_CACHE_LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(VERDICT_CACHE_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _build_verification_retry_dispatches(
    run_dir, round_num, round_kind, round_record, unverified
):
    by_group = {}
    for item in unverified:
        gid = item.get('group')
        if gid:
            by_group.setdefault(gid, []).append(item)
    dispatches = []
    for gid in _group_ids(round_record):
        if gid not in by_group:
            continue
        group_agent_id = _group_agent_id(round_record, gid)
        if not group_agent_id:
            continue
        prompt_path = run_dir / f'round-{round_num}-{gid}-verify-retry-prompt.md'
        result_out = str(_result_path(run_dir, round_num, gid))
        prompt = render_resume_retry_prompt(
            {
                'round': round_num,
                'group_id': gid,
                'round_kind': round_kind,
                'unverified_findings': by_group[gid],
            },
            result_out,
            gap_kind='verification',
        )
        prompt_path.write_text(prompt, encoding='utf-8')
        dispatches.append(
            {
                'group': gid,
                'dispatch_mode': 'resume',
                'resume_agent_id': group_agent_id,
                'prompt_path': str(prompt_path),
                'prompt_sha256': sha256_file(prompt_path),
                'result_path': result_out,
                'finding_ids': [f.get('id') for f in by_group[gid] if f.get('id')],
            }
        )
    return dispatches


def cmd_ingest_round(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    run_env = {'AGENTS_RUN_ID': state['run_id']}
    round_num = state['round']
    if round_num <= 0:
        raise ValueError('no active round to ingest')
    round_record = state['rounds'][str(round_num)]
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
    # A follow-up round waits for every delta check: a later failure would leave its findings recorded.
    collected_async, pending_async = collect_async_checks(
        run_dir,
        state,
        timeout=None
        if round_record['round_kind'] in FOLLOW_UP_ROUND_KINDS
        else getattr(args, 'check_wait', INGEST_CHECK_WAIT_SECONDS),
    )
    repo = _active_review_repo(state)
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
        agent_id = result.get('agent_id') or result.get('session_id')
        if isinstance(agent_id, str) and agent_id.strip():
            round_record['groups'][group_id]['agent_id'] = agent_id.strip()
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
        _cleanup_worktree_if_active(state)
        _record_last_action(state, 'mutation_detected')
        _write_json(state_path, state)
        return {
            'action': 'mutation_detected',
            'round': round_num,
            'round_kind': round_kind,
            'comparison': json.loads(compare_result.stdout),
            **dispatch_metrics,
        }

    check_failures = round_check_failures(state, round_num)
    if check_failures and round_kind in FOLLOW_UP_ROUND_KINDS:
        return _supersede_round_for_checks(
            run_dir,
            state,
            state_path,
            round_record,
            check_failures,
            collected_async,
            pending_async,
            dispatch_metrics,
        )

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
            coverage_dispatches = _build_coverage_retry_dispatches(
                run_dir, round_num, round_kind, round_record, gaps
            )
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
                'retry_dispatches': coverage_dispatches,
                'next': next_step,
                **dispatch_metrics,
            }
        _close_round(round_record, action)
        _cleanup_worktree_if_active(state)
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
        _cleanup_worktree_if_active(state)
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
                    active_repo=repo,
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
        _cleanup_worktree_if_active(state)
        _record_last_action(state, action)
        _write_json(state_path, state)
        return {
            'action': action,
            'round': round_num,
            'round_kind': round_kind,
            'items': blocked_evidence + not_reached + missing_acceptance,
            **dispatch_metrics,
        }

    effective_results = (
        _consolidate_lens_results(results) if round_record.get('lenses') else results
    )
    round_findings = _record_round_findings(effective_results, dispositions, round_num)
    verified_findings = verify_findings(round_findings, repo)
    for finding, checked in zip(round_findings, verified_findings):
        finding['verified'] = checked['verified']
        finding['verification_note'] = checked['verification_note']
    unverified_findings = [
        finding for finding in round_findings if not finding.get('verified')
    ]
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
        round_record['gate_unmet'] = unmet_items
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
            'unverified_findings': unverified_findings,
            'unmet': unmet_items,
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'next': next_step,
            **dispatch_metrics,
        }

    if not round_findings and not unmet_items:
        reg_verdict = round_record.get('regression_verification') or state.get(
            'regression_verification'
        )
        if is_decorative(reg_verdict):
            _close_round(
                round_record,
                'stop_decorative_tests',
                critical_count=critical_count,
                major_count=major_count,
                unmet_count=unmet_count,
            )
            _cleanup_worktree_if_active(state)
            _record_last_action(state, 'stop_decorative_tests')
            _write_json(state_path, state)
            blocked_out = decorative_stop_output(
                reg_verdict,
                round=round_num,
                round_kind=round_kind,
                dispositions_path=str(dispositions_path),
                dispositions_sha256=dispositions_sha,
                **dispatch_metrics,
            )
            _attach_async_checks(blocked_out, collected_async, pending_async)
            return blocked_out
        next_step = (
            _next_flow('collect-checks', run_dir)
            if pending_async
            else _next_run_check(state['repo'], state['run_id'], run_dir=run_dir)
        )
        verdicts_path = _save_verified_verdicts(run_dir, state, source_repo=repo)
        _close_round(
            round_record,
            'checks_and_ready',
            critical_count=critical_count,
            major_count=major_count,
            unmet_count=unmet_count,
        )
        _cleanup_worktree_if_active(state)
        _record_last_action(state, 'checks_and_ready', next_step)
        _write_json(state_path, state)
        ready_out = {
            'action': 'checks_and_ready',
            'round': round_num,
            'round_kind': round_kind,
            'no_commit': state['no_commit'],
            'lockfile_checks': state['lockfile_checks'],
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            'verified_verdicts_path': verdicts_path,
            'next': next_step,
            **dispatch_metrics,
        }
        if state.get('review_worktree') is not None:
            ready_out['review_worktree'] = state['review_worktree']
        _attach_async_checks(ready_out, collected_async, pending_async)
        return ready_out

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
        _cleanup_worktree_if_active(state)
        _record_last_action(state, 'stop_budget_exhausted')
        _write_json(state_path, state)
        return {
            'action': 'stop_budget_exhausted',
            'round': round_num,
            'round_kind': round_kind,
            'unresolved_findings': round_findings,
            'unverified_findings': unverified_findings,
            'unmet': unmet_items,
            'dispositions_path': str(dispositions_path),
            'dispositions_sha256': dispositions_sha,
            **dispatch_metrics,
        }

    action = _fix_action(
        state, round_kind, round_findings, unmet_count, has_blocking_finding
    )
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
    fix_out = _fix_output(
        run_dir,
        state,
        round_num,
        action,
        round_findings,
        unmet_items,
        dispositions_path,
    )
    _write_json(state_path, state)
    fix_out.update(dispatch_metrics)
    _attach_async_checks(fix_out, collected_async, pending_async)
    return fix_out


def _fix_action(state, round_kind, round_findings, unmet_count, has_blocking_finding):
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
    return 'fix_terminal' if is_terminal_fix else 'fix'


def _fix_output(
    run_dir, state, round_num, action, round_findings, unmet_items, dispositions_path
):
    """Render the fix dispatch for a closed round and record it as the last action."""
    round_record = state['rounds'][str(round_num)]
    round_kind = round_record['round_kind']
    repo = _active_review_repo(state)
    unverified_findings = [f for f in round_findings if not f.get('verified', True)]
    verified_findings_only = [f for f in round_findings if f.get('verified', True)]
    verified_worker_batches = _partition_worker_batches(
        verified_findings_only, repo_root=repo
    )
    worker_batches = _partition_worker_batches(round_findings, repo_root=repo)
    worker_prompts = _render_worker_fix_prompts(
        run_dir,
        round_num,
        round_record,
        state,
        verified_worker_batches,
        state['repo'],
    )
    verification_retry_dispatches = (
        _build_verification_retry_dispatches(
            run_dir, round_num, round_kind, round_record, unverified_findings
        )
        if unverified_findings
        else []
    )
    next_step = _next_record_fixes(run_dir, round_num, round_findings)
    if action == 'fix_terminal' and not unverified_findings:
        _cleanup_worktree_if_active(state)
    _record_last_action(state, action, next_step)
    return {
        'action': action,
        'round': round_num,
        'round_kind': round_kind,
        'worker_batches': worker_batches,
        'verified_worker_batches': verified_worker_batches,
        'worker_prompts': worker_prompts,
        'unverified_findings': unverified_findings,
        'verification_retry_dispatches': verification_retry_dispatches,
        'unmet': unmet_items,
        'dispositions_path': str(dispositions_path),
        'dispositions_sha256': sha256_file(dispositions_path),
        'next': next_step,
    }


def approve_gate(run_dir_arg):
    """Approve the gate; for a round held at the gate, return its fix dispatch."""
    run_dir, state_path, dispositions_path = _state_paths(run_dir_arg)
    state = _read_json(state_path, 'flow-state.json')
    state['gate_approved'] = True
    round_num = state['round']
    round_record = state['rounds'].get(str(round_num)) if round_num > 0 else None
    held_findings = []
    unmet_items = []
    if round_record and round_record.get('action') == 'ask_gate_approval':
        held_findings = [
            finding
            for finding in _load_dispositions(dispositions_path)['findings']
            if finding.get('round') == round_num
        ]
        unmet_items = round_record.pop('gate_unmet', None) or []
    if not held_findings and not unmet_items:
        _write_json(state_path, state)
        return {'status': 'ok', 'gate_approved': True, 'next_action': 'prepare_round'}
    has_blocking_finding = (
        round_record.get('critical_count', 0) > 0
        or round_record.get('major_count', 0) > 0
    )
    action = _fix_action(
        state,
        round_record['round_kind'],
        held_findings,
        len(unmet_items),
        has_blocking_finding,
    )
    round_record['action'] = action
    fix_out = _fix_output(
        run_dir,
        state,
        round_num,
        action,
        held_findings,
        unmet_items,
        dispositions_path,
    )
    _write_json(state_path, state)
    return {'status': 'ok', 'gate_approved': True, **fix_out}


def cmd_approve_gate(args):
    return approve_gate(args.run_dir)


def _failed_checks(check_results):
    return [item for item in check_results if is_failed_check(item)]


def _assess_verification_skip(
    run_dir,
    state,
    state_path,
    dispositions_path,
    round_kind,
    *,
    eligible,
    check_repo,
    check_specs,
    incoming_checks,
    run_env,
):
    """Return the verification skip record or None, the checks run to assess it, and a stop output when one of them failed."""
    if not (
        eligible
        and round_kind == 'post-exit-correctness'
        and (state.get('mode') or DEFAULT_CLOSEOUT_MODE) == 'standard'
        and not (state['gate'] and not state['gate_approved'])
        and not _unevaluated_acceptance(state.get('acceptance'))
    ):
        return None, [], None
    assessment = assess_mechanical_delta(
        state, _load_dispositions(dispositions_path)['findings']
    )
    if assessment.blocker is not None:
        return None, [], None
    skip_checks, _ = execute_check_specs(
        check_repo,
        state['run_id'],
        run_dir,
        state,
        check_specs,
        False,
        run_env=run_env,
    )
    failures = _failed_checks(skip_checks)
    if failures:
        stop_action = _stop_for_delta_check_failures(
            run_dir, state, state_path, round_kind, failures
        )
        return None, skip_checks, stop_action
    supplied_checks = state['last_fix']['check_results'] + incoming_checks
    if post_fix_checks_blocker(state, supplied_checks, skip_checks) is not None:
        return None, skip_checks, None
    verification_skipped = {
        'reason': SKIP_REASON,
        'round': assessment.round,
        'files': assessment.files,
        'changed_lines': assessment.changed_lines,
    }
    return verification_skipped, skip_checks, None


def _rerun_check_args(failures):
    commands = {
        json.dumps(item['command']): None for item in failures if item.get('command')
    }
    return [arg for command in commands for arg in ('--check', command)]


def _stop_for_delta_check_failures(run_dir, state, state_path, round_kind, failures):
    """Stop before dispatch when a synchronous check of the fix delta fails; the next round reviews the check fix too."""
    state['rounds'][str(state['round'])]['delta_check_failures'] = failures
    _cleanup_worktree_if_active(state)
    next_step = _next_flow(
        'prepare-round',
        run_dir,
        '--round-kind',
        round_kind,
        *_rerun_check_args(failures),
    )
    _record_last_action(state, 'fix_failed_checks', next_step)
    _write_json(state_path, state)
    return {
        'action': 'fix_failed_checks',
        'round': state['round'],
        'round_kind': round_kind,
        'failed_checks': failures,
        'next': next_step,
    }


def _supersede_round_for_checks(
    run_dir,
    state,
    state_path,
    round_record,
    check_failures,
    collected_async,
    pending_async,
    dispatch_metrics,
):
    """Discard the review result of a fix delta whose checks failed; the next round reviews the check fix too."""
    round_record['invalidated'] = True
    round_record['superseded_by_checks'] = check_failures
    _close_round(round_record, 'fix_failed_checks')
    _cleanup_worktree_if_active(state)
    next_step = _next_flow(
        'prepare-round',
        run_dir,
        '--round-kind',
        round_record['round_kind'],
        *_rerun_check_args(check_failures),
    )
    _record_last_action(state, 'fix_failed_checks', next_step)
    _write_json(state_path, state)
    out = {
        'action': 'fix_failed_checks',
        'round': round_record['round'],
        'round_kind': round_record['round_kind'],
        'next': next_step,
        **dispatch_metrics,
    }
    _attach_async_checks(out, collected_async, pending_async)
    out['failed_checks'] = check_failures
    return out


def _attach_async_checks(output, collected, pending):
    if collected:
        output['collected_checks'] = collected
    failed = [item for item in collected if item.get('exit_status', 0) != 0]
    if failed:
        output['failed_checks'] = failed
    if pending:
        output['pending_checks'] = pending


def _collect_batch_pack(round_record, batch):
    groups = round_record.get('groups') or {}
    batch_files = set(batch.get('files') or [])
    candidate_packs = []
    seen = set()
    for finding in batch.get('findings') or []:
        gid = finding.get('group')
        pack_path = (groups.get(gid) or {}).get('context_pack')
        if pack_path and pack_path not in seen:
            seen.add(pack_path)
            candidate_packs.append(pack_path)
    if batch_files and not candidate_packs:
        for group_rec in groups.values():
            if batch_files & set(group_rec.get('paths') or []):
                pack_path = group_rec.get('context_pack')
                if pack_path and pack_path not in seen:
                    seen.add(pack_path)
                    candidate_packs.append(pack_path)
    pack_paths = [path for path in candidate_packs if Path(path).is_file()]
    if not pack_paths:
        return [], None
    joined = '\n\n'.join(
        Path(path).read_text(encoding='utf-8', errors='replace') for path in pack_paths
    )
    if len(joined.encode('utf-8')) > INLINE_PACK_MAX_BYTES:
        return pack_paths, None
    return pack_paths, joined


def _batch_relevant_checks(repo, files, recorded_checks, run_env):
    try:
        relevant = [
            list(argv)
            for argv in select_auto_checks(repo, files, run_env=run_env)['checks']
        ]
        selector_error = None
    except ValueError as error:
        relevant = []
        selector_error = str(error)
    batch_files = set(files)
    for cmd in recorded_checks:
        if batch_files & set(cmd) and cmd not in relevant:
            relevant.append(cmd)
    return relevant, selector_error


def _render_worker_fix_prompts(run_dir, round_num, round_record, state, batches, repo):
    if not batches:
        return []
    run_env = {'AGENTS_RUN_ID': state['run_id']}
    worker_profile, _, resolver_argv = _resolve_profiles(
        state['harness'],
        'worker',
        False,
        round_record['round_kind'],
        state['provider'],
        None,
        repo,
        run_env,
        supported_efforts=state.get('supported_efforts'),
    )
    recorded_checks = [
        item['command']
        for item in state.get('check_results') or []
        if isinstance(item.get('command'), list) and item['command']
    ]
    run_check_prefix = _next_run_check(state['repo'], state['run_id'], run_dir=run_dir)[
        'argv'
    ][:-1]
    style_gate_script = str(SCRIPTS_DIR / 'style-gate.py')
    prompts = []
    for batch in batches:
        batch_id = batch.get('batch_id') or 'b1'
        files = batch.get('files') or []
        check_argvs = []
        existing_files = [p for p in files if os.path.lexists(Path(repo) / p)]
        if existing_files:
            check_argvs.append(
                [
                    sys.executable,
                    style_gate_script,
                    '--repo',
                    repo,
                    '--check-only',
                    *existing_files,
                ]
            )
        relevant_checks, selector_error = _batch_relevant_checks(
            repo, files, recorded_checks, run_env
        )
        check_argvs.extend([*run_check_prefix, *cmd] for cmd in relevant_checks)
        pack_paths, pack_text = _collect_batch_pack(round_record, batch)
        prompt_text = render_worker_fix_prompt(
            batch,
            state,
            repo,
            check_argvs,
            worker_profile,
            resolver_argv,
            pack_paths=pack_paths,
            pack_text=pack_text,
            selector_error=selector_error,
        )
        prompt_path = run_dir / f'round-{round_num}-fix-{batch_id}-prompt.md'
        prompt_path.write_text(prompt_text, encoding='utf-8')
        prompts.append(
            {
                'batch_id': batch_id,
                'files': files,
                'prompt_path': str(prompt_path),
                'prompt_sha256': sha256_file(prompt_path),
            }
        )
    return prompts
