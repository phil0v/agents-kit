#!/usr/bin/env python3
"""Composite execution driver for spec-flow."""

import argparse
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
from _flow.prompts import INLINE_PACK_MAX_BYTES, _fenced  # noqa: E402
import repository  # noqa: E402


def _load_local(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_script(script_path, module_name):
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


spec_state_mod = _load_local('spec_state.py', 'spec_step_spec_state')
repo_facts_mod = _load_script(SCRIPTS_DIR / 'repo-facts.py', 'spec_step_repo_facts')

TASK_LINE_RE = re.compile(
    r'^\s*[-*]\s+\[([ xX])\]\s+(?:([A-Za-z0-9_.-]+)\s+)?(.+?)\s*$'
)
UNCHECKED_BOX_RE = re.compile(r'^(\s*[-*]\s+)\[ \]')
CHECK_FIELDS_HINT = (
    '`checks` entries each with `argv` (list), integer `exit_status`, and `log_path`'
)
BACKTICK_PATH_RE = re.compile(r'`([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)`')
SCENARIO_RE = re.compile(r'^#{2,6}\s+Scenario:\s*(.+?)\s*$')


Parser = common.Parser
_sha256_path = common.sha256_path
_write_json = common.write_json
_load_json_arg = common.load_json_arg
_run_package_script = common.run_package_script


def _parse_tasks(tasks_path):
    text = Path(tasks_path).read_text(encoding='utf-8')
    tasks = []
    auto_idx = 0
    for line_no, line in enumerate(text.splitlines(), start=1):
        match = TASK_LINE_RE.match(line)
        if not match:
            continue
        auto_idx += 1
        mark = match.group(1)
        raw_id = match.group(2)
        title = match.group(3).strip()
        if raw_id and re.match(r'^\d+(?:\.\d+)*$', raw_id):
            task_id = raw_id
        else:
            task_id = f't{auto_idx}'
            if raw_id:
                title = f'{raw_id} {title}'
        paths = sorted(set(BACKTICK_PATH_RE.findall(line)))
        tasks.append(
            {
                'id': task_id,
                'done': mark.lower() == 'x',
                'title': title,
                'paths': paths,
                'line': line_no,
            }
        )
    return tasks


def _collect_acceptance(repo_root, change_name, tasks):
    change_dir = Path(repo_root) / 'openspec' / 'changes' / change_name
    items = []
    specs_dir = change_dir / 'specs'
    if specs_dir.is_dir():
        idx = 0
        for spec_file in sorted(specs_dir.rglob('spec.md')):
            rel_spec = spec_file.relative_to(repo_root).as_posix()
            for line in spec_file.read_text(
                encoding='utf-8', errors='replace'
            ).splitlines():
                match = SCENARIO_RE.match(line)
                if match:
                    idx += 1
                    items.append(
                        {
                            'id': f'S{idx}',
                            'text': match.group(1).strip(),
                            'source': rel_spec,
                        }
                    )
    if not items:
        tasks_rel = f'openspec/changes/{change_name}/tasks.md'
        for task in tasks:
            items.append(
                {
                    'id': f'T{task["id"]}',
                    'text': task['title'],
                    'source': tasks_rel,
                }
            )
    return items


def _build_context_pack(run_dir, repo, paths, role_profile, run_env):
    regular = sorted(
        p
        for p in paths
        if (Path(repo) / p).is_file() and not (Path(repo) / p).is_symlink()
    )
    if not regular:
        return None
    files_json = run_dir / 'workstream-pack-files.json'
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
    pack_path = run_dir / 'workstream-pack.txt'
    pack_path.write_text(proc.stdout, encoding='utf-8')
    return str(pack_path)


def _render_workstream_prompt(
    change_name,
    repo,
    run_dir,
    tasks,
    owned_paths,
    role_profile,
    pack_path,
    facts,
):
    pending = [t for t in tasks if not t['done']]
    existing_paths = sorted(p for p in owned_paths if os.path.lexists(Path(repo) / p))
    pack_text = None
    if pack_path and Path(pack_path).is_file():
        raw_bytes = Path(pack_path).read_bytes()
        if len(raw_bytes) <= INLINE_PACK_MAX_BYTES:
            pack_text = raw_bytes.decode('utf-8', errors='replace')
    role_source = role_profile.get('role_source') or {}

    lines = [
        f'# OpenSpec workstream dispatch: {change_name}',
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
            f'- Change directory: `openspec/changes/{change_name}`',
            f'- Python executable: `{facts.get("python_executable", sys.executable)}`',
            f'- Referenced paths ({len(owned_paths)}): '
            + (', '.join(f'`{p}`' for p in owned_paths) if owned_paths else 'none'),
            '',
            '## Pending tasks',
            '',
        ]
    )
    for task in pending:
        lines.append(f'- `{task["id"]}`: {task["title"]}')

    lines.extend(['', '## Validation commands', ''])
    if existing_paths:
        gate_argv = [
            sys.executable,
            str(SCRIPTS_DIR / 'style-gate.py'),
            '--repo',
            repo,
            '--check-only',
            *existing_paths,
        ]
        lines.append(f'- Style gate check: `{shlex.join(gate_argv)}`')
    for chk in facts.get('declared_checks') or []:
        lines.append(
            f'- Declared check ({chk.get("source", "")}): `{chk.get("command", "")}`'
        )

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
            f'Write handback JSON to `{run_dir / "task-handback.json"}` (`handback`, `changed_files`, {CHECK_FIELDS_HINT}, optional `agent_id`) and report changed files with post-edit SHA-256 hashes.',
        ]
    )
    return '\n'.join(lines) + '\n'


