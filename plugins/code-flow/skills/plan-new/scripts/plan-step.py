#!/usr/bin/env python3
"""Composite step execution engine for plan-do."""

import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parents[2]
SCRIPTS_DIR = PACKAGE_ROOT / 'scripts'

for path_entry in (str(HERE), str(SCRIPTS_DIR)):
    if path_entry not in sys.path:
        sys.path.insert(0, path_entry)

import _metrics  # noqa: E402
import _step_common as common  # noqa: E402
import repository  # noqa: E402
from _flow.prompts import INLINE_PACK_MAX_BYTES, _fenced  # noqa: E402


def _load_local_module(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


plan_module = _load_local_module('plan.py', 'plan_step_plan_module')
run_state_module = _load_local_module('run_state.py', 'plan_step_run_state_module')

ACCEPTANCE_TEXT_RE = re.compile(r'^\s*[-*]\s+(A\d+)\.\s*(.+?)\s*$')


Parser = common.Parser
_sha256_path = common.sha256_path
_write_json = common.write_json
_load_json_arg = common.load_json_arg
_run_package_script = common.run_package_script


def _resolve_identity(plan_path, repo_arg=None):
    plan_real = str(Path(plan_path).resolve(strict=True))
    probe_dir = repo_arg if repo_arg else str(Path(plan_real).parent)
    repo_info = repository.repository_identity(probe_dir)
    root = repo_info['root']
    head = repository.run_git(root, 'rev-parse', 'HEAD').strip()
    branch_proc = subprocess.run(
        ['git', '-C', root, 'symbolic-ref', '--short', '-q', 'HEAD'],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=repository.clean_git_env(),
    )
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else 'DETACHED'
    return {
        'worktree_root': root,
        'git_dir': repo_info['git_dir'],
        'branch': branch,
        'head': head,
        'plan_realpath': plan_real,
    }


def _parse_acceptance_map(parsed, state=None):
    mapping = {}
    for _line_num, line in parsed.get('sections', {}).get('Acceptance', []):
        match = ACCEPTANCE_TEXT_RE.match(line)
        if match:
            mapping[match.group(1)] = match.group(2).strip()
    if state and isinstance(state.get('accepted_criterion_text'), dict):
        for cid, text in state['accepted_criterion_text'].items():
            mapping.setdefault(cid, text)
    return mapping


def _compute_watched_files(state, excluded_paths):
    watched = {}
    for checkpoint in state.get('checkpoints') or []:
        for rel_path, digest in (checkpoint.get('hashes') or {}).items():
            if rel_path not in excluded_paths:
                watched[rel_path] = digest
    return watched


def _resolve_worker_profile(harness, provider, run_env):
    cli_args = ['--harness', harness, '--role', 'worker']
    if provider:
        cli_args.extend(['--provider', provider])
    proc = _run_package_script('role-profile.py', cli_args, run_env=run_env)
    if proc.returncode != 0:
        raise ValueError(f'role-profile.py failed: {proc.stdout or proc.stderr}')
    return json.loads(proc.stdout)


def _build_step_context_pack(
    run_dir, step_id, repo, owned_paths, role_profile, run_env
):
    regular = sorted(
        p
        for p in owned_paths
        if (Path(repo) / p).is_file() and not (Path(repo) / p).is_symlink()
    )
    if not regular:
        return None
    files_json = run_dir / f'step-{step_id}-pack-files.json'
    _write_json(files_json, regular)
    cache_dir = os.environ.get('AGENTS_CONTEXT_PACK_CACHE_DIR') or str(
        run_dir / 'context-pack-cache'
    )
    proc = _run_package_script(
        'context-pack.py',
        [
            '--repo',
            repo,
            '--files-from',
            str(files_json),
            '--cache-dir',
            cache_dir,
            '--role',
            role_profile.get('name', 'worker'),
            '--model',
            role_profile.get('model', 'runtime-default'),
            '--include-standards',
            '--slice-standards',
        ],
        run_env=run_env,
    )
    if proc.returncode != 0:
        raise ValueError(f'context-pack.py failed: {proc.stdout or proc.stderr}')
    pack_path = run_dir / f'step-{step_id}-pack.txt'
    pack_path.write_text(proc.stdout, encoding='utf-8')
    return str(pack_path)


def _format_plan_context(parsed):
    chunks = []
    for section_name in ('Context', 'Decisions', 'Out of scope'):
        rows = parsed.get('sections', {}).get(section_name)
        if not rows:
            continue
        body = '\n'.join(line for _num, line in rows).strip()
        if body:
            chunks.append(f'### {section_name}\n\n{body}')
    return '\n\n'.join(chunks)


def _sessions_path(run_dir):
    return Path(run_dir) / 'step-sessions.json'


def _load_sessions(run_dir):
    path = _sessions_path(run_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_sessions(run_dir, sessions):
    _write_json(_sessions_path(run_dir), sessions)


def _run_meta_path(run_dir):
    return Path(run_dir) / 'run-meta.json'


def _shares_area(paths_a, paths_b):
    set_a = set(paths_a or ())
    set_b = set(paths_b or ())
    if not set_a and not set_b:
        return True
    if set_a & set_b:
        return True
    dirs_a = {Path(p).parent.as_posix() for p in set_a}
    dirs_b = {Path(p).parent.as_posix() for p in set_b}
    return bool(dirs_a & dirs_b)


def _find_resume_session(step, owned, sessions, busy_agents):
    for dep_id in step.get('depends_on') or []:
        rec = sessions.get(str(dep_id))
        if not isinstance(rec, dict):
            continue
        agent_id = rec.get('agent_id')
        if not isinstance(agent_id, str) or not agent_id.strip():
            continue
        if agent_id in busy_agents:
            continue
        if _shares_area(owned, rec.get('owned_paths') or []):
            return agent_id.strip()
    return None


def _render_step_resume_prompt(
    step,
    owned_paths,
    repo,
    run_dir,
    acceptance_map,
):
    step_id = step['id']
    existing_paths = sorted(p for p in owned_paths if os.path.lexists(Path(repo) / p))
    style_gate_path = run_dir / f'step-{step_id}-style-gate.json'
    handback_path = run_dir / f'step-{step_id}-handback.json'
    lines = [
        f'# Warm step delta: step {step_id} — {step["title"]}',
        '',
        'Continue in this active session without re-reading plan context or full standards.',
        '',
        f'- Repository of record: `{repo}`',
        f'- Owned paths ({len(owned_paths)}): '
        + (', '.join(f'`{p}`' for p in owned_paths) if owned_paths else 'none'),
        '',
        '## Step contract',
        '',
        f'- Step ID: `{step_id}`',
        f'- Title: {step["title"]}',
        f'- Done when: {step.get("done_when") or "n/a"}',
        f'- Declared test: `{step.get("test") or "none"}`',
        '',
        *step.get('body', []),
        '',
        '## Acceptance criteria',
        '',
    ]
    step_acceptance = step.get('acceptance') or []
    if step_acceptance:
        for cid in step_acceptance:
            lines.append(f'- `{cid}`: {acceptance_map.get(cid, "")}')
    else:
        lines.append('- None pinned to this step.')

    lines.extend(['', '## Validation commands', ''])
    if step.get('test'):
        lines.append(
            f'- Step test (via run-check): `{shlex.join([sys.executable, str(SCRIPTS_DIR / "run-check.py"), "--cwd", repo, "--", *shlex.split(step["test"])])}`'
        )
    if existing_paths:
        gate_argv = [
            sys.executable,
            str(SCRIPTS_DIR / 'style-gate.py'),
            '--repo',
            repo,
            '--check-only',
            *existing_paths,
        ]
        lines.append(
            f'- Style gate check: `{shlex.join(gate_argv)} > {shlex.quote(str(style_gate_path))}`'
        )

    lines.extend(
        [
            '',
            '## Return',
            '',
            f'Write a bounded handback JSON to `{handback_path}` (`status` set to `done` or `blocked`, `handback`, `changed_files`, `checks`, optional `agent_id`) and summarize changed files, SHA-256 hashes, check logs, and that verdict.',
        ]
    )
    return '\n'.join(lines) + '\n'


def _render_step_prompt(
    step,
    owned_paths,
    parsed,
    digest,
    owner,
    repo,
    plan_path,
    run_dir,
    role_profile,
    acceptance_map,
    pack_path,
):
    step_id = step['id']
    existing_paths = sorted(p for p in owned_paths if os.path.lexists(Path(repo) / p))
    style_gate_path = run_dir / f'step-{step_id}-style-gate.json'
    handback_path = run_dir / f'step-{step_id}-handback.json'
    role_source = role_profile.get('role_source') or {}

    pack_text = None
    if pack_path and Path(pack_path).is_file():
        raw_bytes = Path(pack_path).read_bytes()
        if len(raw_bytes) <= INLINE_PACK_MAX_BYTES:
            pack_text = raw_bytes.decode('utf-8', errors='replace')

    lines = [
        f'# Plan step dispatch: step {step_id} — {step["title"]}',
        '',
        '## Role and inputs',
        '',
        f'- Profile: {role_profile.get("name", "worker")} (model `{role_profile.get("model", "runtime-default")}`, effort `{role_profile.get("effort") or "runtime default"}`)',
    ]
    if role_source.get('path'):
        lines.append(
            f'- Role source: `{role_source["path"]}` (sha256 `{role_source.get("sha256", "")}`)'
        )
    lines.extend(
        [
            '- Integrity: `pre_verified_by_engine: true` (consume inline context and sliced standards directly; skip reading full standards on disk unless the inline pack reports truncation or omits a needed section).',
            f'- Package root: `{PACKAGE_ROOT}` - resolve `<package>/` paths against this root.',
            f'- Repository of record: `{repo}` - confirm visibility of tracked and untracked edits before reporting.',
            f'- Plan: `{plan_path}` (normalized digest `{digest}`, ownership token `{owner}`).',
            f'- Owned paths ({len(owned_paths)}): '
            + (', '.join(f'`{p}`' for p in owned_paths) if owned_paths else 'none'),
            '- Preserve unrelated edits; work only within owned paths (report any needed extra path instead of widening scope).',
            '',
            '## Step contract',
            '',
            f'- Step ID: `{step_id}`',
            f'- Title: {step["title"]}',
            f'- Depends on: {", ".join(str(d) for d in step.get("depends_on") or []) or "none"}',
            f'- Done when: {step.get("done_when") or "n/a"}',
            f'- Declared test: `{step.get("test") or "none"}`',
            '',
            *step.get('body', []),
            '',
        ]
    )

    step_acceptance = step.get('acceptance') or []
    lines.append('## Acceptance criteria')
    lines.append('')
    if step_acceptance:
        for cid in step_acceptance:
            lines.append(f'- `{cid}`: {acceptance_map.get(cid, "")}')
    else:
        lines.append('- None pinned to this step.')

    plan_context = _format_plan_context(parsed)
    if plan_context:
        lines.extend(['', '## Plan context', '', plan_context])

    lines.extend(['', '## Validation commands', ''])
    if step.get('test'):
        lines.append(
            f'- Step test (via run-check): `{shlex.join([sys.executable, str(SCRIPTS_DIR / "run-check.py"), "--cwd", repo, "--", *shlex.split(step["test"])])}`'
        )
    if existing_paths:
        gate_argv = [
            sys.executable,
            str(SCRIPTS_DIR / 'style-gate.py'),
            '--repo',
            repo,
            '--check-only',
            *existing_paths,
        ]
        lines.append(
            f'- Style gate check: `{shlex.join(gate_argv)} > {shlex.quote(str(style_gate_path))}`'
        )
    else:
        lines.append('- Style gate: skip if zero assigned paths exist on disk.')

    if pack_path:
        if pack_text is not None:
            lines.extend(
                ['', '## Inline context pack', '', _fenced(pack_text.rstrip(), 'text')]
            )
        else:
            lines.append(f'\n- Context pack (not inline, read file): `{pack_path}`')

    lines.extend(
        [
            '',
            '## Return',
            '',
            f'Write a bounded handback JSON to `{handback_path}` (`status` set to `done` or `blocked`, `handback`, `changed_files`, `checks` with `argv`, `cwd`, `exit_status`, `log_path`, `input_hashes`) and summarize changed files, SHA-256 hashes, check logs, and that verdict.',
        ]
    )
    return '\n'.join(lines) + '\n'


def _step_id_key(value):
    text = str(value)
    return (0, int(text)) if text.isdigit() else (1, text)


def cmd_next(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    common.save_run_harness(_run_meta_path(run_dir), args.harness)
    run_env = common.run_env_for(run_dir)
    identity = _resolve_identity(args.plan, repo_arg=args.repo)
    repo = identity['worktree_root']

    code, state = run_state_module.run('show', {'identity': identity}, args.state_root)
    if code != 0:
        return code, state

    parsed = plan_module.parse_plan(args.plan)
    digest = plan_module.plan_digest(parsed)
    steps_by_id = {str(s['id']): s for s in parsed['steps']}

    done_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in state['steps'].items()
        if info['status'] == 'done'
    }
    running_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in state['steps'].items()
        if info['status'] == 'running'
    }
    blocked_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in state['steps'].items()
        if info['status'] in ('blocked', 'needs-manual-check')
    }

    ready_ids, _ = plan_module.compute_ready_steps(
        parsed,
        done_ids=done_ids,
        running_ids=running_ids,
        excluded_ids=blocked_ids,
    )
    slots = max(0, args.max_parallel - len(running_ids))
    to_start = ready_ids[:slots]

    ownership = state.get('ownership') or {}
    owner = ownership.get('owner')
    revision = state['revision']

    if to_start and (ownership.get('state') != 'active' or not owner):
        return 1, {
            'error': {
                'code': 'owner_required',
                'message': 'active ownership is required before starting steps',
            }
        }

    running_owned = set()
    for sid in running_ids:
        step = steps_by_id.get(str(sid))
        if step is not None:
            running_owned |= plan_module.step_owned_paths(step)

    started_entries = []
    if to_start:
        parallel = (len(running_ids) + len(to_start)) > 1
        for sid in to_start:
            step = steps_by_id[str(sid)]
            owned = sorted(plan_module.step_owned_paths(step))
            watched = _compute_watched_files(state, running_owned)
            req = {
                'identity': identity,
                'owner': owner,
                'expected_revision': revision,
                'step': str(sid),
                'parallel': parallel,
            }
            if watched:
                req['watched_files'] = watched
            start_code, start_payload = run_state_module.run(
                'start', req, args.state_root
            )
            if start_code != 0:
                return start_code, start_payload
            revision = start_payload['revision']
            running_owned |= set(owned)
            started_entries.append((step, owned))

        role_profile = _resolve_worker_profile(args.harness, args.provider, run_env)
        packs = {}
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(4, len(started_entries))
        ) as pool:
            futures = {
                pool.submit(
                    _build_step_context_pack,
                    run_dir,
                    step['id'],
                    repo,
                    owned,
                    role_profile,
                    run_env,
                ): step['id']
                for step, owned in started_entries
            }
            for future in concurrent.futures.as_completed(futures):
                packs[futures[future]] = future.result()

        acceptance_map = _parse_acceptance_map(parsed, state=state)
        sessions = _load_sessions(run_dir)
        busy_agents = set()
        for rsid in running_ids:
            rec = sessions.get(str(rsid))
            if isinstance(rec, dict) and rec.get('agent_id'):
                busy_agents.add(rec['agent_id'])
        started_output = []
        for step, owned in started_entries:
            sid = step['id']
            resume_agent_id = _find_resume_session(step, owned, sessions, busy_agents)
            if resume_agent_id:
                busy_agents.add(resume_agent_id)
                dispatch_mode = 'resume'
                prompt_text = _render_step_resume_prompt(
                    step, owned, repo, run_dir, acceptance_map
                )
                prompt_path = run_dir / f'step-{sid}-resume-prompt.md'
                pack_path = None
            else:
                dispatch_mode = 'fresh'
                pack_path = packs.get(sid)
                prompt_text = _render_step_prompt(
                    step,
                    owned,
                    parsed,
                    digest,
                    owner,
                    repo,
                    args.plan,
                    run_dir,
                    role_profile,
                    acceptance_map,
                    pack_path,
                )
                prompt_path = run_dir / f'step-{sid}-prompt.md'
            prompt_path.write_text(prompt_text, encoding='utf-8')
            entry = {
                'step_id': sid,
                'title': step['title'],
                'owned_paths': owned,
                'dispatch_mode': dispatch_mode,
                'prompt_path': str(prompt_path),
                'prompt_sha256': _sha256_path(prompt_path),
                'context_pack': pack_path,
                'role_profile': {
                    'name': role_profile.get('name'),
                    'model': role_profile.get('model'),
                    'effort': role_profile.get('effort'),
                },
            }
            if resume_agent_id:
                entry['resume_agent_id'] = resume_agent_id
            started_output.append(entry)
    else:
        started_output = []

    all_running = sorted(
        running_ids | {entry['step_id'] for entry in started_output}, key=_step_id_key
    )
    all_done = (
        len(done_ids) == len(parsed['steps']) and not all_running and not blocked_ids
    )
    return 0, {
        'status': 'done' if all_done else ('dispatch' if started_output else 'idle'),
        'plan_digest': digest,
        'revision': revision,
        'started': started_output,
        'running': all_running,
        'done': sorted(done_ids, key=_step_id_key),
        'blocked': sorted(blocked_ids, key=_step_id_key),
        'all_done': all_done,
    }