def _find_task(tasks, task_id):
    for task in tasks:
        if task['id'] == str(task_id):
            return task
    raise ValueError(
        f'unknown task id {task_id}; known ids: {[t["id"] for t in tasks]}'
    )


def _tick_task(tasks_path, task_id):
    """Tick the checkbox on the parsed line of task_id; return True once it is ticked."""
    target = Path(tasks_path)
    task = _find_task(_parse_tasks(target), task_id)
    if task['done']:
        return True
    original = target.read_text(encoding='utf-8')
    lines = original.splitlines(keepends=True)
    index = task['line'] - 1
    updated_line, count = UNCHECKED_BOX_RE.subn(r'\1[x]', lines[index], count=1)
    if count != 1:
        raise ValueError(f'could not find unchecked task {task_id} in {tasks_path}')
    lines[index] = updated_line
    target.write_text(''.join(lines), encoding='utf-8')
    if not _find_task(_parse_tasks(target), task_id)['done']:
        raise ValueError(f'mechanical tick verification failed for task {task_id}')
    return True


def _run_meta_path(run_dir):
    return Path(run_dir) / 'spec-run-meta.json'


def _validated_checks(raw_checks):
    if not isinstance(raw_checks, list):
        raise ValueError('handback checks must be a list')
    checks = []
    for index, chk in enumerate(raw_checks):
        label = f'handback checks[{index}]'
        if not isinstance(chk, dict):
            raise ValueError(f'{label} must be an object')
        argv = chk.get('argv')
        if not (
            isinstance(argv, list)
            and argv
            and all(isinstance(item, str) and item for item in argv)
        ):
            raise ValueError(f'{label} requires a non-empty string list "argv"')
        exit_status = chk.get('exit_status')
        if isinstance(exit_status, bool) or not isinstance(exit_status, int):
            raise ValueError(f'{label} requires an integer "exit_status"')
        log_path = chk.get('log_path')
        if not isinstance(log_path, str) or not log_path.strip():
            raise ValueError(f'{label} requires a non-empty string "log_path"')
        checks.append(chk)
    return checks


def _change_dir_files(repo, change_name):
    """Return modified and untracked files under the change directory."""
    change_rel = f'openspec/changes/{change_name}'
    output = repository.run_git(
        repo,
        'status',
        '--porcelain=v1',
        '-z',
        '--untracked-files=all',
        '--',
        change_rel,
    )
    entries = output.split('\0')
    files = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        files.add(entry[3:])
        if entry[0] in 'RC':
            index += 1
    return files