def _tick_plan_step(plan_path, step_id):
    target = Path(plan_path)
    original = target.read_text(encoding='utf-8')
    pattern = re.compile(
        rf'^(\s*{re.escape(str(step_id))}\.\s*)\[\s\](\s+.*)$',
        re.MULTILINE,
    )
    updated, count = pattern.subn(r'\1[x]\2', original, count=1)
    if count != 1:
        already = re.search(
            rf'^\s*{re.escape(str(step_id))}\.\s*\[[xX]\]\s+',
            original,
            re.MULTILINE,
        )
        if already:
            return True
        raise ValueError(
            f'could not find unchecked heading for step {step_id} in {plan_path}'
        )
    target.write_text(updated, encoding='utf-8')
    re_parsed = plan_module.parse_plan(str(target))
    matched = [s for s in re_parsed['steps'] if str(s['id']) == str(step_id)]
    if not matched or not matched[0].get('done'):
        raise ValueError(f'mechanical tick verification failed for step {step_id}')
    return True


def cmd_finish(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_env = common.run_env_for(run_dir)
    identity = _resolve_identity(args.plan, repo_arg=args.repo)
    repo = identity['worktree_root']
    step_id = str(args.step)

    code, state = run_state_module.run('show', {'identity': identity}, args.state_root)
    if code != 0:
        return code, state
    ownership = state.get('ownership') or {}
    owner = ownership.get('owner')
    if ownership.get('state') != 'active' or not owner:
        return 1, {
            'error': {
                'code': 'owner_required',
                'message': 'active ownership is required before recording step completion',
            }
        }

    handback_data = _load_json_arg(args.handback, '--handback')
    if not isinstance(handback_data, dict):
        raise ValueError('--handback must be a JSON object')
    handback_text = handback_data.get('handback')
    if not isinstance(handback_text, str) or not handback_text.strip():
        raise ValueError('handback JSON requires non-empty string "handback"')
    changed_files = handback_data.get('changed_files') or []
    if not isinstance(changed_files, list):
        raise ValueError('handback changed_files must be a list')
    checks = list(handback_data.get('checks') or [])

    repo_path = Path(repo)
    hashes = dict(handback_data.get('hashes') or {})
    existing_paths = []
    for rel_path in changed_files:
        candidate = repo_path / rel_path
        if os.path.lexists(candidate):
            existing_paths.append(rel_path)
            hashes[rel_path] = _sha256_path(candidate)

    if existing_paths:
        gate = common.style_gate_for_handback(
            run_dir,
            f'step-{step_id}',
            repo,
            existing_paths,
            handback_data.get('style_gate_report'),
            run_env,
        )
        if not gate['passed']:
            return 0, {
                'status': 'style_gate_failed',
                'step_id': int(step_id) if step_id.isdigit() else step_id,
                'report_path': gate['report_path'],
                'diagnostics': gate['diagnostics'],
                'deadline_exceeded': gate['deadline_exceeded'],
            }
        for record in gate['report'].get('files', []):
            rel = record.get('path')
            if rel and record.get('sha256'):
                hashes[rel] = record['sha256']
        checks.append(
            {
                'command': 'style-gate',
                'argv': gate['argv'],
                'cwd': repo,
                'exit_status': 0,
                'log_path': gate['report_path'],
                'input_hashes': {p: hashes[p] for p in existing_paths if p in hashes},
                'kind': 'auto',
                'reused': gate['reused'],
            }
        )

    if getattr(args, 'verify_regression', False):
        unit_id = int(step_id) if step_id.isdigit() else step_id
        blocker_payload, vr_check_entry, _ = common.verify_regression_for_finish(
            run_dir,
            f'step-{step_id}',
            repo,
            changed_files,
            run_env,
            'step_id',
            unit_id,
        )
        if blocker_payload is not None:
            return 1, blocker_payload
        checks.append(
            {
                'command': 'verify-regression',
                'argv': vr_check_entry['command'],
                'cwd': repo,
                'exit_status': vr_check_entry['exit_status'],
                'log_path': vr_check_entry['log_path'],
                'input_hashes': {p: hashes[p] for p in existing_paths if p in hashes},
                'kind': 'auto',
            }
        )

    if not hashes:
        plan_rel = os.path.relpath(identity['plan_realpath'], repo).replace(os.sep, '/')
        hashes[plan_rel] = plan_module.plan_digest(plan_module.parse_plan(args.plan))

    rec_code, rec_payload = run_state_module.run(
        'record',
        {
            'identity': identity,
            'owner': owner,
            'expected_revision': state['revision'],
            'step': step_id,
            'handback': handback_text,
            'changed_files': changed_files,
            'checks': checks,
            'hashes': hashes,
        },
        args.state_root,
    )
    if rec_code != 0:
        return rec_code, rec_payload

    agent_id = handback_data.get('agent_id') or handback_data.get('session_id')
    if isinstance(agent_id, str) and agent_id.strip():
        sessions = _load_sessions(run_dir)
        sessions[step_id] = {
            'agent_id': agent_id.strip(),
            'owned_paths': sorted(set(changed_files)),
        }
        _save_sessions(run_dir, sessions)

    ticked = _tick_plan_step(args.plan, step_id)
    _, updated_state = run_state_module.run(
        'show', {'identity': identity}, args.state_root
    )
    parsed = plan_module.parse_plan(args.plan)
    done_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in updated_state['steps'].items()
        if info['status'] == 'done'
    }
    running_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in updated_state['steps'].items()
        if info['status'] == 'running'
    }
    blocked_ids = {
        int(sid) if sid.isdigit() else sid
        for sid, info in updated_state['steps'].items()
        if info['status'] in ('blocked', 'needs-manual-check')
    }
    next_ready, _ = plan_module.compute_ready_steps(
        parsed,
        done_ids=done_ids,
        running_ids=running_ids,
        excluded_ids=blocked_ids,
    )
    all_done = len(done_ids) == len(parsed['steps'])

    remaining_owned = set()
    for step_item in parsed['steps']:
        if step_item['id'] not in done_ids:
            remaining_owned |= plan_module.step_owned_paths(step_item)
    streaming_ready = sorted(
        p
        for p in changed_files
        if p not in remaining_owned and os.path.lexists(repo_path / p)
    )
    finish_payload = {
        'status': 'recorded',
        'step_id': int(step_id) if step_id.isdigit() else step_id,
        'revision': rec_payload['revision'],
        'ticked': ticked,
        'next_ready': next_ready,
        'all_done': all_done,
        'streaming_review_ready': streaming_ready if not all_done else [],
    }
    if streaming_ready and not all_done:
        harness = getattr(args, 'harness', None) or common.load_run_harness(
            _run_meta_path(run_dir)
        )
        finish_payload['streaming_review_argv'] = common.streaming_review_argv(
            repo, harness, run_dir, f'step-{step_id}', streaming_ready
        )
    return 0, finish_payload