def _sync_state(state_file, change_name, tasks):
    """Create spec state, or add only new tasks to the existing state of this change."""
    if Path(state_file).is_file():
        state = spec_state_mod._read_state(state_file)
        if state.get('change') != change_name:
            raise ValueError(
                f'state_exists: {state_file} belongs to change {state.get("change")!r}'
            )
        added = []
        for task in tasks:
            if task['id'] not in state['tasks']:
                state['tasks'][task['id']] = {
                    'status': 'done' if task['done'] else 'pending',
                    'files': task['paths'],
                    'notes': task['title'],
                }
                added.append(task['id'])
        if added:
            state['updated_at'] = spec_state_mod._utc_now()
            spec_state_mod._write_state_atomic(state_file, state)
        return True
    init_payload = [
        {
            'id': t['id'],
            'status': 'done' if t['done'] else 'pending',
            'files': t['paths'],
            'notes': t['title'],
        }
        for t in tasks
    ]
    spec_state_mod.cmd_init(
        argparse.Namespace(
            state_file=state_file,
            change=change_name,
            tasks=json.dumps(init_payload),
        )
    )
    return False


def cmd_start(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    common.save_run_harness(_run_meta_path(run_dir), args.harness)
    run_env = common.run_env_for(run_dir)
    repo = repository.repository_identity(args.repo or os.getcwd())['root']

    if not args.skip_preflight:
        preflight_args = [sys.executable, str(HERE / 'spec-preflight.py'), args.change]
        if args.project_input:
            preflight_args.extend(['--project-input', args.project_input])
        pre_proc = subprocess.run(
            preflight_args,
            cwd=repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=dict(os.environ, **run_env),
        )
        if pre_proc.returncode != 0:
            return pre_proc.returncode, {
                'error': {
                    'code': 'preflight_failed',
                    'message': (pre_proc.stderr or pre_proc.stdout).strip(),
                }
            }

    tasks_path = Path(repo) / 'openspec' / 'changes' / args.change / 'tasks.md'
    if not tasks_path.is_file():
        raise ValueError(f'missing tasks.md: {tasks_path}')

    tasks = _parse_tasks(tasks_path)
    if not tasks:
        raise ValueError(f'no tasks found in {tasks_path}')

    state_file = run_dir / 'spec-state.json'
    resumed = _sync_state(state_file, args.change, tasks)

    pending = [t for t in tasks if not t['done']]
    facts = repo_facts_mod.collect_repo_facts(
        repo,
        harness=args.harness,
        provider=args.provider,
        include_instructions=False,
    )
    if not pending:
        return 0, {
            'status': 'done',
            'change': args.change,
            'state_file': str(state_file),
            'resumed': resumed,
            'pending_tasks': [],
            'all_done': True,
            'repo_facts': facts,
        }

    prof_args = ['--harness', args.harness, '--role', 'worker']
    if args.provider:
        prof_args.extend(['--provider', args.provider])
    prof_proc = _run_package_script('role-profile.py', prof_args, run_env=run_env)
    if prof_proc.returncode != 0:
        raise ValueError(
            f'role-profile.py failed: {prof_proc.stdout or prof_proc.stderr}'
        )
    role_profile = json.loads(prof_proc.stdout)

    owned_paths = sorted({p for t in pending for p in t['paths']})
    pack_path = _build_context_pack(run_dir, repo, owned_paths, role_profile, run_env)
    prompt_text = _render_workstream_prompt(
        args.change,
        repo,
        run_dir,
        tasks,
        owned_paths,
        role_profile,
        pack_path,
        facts,
    )
    prompt_path = run_dir / 'workstream-prompt.md'
    prompt_path.write_text(prompt_text, encoding='utf-8')
    return 0, {
        'status': 'dispatch',
        'change': args.change,
        'state_file': str(state_file),
        'resumed': resumed,
        'prompt_path': str(prompt_path),
        'prompt_sha256': _sha256_path(prompt_path),
        'context_pack': pack_path,
        'pending_tasks': [t['id'] for t in pending],
        'owned_paths': owned_paths,
        'all_done': False,
        'role_profile': {
            'name': role_profile.get('name'),
            'model': role_profile.get('model'),
            'effort': role_profile.get('effort'),
        },
        'repo_facts': facts,
    }


def cmd_finish(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_env = common.run_env_for(run_dir)
    repo = repository.repository_identity(args.repo or os.getcwd())['root']
    state_file = run_dir / 'spec-state.json'
    tasks_path = Path(repo) / 'openspec' / 'changes' / args.change / 'tasks.md'
    if not tasks_path.is_file():
        raise ValueError(f'missing tasks.md: {tasks_path}')

    handback_data = _load_json_arg(args.handback, '--handback')
    if not isinstance(handback_data, dict):
        raise ValueError('--handback must be a JSON object')
    changed_files = handback_data.get('changed_files') or []
    if not isinstance(changed_files, list):
        raise ValueError('handback changed_files must be a list')
    checks = _validated_checks(handback_data.get('checks') or [])
    _find_task(_parse_tasks(tasks_path), args.task)
    notes = str(handback_data.get('notes') or handback_data.get('handback') or '')

    repo_path = Path(repo)
    existing_paths = [p for p in changed_files if os.path.lexists(repo_path / p)]
    if existing_paths:
        gate = common.style_gate_for_handback(
            run_dir,
            f'task-{args.task}',
            repo,
            existing_paths,
            handback_data.get('style_gate_report'),
            run_env,
        )
        if not gate['passed']:
            return 0, {
                'status': 'style_gate_failed',
                'task_id': args.task,
                'report_path': gate['report_path'],
                'diagnostics': gate['diagnostics'],
                'deadline_exceeded': gate['deadline_exceeded'],
            }

    if getattr(args, 'verify_regression', False):
        blocker_payload, vr_check_entry, vr_payload = (
            common.verify_regression_for_finish(
                run_dir,
                f'task-{args.task}',
                repo,
                changed_files,
                run_env,
                'task_id',
                str(args.task),
            )
        )
        if blocker_payload is not None:
            return 1, blocker_payload
        checks.append(
            {
                'argv': vr_check_entry['command'],
                'exit_status': vr_check_entry['exit_status'],
                'log_path': vr_check_entry['log_path'],
                'notes': f'verify-regression: {vr_payload.get("status", "ok")}',
            }
        )

    ticked = _tick_task(tasks_path, args.task)
    task_out = spec_state_mod.cmd_record_task(
        argparse.Namespace(
            state_file=state_file,
            task_id=str(args.task),
            status='done',
            files=json.dumps(changed_files) if changed_files else None,
            notes=notes,
        )
    )
    for chk in checks:
        spec_state_mod.cmd_record_check(
            argparse.Namespace(
                state_file=state_file,
                command=json.dumps(chk['argv']),
                exit_status=chk['exit_status'],
                log_path=chk.get('log_path'),
                notes=chk.get('notes'),
            )
        )

    tasks_after = _parse_tasks(tasks_path)
    pending_tasks = [t for t in tasks_after if not t['done']]
    all_done = not pending_tasks
    remaining_owned = {p for t in pending_tasks for p in t['paths']}
    streaming_ready = sorted(
        p
        for p in changed_files
        if p not in remaining_owned and os.path.lexists(repo_path / p)
    )
    payload = {
        'status': 'recorded',
        'task_id': str(args.task),
        'ticked': ticked,
        'pending_tasks': task_out.get('pending_tasks', []),
        'all_done': all_done,
        'streaming_review_ready': streaming_ready if not all_done else [],
    }
    if streaming_ready and not all_done:
        harness = getattr(args, 'harness', None) or common.load_run_harness(
            _run_meta_path(run_dir)
        )
        payload['streaming_review_argv'] = common.streaming_review_argv(
            repo, harness, run_dir, f'task-{args.task}', streaming_ready
        )
    return 0, payload


def cmd_wrapup_prep(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_env = common.run_env_for(run_dir)
    repo = repository.repository_identity(args.repo or os.getcwd())['root']
    state_file = run_dir / 'spec-state.json'
    tasks_path = Path(repo) / 'openspec' / 'changes' / args.change / 'tasks.md'
    if not tasks_path.is_file():
        raise ValueError(f'missing tasks.md: {tasks_path}')

    tasks = _parse_tasks(tasks_path)
    state = spec_state_mod._read_state(state_file)
    scope_set = {
        p
        for rec in (state.get('tasks') or {}).values()
        for p in (rec.get('files') or [])
    }
    if not scope_set:
        scope_set = {p for t in tasks for p in t['paths']}
    scope_set |= _change_dir_files(repo, args.change)
    scope_list = sorted(scope_set)
    scope_path = run_dir / 'wrapup-scope.json'
    _write_json(scope_path, scope_list)

    acceptance_list = _collect_acceptance(repo, args.change, tasks)
    acceptance_path = run_dir / 'wrapup-acceptance.json'
    _write_json(acceptance_path, acceptance_list)

    check_results = []
    for chk in state.get('checks') or []:
        if chk.get('exit_status', 1) != 0:
            continue
        log_path = chk.get('log_path') or ''
        if log_path and not Path(log_path).is_file():
            continue
        check_results.append(
            {
                'command': chk['command'],
                'exit_status': chk['exit_status'],
                'log_path': log_path,
            }
        )
    checks_path = run_dir / 'wrapup-checks.json'
    _write_json(checks_path, check_results)

    merged_gate = common.merge_style_gate_reports(
        run_dir, repo, scope_list, 'task-*-style-gate.json', run_env
    )
    extra_args = ['--no-commit']
    if args.async_checks:
        extra_args.append('--async-checks')
    if args.auto_checks:
        extra_args.append('--auto-checks')
    if args.verify_regression:
        extra_args.append('--verify-regression')
    flow_argv = common.wrapup_flow_argv(repo, args.harness, run_dir, extra_args)
    return 0, common.wrapup_payload(
        run_dir, merged_gate, flow_argv, args.run_start, run_env
    )


def build_parser():
    parser = Parser(description='Composite execution driver for spec-flow.')
    sub = parser.add_subparsers(dest='command', required=True)

    start_p = sub.add_parser('start')
    start_p.add_argument('--change', required=True)
    start_p.add_argument('--run-dir', required=True)
    start_p.add_argument('--harness', required=True)
    start_p.add_argument('--repo')
    start_p.add_argument('--provider')
    start_p.add_argument('--project-input')
    start_p.add_argument('--skip-preflight', action='store_true')

    finish_p = sub.add_parser('finish')
    finish_p.add_argument('--change', required=True)
    finish_p.add_argument('--run-dir', required=True)
    finish_p.add_argument('--task', required=True)
    finish_p.add_argument('--handback', required=True)
    finish_p.add_argument('--repo')
    finish_p.add_argument('--harness')
    finish_p.add_argument('--verify-regression', action='store_true')

    wrap_p = sub.add_parser('wrapup-prep')
    wrap_p.add_argument('--change', required=True)
    wrap_p.add_argument('--run-dir', required=True)
    wrap_p.add_argument('--harness', required=True)
    wrap_p.add_argument('--repo')
    wrap_p.add_argument('--async-checks', action='store_true')
    wrap_p.add_argument('--auto-checks', action='store_true')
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
        if args.command == 'start':
            code, payload = cmd_start(args)
        elif args.command == 'finish':
            code, payload = cmd_finish(args)
        elif args.command == 'wrapup-prep':
            code, payload = cmd_wrapup_prep(args)
        else:
            raise ValueError(f'unknown command: {args.command}')
    except SystemExit as exit_req:
        if exit_req.code:
            _metrics.record_run(f'spec-step-{command}', 'fail', started, run_id=run_id)
        raise
    except (OSError, ValueError) as exc:
        _metrics.record_run(f'spec-step-{command}', 'fail', started, run_id=run_id)
        print(
            json.dumps({'error': {'code': 'usage', 'message': str(exc)}}),
            file=sys.stderr,
        )
        return 2

    metric_fields = {}
    if isinstance(payload, dict) and payload.get('status'):
        metric_fields['outcome'] = str(payload['status'])
    _metrics.record_run(
        f'spec-step-{command}',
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