def cmd_wrapup_prep(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_env = common.run_env_for(run_dir)
    identity = _resolve_identity(args.plan, repo_arg=args.repo)
    repo = identity['worktree_root']

    code, state = run_state_module.run('show', {'identity': identity}, args.state_root)
    if code != 0:
        return code, state

    parsed = plan_module.parse_plan(args.plan)
    plan_rel = os.path.relpath(identity['plan_realpath'], repo).replace(os.sep, '/')

    scope_set = {
        p
        for cp in (state.get('checkpoints') or [])
        for p in (cp.get('changed_files') or [])
    }
    if not scope_set:
        for step in parsed['steps']:
            scope_set |= plan_module.step_owned_paths(step)
    scope_list = sorted(scope_set)
    scope_path = run_dir / 'wrapup-scope.json'
    _write_json(scope_path, scope_list)

    acceptance_map = _parse_acceptance_map(parsed, state=state)
    acceptance_ids = state.get('accepted_criteria') or parsed.get('acceptance') or []
    acceptance_list = [
        {
            'id': cid,
            'text': acceptance_map.get(cid, cid),
            'source': f'{plan_rel}#acceptance',
        }
        for cid in acceptance_ids
    ]
    acceptance_path = run_dir / 'wrapup-acceptance.json'
    _write_json(acceptance_path, acceptance_list)

    seen_checks = set()
    check_results = []
    for step_info in state.get('steps', {}).values():
        for ev in step_info.get('evidence') or []:
            for chk in ev.get('checks') or []:
                if chk.get('kind', 'auto') != 'auto' or chk.get('status') != 'passed':
                    continue
                if chk.get('command') == 'style-gate':
                    continue
                argv = chk.get('argv')
                log_path = chk.get('log_path') or ''
                if not isinstance(argv, list) or not argv:
                    continue
                if log_path and not Path(log_path).is_file():
                    continue
                key = (tuple(argv), log_path)
                if key in seen_checks:
                    continue
                seen_checks.add(key)
                check_results.append(
                    {
                        'command': argv,
                        'exit_status': chk.get('exit_status', 0),
                        'log_path': log_path,
                    }
                )
    checks_path = run_dir / 'wrapup-checks.json'
    _write_json(checks_path, check_results)

    merged_gate = common.merge_style_gate_reports(
        run_dir, repo, scope_list, 'step-*-style-gate.json', run_env
    )
    extra_args = []
    if args.no_commit:
        extra_args.append('--no-commit')
    if args.mode:
        extra_args.extend(['--mode', args.mode])
    if getattr(args, 'verify_regression', False):
        extra_args.append('--verify-regression')
    flow_argv = common.wrapup_flow_argv(repo, args.harness, run_dir, extra_args)
    return 0, common.wrapup_payload(
        run_dir, merged_gate, flow_argv, args.run_start, run_env
    )


def build_parser():
    parser = Parser(description='Composite step execution engine for plan-do.')
    sub = parser.add_subparsers(dest='command', required=True)

    next_p = sub.add_parser('next')
    next_p.add_argument('--plan', required=True)
    next_p.add_argument('--state-root', required=True)
    next_p.add_argument('--run-dir', required=True)
    next_p.add_argument('--harness', required=True)
    next_p.add_argument('--repo')
    next_p.add_argument('--provider')
    next_p.add_argument('--max-parallel', type=int, default=5)

    finish_p = sub.add_parser('finish')
    finish_p.add_argument('--plan', required=True)
    finish_p.add_argument('--state-root', required=True)
    finish_p.add_argument('--run-dir', required=True)
    finish_p.add_argument('--step', required=True)
    finish_p.add_argument('--handback', required=True)
    finish_p.add_argument('--repo')
    finish_p.add_argument('--harness')
    finish_p.add_argument('--verify-regression', action='store_true')

    wrap_p = sub.add_parser('wrapup-prep')
    wrap_p.add_argument('--plan', required=True)
    wrap_p.add_argument('--state-root', required=True)
    wrap_p.add_argument('--run-dir', required=True)
    wrap_p.add_argument('--harness', required=True)
    wrap_p.add_argument('--repo')
    wrap_p.add_argument('--no-commit', action='store_true')
    wrap_p.add_argument('--mode', choices=('fast', 'standard', 'thorough'))
    wrap_p.add_argument('--verify-regression', action='store_true')
    wrap_p.add_argument('--run-start', action='store_true')
    return parser


def main(argv=None):
    started = time.monotonic()
    run_id = os.environ.get('AGENTS_RUN_ID')
    parser = build_parser()
    command = 'unknown'
    try:
        args = parser.parse_args(argv)
        command = args.command
        if not run_id and getattr(args, 'run_dir', None):
            run_id = Path(args.run_dir).name
        if args.command == 'next':
            code, payload = cmd_next(args)
        elif args.command == 'finish':
            code, payload = cmd_finish(args)
        elif args.command == 'wrapup-prep':
            code, payload = cmd_wrapup_prep(args)
        else:
            raise ValueError(f'unknown command: {args.command}')
    except SystemExit as exit_req:
        if exit_req.code:
            _metrics.record_run(f'plan-step-{command}', 'fail', started, run_id=run_id)
        raise
    except (OSError, ValueError) as exc:
        _metrics.record_run(f'plan-step-{command}', 'fail', started, run_id=run_id)
        print(
            json.dumps({'error': {'code': 'usage', 'message': str(exc)}}),
            file=sys.stderr,
        )
        return 2

    metric_fields = {}
    if isinstance(payload, dict):
        if payload.get('status'):
            metric_fields['outcome'] = str(payload['status'])
        if 'started' in payload:
            metric_fields['started_count'] = len(payload['started'])
            metric_fields['resumed_workers'] = sum(
                1
                for item in payload['started']
                if item.get('dispatch_mode') == 'resume'
            )
        if 'streaming_review_ready' in payload:
            metric_fields['streaming_candidates'] = len(
                payload['streaming_review_ready']
            )
    _metrics.record_run(
        f'plan-step-{command}',
        'ok' if code == 0 else 'fail',
        started,
        run_id=run_id,
        **metric_fields,
    )

    if code == 0:
        print(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        print(
            json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True),
            file=sys.stderr,
        )
    return code


if __name__ == '__main__':
    sys.exit(main())
