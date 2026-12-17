"""Pure callback-driven workflow orchestrator for wrap-up and plan-do."""

import asyncio
from dataclasses import dataclass, field
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from .fixes import _partition_worker_batches
from .verify_findings import verify_findings

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = SCRIPTS_DIR.parent
FLOW_SCRIPT = str(SCRIPTS_DIR / 'flow.py')
PLAN_STEP_SCRIPT = str(
    PACKAGE_ROOT / 'skills' / 'plan-new' / 'scripts' / 'plan-step.py'
)

ANTIGRAVITY_MODEL_TIERS = frozenset({'inherit', 'flash_lite', 'flash', 'pro'})
MAX_STYLE_GATE_RETRIES = 2
DEFAULT_WAVE_SIZE = 4

REVIEWER_RESULT_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'group': {'type': 'string'},
        'read': {'type': 'array', 'items': {'type': 'string'}},
        'findings': {'type': 'array', 'items': {'type': 'object'}},
        'acceptance': {'type': 'array', 'items': {'type': 'object'}},
        'dispatch_seconds': {'type': 'number'},
        'tool_calls': {'type': 'integer'},
        'agent_id': {'type': 'string'},
    },
    'required': ['group', 'read', 'findings', 'acceptance'],
}

FIX_WORKER_RESULT_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'status': {'type': 'string', 'enum': ['done', 'blocked']},
        'changed_files': {'type': 'array', 'items': {'type': 'string'}},
        'added_files': {'type': 'object'},
        'dispositions': {'type': 'array', 'items': {'type': 'object'}},
        'checks': {'type': 'array', 'items': {'type': 'object'}},
        'tool_calls': {'type': 'integer'},
        'dispatch_seconds': {'type': 'number'},
        'blocker': {'type': 'string'},
        'agent_id': {'type': 'string'},
    },
    'required': ['status', 'changed_files', 'dispositions'],
}

STEP_WORKER_RESULT_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'status': {'type': 'string', 'enum': ['done', 'blocked']},
        'handback': {'type': 'string'},
        'changed_files': {'type': 'array', 'items': {'type': 'string'}},
        'checks': {'type': 'array', 'items': {'type': 'object'}},
        'style_gate_report': {'type': 'string'},
        'tool_calls': {'type': 'integer'},
        'dispatch_seconds': {'type': 'number'},
        'blocker': {'type': 'string'},
        'agent_id': {'type': 'string'},
    },
    'required': ['status', 'handback', 'changed_files'],
}

STYLE_GATE_FIX_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'status': {'type': 'string', 'enum': ['done', 'blocked']},
        'changed_files': {'type': 'array', 'items': {'type': 'string'}},
        'blocker': {'type': 'string'},
        'agent_id': {'type': 'string'},
    },
    'required': ['status', 'changed_files'],
}


@dataclass(frozen=True)
class AgentRequest:
    """Normalized agent dispatch payload passed to injected `run_agent` adapters."""

    role: str
    prompt: str
    schema: Dict[str, Any]
    title: str
    dispatch_mode: str = 'fresh'
    resume_agent_id: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    workspace: str = 'inherit'
    type_name: str = 'self'
    prompt_path: Optional[str] = None
    prompt_sha256: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


RunAgentFn = Callable[[AgentRequest], Union[Dict[str, Any], str, Awaitable[Any]]]
RunParallelFn = Callable[[Sequence[Any], Callable[[Any], Awaitable[Any]]], Any]
PhaseFn = Callable[[str], None]
LogFn = Callable[[str], None]


class OrchestratorError(RuntimeError):
    """Raised when an underlying workflow CLI invocation fails unexpectedly."""

    def __init__(
        self,
        message: str,
        returncode: int = 1,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.payload = payload


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _emit_phase(phase_fn: Optional[PhaseFn], name: str) -> None:
    if phase_fn is not None:
        phase_fn(name)


def _emit_log(log_fn: Optional[LogFn], message: str) -> None:
    if log_fn is not None:
        log_fn(message)


def _map_workflow_model(model: Optional[str]) -> Optional[str]:
    if isinstance(model, str) and model in ANTIGRAVITY_MODEL_TIERS:
        return model
    return None


def make_antigravity_adapters(
    workflow_globals: Dict[str, Any],
    default_type_name: str = 'self',
) -> Tuple[RunAgentFn, RunParallelFn, Optional[PhaseFn], Optional[LogFn]]:
    """Bind Antigravity `run_workflow` globals into orchestrator callbacks."""

    agent_fn = workflow_globals['agent']
    parallel_fn = workflow_globals['parallel']
    phase_fn = workflow_globals.get('phase')
    log_fn = workflow_globals.get('log')
    sessions: Dict[str, Any] = {}

    async def _run_agent(request: AgentRequest) -> Any:
        live_agent = None
        if request.dispatch_mode == 'resume' and request.resume_agent_id:
            live_agent = sessions.get(request.resume_agent_id)
        if live_agent is None:
            live_agent = agent_fn(
                role=request.title or request.role,
                type_name=request.type_name or default_type_name,
                workspace=request.workspace,
                model=_map_workflow_model(request.model),
            )
        result = await live_agent(request.prompt, request.schema)
        conversation_id = getattr(live_agent, 'conversation_id', None)
        if isinstance(conversation_id, str) and conversation_id.strip():
            cid = conversation_id.strip()
            sessions[cid] = live_agent
            if isinstance(result, dict) and not (
                result.get('agent_id') or result.get('session_id')
            ):
                result = {**result, 'agent_id': cid}
        return result

    async def _run_parallel(
        items: Sequence[Any], fn: Callable[[Any], Awaitable[Any]]
    ) -> List[Any]:
        return list(await parallel_fn(items, fn))

    return _run_agent, _run_parallel, phase_fn, log_fn


@dataclass(frozen=True)
class WorkflowContext:
    """Arguments, repository, and bound callbacks of one `run_workflow` entrypoint."""

    args: Dict[str, Any]
    repo: str
    type_name: str
    run_agent: RunAgentFn
    run_parallel: RunParallelFn
    phase: Optional[PhaseFn]
    log: Optional[LogFn]


def bind_workflow(workflow_globals: Dict[str, Any]) -> WorkflowContext:
    """Resolve the repository (`args.repo`, `WORKSPACES[0]`, cwd) and bind adapters."""

    args = dict(workflow_globals.get('args') or {})
    workspaces = workflow_globals.get('WORKSPACES') or ()
    repo = args.get('repo') or (workspaces[0] if workspaces else str(Path.cwd()))
    type_name = args.get('type_name', 'self')
    run_agent, run_parallel, phase_fn, log_fn = make_antigravity_adapters(
        workflow_globals, default_type_name=type_name
    )
    return WorkflowContext(
        args=args,
        repo=repo,
        type_name=type_name,
        run_agent=run_agent,
        run_parallel=run_parallel,
        phase=phase_fn,
        log=log_fn,
    )


def finish_workflow(
    label: str, outcome: Dict[str, Any], log: Optional[LogFn]
) -> Dict[str, Any]:
    """Log and print a workflow outcome as JSON, then return it."""

    _emit_log(log, f'{label} finished: {outcome.get("status")}')
    print(json.dumps(outcome, ensure_ascii=True, indent=2, sort_keys=True))
    return outcome


async def _default_parallel(
    items: Sequence[Any], fn: Callable[[Any], Awaitable[Any]]
) -> List[Any]:
    return list(await asyncio.gather(*(fn(item) for item in items)))


async def _run_in_parallel(
    run_parallel: Optional[RunParallelFn],
    items: Sequence[Any],
    fn: Callable[[Any], Awaitable[Any]],
) -> List[Any]:
    item_list = list(items)
    if not item_list:
        return []
    runner = run_parallel if run_parallel is not None else _default_parallel
    return list(await _maybe_await(runner(item_list, fn)))


def _parse_json_output(raw: str) -> Optional[Dict[str, Any]]:
    text = (raw or '').strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _run_cli_sync(
    argv: Sequence[str],
    cwd: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
) -> Tuple[int, Optional[Dict[str, Any]], str, str]:
    merged_env = os.environ.copy()
    if env_overrides:
        merged_env.update(env_overrides)
    proc = subprocess.run(
        list(argv),
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged_env,
    )
    payload = _parse_json_output(proc.stdout)
    if payload is None:
        payload = _parse_json_output(proc.stderr)
    return proc.returncode, payload, proc.stdout, proc.stderr


async def _run_cli(
    argv: Sequence[str],
    cwd: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
) -> Tuple[int, Optional[Dict[str, Any]], str, str]:
    return await asyncio.to_thread(_run_cli_sync, argv, cwd, env_overrides)


def _format_cli_error(
    label: str,
    returncode: int,
    payload: Optional[Dict[str, Any]],
    stdout: str,
    stderr: str,
) -> str:
    if isinstance(payload, dict):
        err = payload.get('error')
        if isinstance(err, dict) and err.get('message'):
            return f'{label} failed (rc={returncode}): {err["message"]}'
        if isinstance(err, str) and err:
            return f'{label} failed (rc={returncode}): {err}'
    detail = (stderr or stdout or '').strip()
    return f'{label} failed (rc={returncode}): {detail or "no output"}'


async def _run_script(
    script: str,
    args: Sequence[str],
    env_overrides: Optional[Dict[str, str]] = None,
    allow_error_codes: Sequence[int] = (),
) -> Tuple[int, Dict[str, Any]]:
    argv = [sys.executable, script, *args]
    rc, payload, stdout, stderr = await _run_cli(argv, env_overrides=env_overrides)
    if isinstance(payload, dict) and (rc == 0 or rc in allow_error_codes):
        return rc, payload
    raise OrchestratorError(
        _format_cli_error(Path(script).name, rc, payload, stdout, stderr),
        returncode=rc,
        payload=payload,
    )


def _write_json_file(path: Path, data: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=True, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )
    return str(path)


def _read_prompt_text(prompt_path: Optional[str], fallback: str) -> str:
    if prompt_path and Path(prompt_path).is_file():
        return Path(prompt_path).read_text(encoding='utf-8')
    return fallback


def _read_json_if_file(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        return None
    try:
        loaded = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


FileFingerprint = Optional[Tuple[int, str]]


def _file_fingerprint(path: Optional[str]) -> FileFingerprint:
    if not path:
        return None
    target = Path(path)
    try:
        return target.stat().st_mtime_ns, hashlib.sha256(
            target.read_bytes()
        ).hexdigest()
    except OSError:
        return None


def _read_json_written_since(
    path: Optional[str], before: FileFingerprint
) -> Optional[Dict[str, Any]]:
    after = _file_fingerprint(path)
    if after is None or after == before:
        return None
    return _read_json_if_file(path)


def _explicit_status(result: Dict[str, Any]) -> Optional[str]:
    reported = {result.get('status'), result.get('verdict')}
    if 'blocked' in reported:
        return 'blocked'
    if 'done' in reported:
        return 'done'
    return None


def _json_arg_value(value: Any, scratch_dir: Path, filename: str) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return f'@{_write_json_file(scratch_dir / filename, value)}'


def _extract_flag_value(argv: Sequence[str], flag: str) -> Optional[str]:
    for idx, token in enumerate(argv):
        if token == flag and idx + 1 < len(argv):
            return argv[idx + 1]
    return None


def _append_missing_flags(argv: List[str], flags: Sequence[str]) -> List[str]:
    updated = list(argv)
    for flag in flags:
        if flag not in updated:
            updated.append(flag)
    return updated


def _check_flags(
    check: Optional[Sequence[str]] = None,
    *,
    auto_checks: bool = False,
    async_checks: bool = False,
    lenses: bool = False,
    auto_lenses: bool = False,
) -> List[str]:
    flags: List[str] = []
    for cmd in check or ():
        flags.extend(['--check', cmd])
    switches = (
        (auto_checks, '--auto-checks'),
        (async_checks, '--async-checks'),
        (lenses, '--lenses'),
        (auto_lenses, '--auto-lenses'),
    )
    flags.extend(flag for enabled, flag in switches if enabled)
    return flags


def _build_record_fixes_args(
    run_dir: str,
    round_num: int,
    fix_summary: Dict[str, Any],
    extra_flags: Sequence[str] = (),
) -> List[str]:
    args = ['record-fixes', '--run-dir', run_dir, *extra_flags]
    if fix_summary.get('dispositions'):
        disp_file = Path(run_dir) / f'round-{round_num}-dispositions.json'
        _write_json_file(disp_file, {'dispositions': fix_summary['dispositions']})
        args.extend(['--dispositions', f'@{disp_file}'])
    if fix_summary.get('changed_files'):
        chg_file = Path(run_dir) / f'round-{round_num}-changed.json'
        _write_json_file(chg_file, fix_summary['changed_files'])
        args.extend(['--changed-files', f'@{chg_file}'])
    if fix_summary.get('added_files'):
        add_file = Path(run_dir) / f'round-{round_num}-added-fix.json'
        _write_json_file(add_file, fix_summary['added_files'])
        args.extend(['--added', f'@{add_file}'])
    if fix_summary.get('worker_seconds') is not None:
        args.extend(['--worker-seconds', str(fix_summary['worker_seconds'])])
    if fix_summary.get('worker_tool_calls'):
        args.extend(['--worker-tool-calls', str(fix_summary['worker_tool_calls'])])
    return args


def _build_flow_start_argv(
    repo: str,
    harness: str,
    scratch_dir: Path,
    *,
    run_dir: Optional[str] = None,
    scope: Optional[Sequence[str]] = None,
    scope_from: Optional[str] = None,
    baseline: Optional[str] = None,
    current_baseline: Optional[str] = None,
    mode: Optional[str] = None,
    gate: bool = False,
    no_commit: bool = False,
    acceptance: Any = None,
    constraints: Any = None,
    provider: Optional[str] = None,
    check_results: Any = None,
    prior_verdicts: Any = None,
    reuse_prior_verdicts: bool = True,
    check: Optional[Sequence[str]] = None,
    auto_checks: bool = True,
    async_checks: bool = True,
    verify_regression: bool = False,
    isolated_worktree: bool = False,
    lenses: bool = False,
    auto_lenses: bool = False,
    base_start_argv: Optional[Sequence[str]] = None,
) -> List[str]:
    if base_start_argv is not None:
        argv = list(base_start_argv)
    else:
        argv = [
            sys.executable,
            FLOW_SCRIPT,
            'start',
            '--repo',
            repo,
            '--harness',
            harness,
        ]
        if run_dir:
            argv.extend(['--run-dir', run_dir])
        if scope_from:
            argv.extend(['--scope-from', scope_from])
        for path in scope or ():
            argv.extend(['--scope', path])
        if baseline:
            argv.extend(['--baseline', baseline])
        if current_baseline:
            argv.extend(['--current-baseline', current_baseline])
        if mode:
            argv.extend(['--mode', mode])
        if gate:
            argv.append('--gate')
        if no_commit:
            argv.append('--no-commit')
        if provider:
            argv.extend(['--provider', provider])
        acc_arg = _json_arg_value(acceptance, scratch_dir, 'start-acceptance.json')
        if acc_arg is not None:
            argv.extend(['--acceptance', acc_arg])
        con_arg = _json_arg_value(constraints, scratch_dir, 'start-constraints.json')
        if con_arg is not None:
            argv.extend(['--constraints', con_arg])
        chk_arg = _json_arg_value(
            check_results, scratch_dir, 'start-check-results.json'
        )
        if chk_arg is not None:
            argv.extend(['--check-results', chk_arg])
        pv_arg = _json_arg_value(
            prior_verdicts, scratch_dir, 'start-prior-verdicts.json'
        )
        if pv_arg is not None:
            argv.extend(['--prior-verdicts', pv_arg])
        if not reuse_prior_verdicts:
            argv.append('--no-reuse-prior-verdicts')
        for cmd in check or ():
            argv.extend(['--check', cmd])

    extra_flags = _check_flags(
        auto_checks=auto_checks,
        async_checks=async_checks,
        lenses=lenses,
        auto_lenses=auto_lenses,
    )
    if verify_regression:
        extra_flags.append('--verify-regression')
    if isolated_worktree:
        extra_flags.append('--isolated-worktree')
    return _append_missing_flags(argv, extra_flags)


def _parse_agent_result(raw_result: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw_result, dict):
        return dict(raw_result)
    if isinstance(raw_result, str):
        return _parse_json_output(raw_result)
    return None


def _normalize_reviewer_result(
    raw_result: Any,
    dispatch: Dict[str, Any],
    elapsed_seconds: float,
    result_path: str,
    result_before: FileFingerprint,
) -> Dict[str, Any]:
    parsed = _parse_agent_result(raw_result)
    if parsed is None:
        parsed = _read_json_written_since(result_path, result_before)
    if parsed is None:
        raise OrchestratorError(
            f'reviewer dispatch for group {dispatch.get("group")} returned non-JSON output'
        )
    parsed.setdefault('group', dispatch['group'])
    if not parsed.get('dispatch_seconds'):
        parsed['dispatch_seconds'] = round(max(0.0, elapsed_seconds), 4)
    return parsed


def _normalize_fix_worker_result(
    raw_result: Any,
    batch_id: str,
    elapsed_seconds: float,
) -> Dict[str, Any]:
    parsed = _parse_agent_result(raw_result)
    if parsed is None or _explicit_status(parsed) is None:
        return {
            'status': 'blocked',
            'blocker': f'unparseable worker result for batch {batch_id}',
        }
    parsed['status'] = _explicit_status(parsed)
    if not parsed.get('dispatch_seconds'):
        parsed['dispatch_seconds'] = round(max(0.0, elapsed_seconds), 4)
    return parsed


def _style_gate_fix_prompt(payload: Dict[str, Any], repo: str) -> str:
    gate_path = payload.get('gate_report_path') or payload.get('report_path') or ''
    diagnostics = payload.get('diagnostics') or []
    lines = [
        '# Style-gate fix dispatch',
        '',
        f'- Repository of record: `{repo}`',
        f'- Gate report: `{gate_path}`',
        '- Fix the lint/format diagnostics below and confirm edits on disk.',
        '',
        '## Diagnostics',
        '',
    ]
    for item in diagnostics:
        lines.append(
            f'- `{item.get("path", "")}` ({item.get("tool", "")}): {item.get("diagnostics", [])}'
        )
    return '\n'.join(lines) + '\n'


async def _dispatch_reviewer_wave(
    run_dir: str,
    round_num: int,
    dispatches: Sequence[Dict[str, Any]],
    wave_size: int,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    type_name: str,
    merge: bool = False,
    submit_result: bool = True,
) -> List[Dict[str, Any]]:
    size = max(1, int(wave_size or DEFAULT_WAVE_SIZE))
    collected: List[Dict[str, Any]] = []

    async def _run_one(item: Dict[str, Any]) -> Dict[str, Any]:
        group_id = item['group']
        prompt = _read_prompt_text(
            item.get('prompt_path'),
            f'Inspect group {group_id} in round {round_num}.',
        )
        profile = item.get('role_profile') or {}
        role_name = item.get('role') or profile.get('name') or 'reviewer'
        model = item.get('model') or profile.get('model')
        effort = item.get('effort') or profile.get('effort')
        result_file = item.get('result_path') or str(
            Path(run_dir) / f'round-{round_num}-{group_id}-result.json'
        )
        request = AgentRequest(
            role=role_name,
            prompt=prompt,
            schema=REVIEWER_RESULT_SCHEMA,
            title=f'{role_name} r{round_num} {group_id}',
            dispatch_mode=item.get('dispatch_mode', 'fresh'),
            resume_agent_id=item.get('resume_agent_id'),
            model=model,
            effort=effort,
            workspace='inherit',
            type_name=type_name,
            prompt_path=item.get('prompt_path'),
            prompt_sha256=item.get('prompt_sha256'),
            metadata={
                'round': round_num,
                'group': group_id,
                'result_path': result_file,
                'review_worktree': item.get('review_worktree'),
            },
        )
        result_before = _file_fingerprint(result_file)
        started = time.monotonic()
        raw = await _maybe_await(run_agent(request))
        elapsed = time.monotonic() - started
        return _normalize_reviewer_result(
            raw, item, elapsed, result_file, result_before
        )

    for start_idx in range(0, len(dispatches), size):
        wave = dispatches[start_idx : start_idx + size]
        wave_results = await _run_in_parallel(run_parallel, wave, _run_one)
        collected.extend(wave_results)
        if submit_result:
            wave_file = (
                Path(run_dir)
                / f'round-{round_num}-wave-{start_idx // size + 1}-results.json'
            )
            _write_json_file(wave_file, wave_results)
            result_args = ['result', '--run-dir', run_dir]
            if merge:
                result_args.append('--merge')
            result_args.extend(['--results', f'@{wave_file}'])
            await _run_script(FLOW_SCRIPT, result_args)
    return collected


def _active_verify_repo(run_dir: str, fallback_repo: str = '') -> str:
    state = _read_json_if_file(str(Path(run_dir) / 'flow-state.json'))
    if isinstance(state, dict):
        wt = state.get('review_worktree')
        if isinstance(wt, dict) and wt.get('active') and wt.get('path'):
            return str(wt['path'])
        if state.get('repo'):
            return str(state['repo'])
    return fallback_repo


def _render_verified_fix_prompt(
    round_num: int,
    batch: Dict[str, Any],
    repo: str,
) -> str:
    lines = [
        f'# Verified fix dispatch: round {round_num}, batch {batch["batch_id"]}',
        '',
        f'- Repository of record: `{repo}`',
        '- Fix the verified findings below and confirm edits on disk.',
        '',
        '## Findings',
        '',
    ]
    for finding in batch.get('findings') or ():
        fid = finding.get('id') or ''
        sev = finding.get('severity') or 'Minor'
        loc = f'{finding.get("file", "")}:{finding.get("line", "")}'
        lines.append(
            f'- `{fid}` [{sev}] `{loc}`: {finding.get("summary", "")} '
            f'(root_cause: {finding.get("root_cause", "unspecified")})'
        )
        if finding.get('snippet'):
            lines.extend(['```', str(finding['snippet']), '```'])
    return '\n'.join(lines) + '\n'


def _verified_fix_prompts(
    run_dir: str,
    round_num: int,
    findings: Sequence[Dict[str, Any]],
    repo: str,
    batch_prefix: str,
) -> List[Dict[str, Any]]:
    prompts: List[Dict[str, Any]] = []
    for batch in _partition_worker_batches(list(findings), repo_root=repo):
        batch_id = f'{batch_prefix}-{batch["batch_id"]}'
        prompt_path = Path(run_dir) / f'round-{round_num}-{batch_id}-prompt.md'
        prompt_path.write_text(
            _render_verified_fix_prompt(
                round_num, {**batch, 'batch_id': batch_id}, repo
            ),
            encoding='utf-8',
        )
        prompts.append(
            {
                'batch_id': batch_id,
                'files': batch['files'],
                'findings': batch['findings'],
                'prompt_path': str(prompt_path),
            }
        )
    return prompts


def _merge_dispositions(
    run_dir: str,
    retry_dispositions: Sequence[Dict[str, Any]],
    worker_dispositions: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    stored = _read_json_if_file(str(Path(run_dir) / 'dispositions.json'))
    known_ids = {
        item['id']
        for item in (stored or {}).get('findings') or ()
        if isinstance(item, dict) and item.get('id')
    }
    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    extra: List[Dict[str, Any]] = []
    for entry in (*retry_dispositions, *worker_dispositions):
        fid = entry.get('id')
        if not fid:
            extra.append(dict(entry))
            continue
        if known_ids and fid not in known_ids:
            continue
        if fid not in by_id:
            order.append(fid)
        by_id[fid] = dict(entry)
    return [by_id[fid] for fid in order] + extra


def _reconcile_retry_group(
    retry_res: Dict[str, Any],
    orig_items: Sequence[Dict[str, Any]],
    verify_repo: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    gid = retry_res.get('group') or ''
    orig_by_id = {item['id']: item for item in orig_items if item.get('id')}
    active_returned: List[Dict[str, Any]] = []
    for item in retry_res.get('findings') or ():
        disp = str(item.get('disposition') or '').strip().lower()
        if disp not in ('declined', 'withdrawn'):
            active_returned.append(dict(item))

    checked_returned = verify_findings(active_returned, verify_repo)
    remaining_unverified: List[Dict[str, Any]] = []
    confirmed: List[Dict[str, Any]] = []
    confirmed_orig_ids = set()

    for checked in checked_returned:
        if not checked.get('verified'):
            checked['group'] = gid
            remaining_unverified.append(checked)
            continue
        cid = checked.get('id')
        orig = orig_by_id.get(cid) if cid else None
        if orig is None and len(orig_items) == 1 and orig_items[0].get('id'):
            orig = orig_items[0]
            checked['id'] = orig['id']
        if orig is not None:
            if orig.get('id'):
                confirmed_orig_ids.add(orig['id'])
            checked.setdefault('severity', orig.get('severity', 'Minor'))
            checked.setdefault('root_cause', orig.get('root_cause'))
            checked.setdefault('standard', orig.get('standard'))
        confirmed.append(checked)

    declined = [
        {
            'id': orig['id'],
            'disposition': 'declined',
            'root_cause': orig.get('root_cause')
            or 'unverified finding withdrawn on retry',
        }
        for orig in orig_items
        if orig.get('id') and orig['id'] not in confirmed_orig_ids
    ]
    return remaining_unverified, confirmed, declined


async def _resolve_verification_retries(
    run_dir: str,
    round_num: int,
    ingest_out: Dict[str, Any],
    fallback_repo: str,
    wave_size: int,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    type_name: str,
    log: Optional[LogFn],
) -> Dict[str, Any]:
    unverified = list(ingest_out.get('unverified_findings') or [])
    retry_dispatches = list(ingest_out.get('verification_retry_dispatches') or [])
    if not unverified and not retry_dispatches:
        return {
            'blocked': False,
            'extra_worker_prompts': [],
            'retry_dispositions': [],
        }
    if not retry_dispatches:
        return {
            'blocked': True,
            'reason': 'unverified_findings',
            'unverified_findings': unverified,
        }

    _emit_log(
        log,
        f'Round {round_num} verification retry: checking {len(retry_dispatches)} group(s)',
    )
    retry_results = await _dispatch_reviewer_wave(
        run_dir,
        round_num,
        retry_dispatches,
        wave_size,
        run_agent,
        run_parallel,
        type_name,
        merge=True,
        submit_result=False,
    )

    verify_repo = _active_verify_repo(run_dir, fallback_repo)
    unverified_by_group: Dict[str, List[Dict[str, Any]]] = {}
    for item in unverified:
        unverified_by_group.setdefault(item.get('group') or '', []).append(item)

    retried_groups = {d.get('group') for d in retry_dispatches}
    remaining_unverified: List[Dict[str, Any]] = [
        item for item in unverified if item.get('group') not in retried_groups
    ]
    confirmed_findings: List[Dict[str, Any]] = []
    retry_dispositions: List[Dict[str, Any]] = []

    for retry_res in retry_results:
        gid = retry_res.get('group') or ''
        rem, conf, decl = _reconcile_retry_group(
            retry_res, unverified_by_group.get(gid) or (), verify_repo
        )
        remaining_unverified.extend(rem)
        confirmed_findings.extend(conf)
        retry_dispositions.extend(decl)

    if remaining_unverified:
        return {
            'blocked': True,
            'reason': 'unverified_findings',
            'unverified_findings': remaining_unverified,
        }

    return {
        'blocked': False,
        'extra_worker_prompts': _verified_fix_prompts(
            run_dir, round_num, confirmed_findings, verify_repo, 'verify'
        ),
        'retry_dispositions': retry_dispositions,
    }


async def _collect_checks_if_needed(
    run_dir: str,
    payload: Dict[str, Any],
    env_overrides: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    collected = list(
        payload.get('collected_checks') or payload.get('check_results') or []
    )
    failed = list(payload.get('failed_checks') or [])
    has_pending = bool(payload.get('pending_checks') or payload.get('async_checks'))
    if has_pending:
        _, check_out = await _run_script(
            FLOW_SCRIPT,
            ['collect-checks', '--run-dir', run_dir],
            env_overrides=env_overrides,
        )
        collected.extend(check_out.get('collected') or [])
        failed = list(check_out.get('failed_checks') or [])
    if not failed:
        failed = [c for c in collected if c.get('exit_status', 0) != 0]
    return collected, failed


async def _cleanup_worktree_safe(
    run_dir: Optional[str], log: Optional[LogFn] = None
) -> None:
    if not run_dir:
        return
    state = _read_json_if_file(str(Path(run_dir) / 'flow-state.json'))
    wt = (state or {}).get('review_worktree')
    if not (isinstance(wt, dict) and wt.get('active')):
        return
    try:
        await _run_script(
            FLOW_SCRIPT, ['cleanup', '--run-dir', run_dir], allow_error_codes=(2,)
        )
    except OrchestratorError as exc:
        _emit_log(log, f'Review worktree cleanup failed for {run_dir}: {exc}')


async def _dispatch_fix_batches(
    run_dir: str,
    round_num: int,
    ingest_out: Dict[str, Any],
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    max_parallel: int,
    type_name: str,
    worker_sessions: Dict[str, str],
) -> Dict[str, Any]:
    worker_prompts = list(ingest_out.get('worker_prompts') or [])
    if not worker_prompts:
        return {
            'blocked': False,
            'dispositions': [],
            'changed_files': [],
            'added_files': {},
            'worker_seconds': 0.0,
            'worker_tool_calls': 0,
            'results': [],
        }

    size = max(1, int(max_parallel or DEFAULT_WAVE_SIZE))
    batch_results: List[Dict[str, Any]] = []

    async def _run_batch(wp: Dict[str, Any]) -> Dict[str, Any]:
        batch_id = wp.get('batch_id') or 'b1'
        files = list(wp.get('files') or [])
        resume_id = wp.get('resume_agent_id')
        if not resume_id:
            for file_path in files:
                if file_path in worker_sessions:
                    resume_id = worker_sessions[file_path]
                    break
        dispatch_mode = wp.get('dispatch_mode') or ('resume' if resume_id else 'fresh')
        prompt = _read_prompt_text(
            wp.get('prompt_path'),
            f'Fix verified findings for batch {batch_id} ({", ".join(files)}).',
        )
        request = AgentRequest(
            role='worker',
            prompt=prompt,
            schema=FIX_WORKER_RESULT_SCHEMA,
            title=f'worker fix r{round_num} {batch_id}',
            dispatch_mode=dispatch_mode,
            resume_agent_id=resume_id if dispatch_mode == 'resume' else None,
            workspace='inherit',
            type_name=type_name,
            prompt_path=wp.get('prompt_path'),
            prompt_sha256=wp.get('prompt_sha256'),
            metadata={
                'round': round_num,
                'batch_id': batch_id,
                'files': files,
            },
        )
        started = time.monotonic()
        raw = await _maybe_await(run_agent(request))
        elapsed = time.monotonic() - started
        normalized = _normalize_fix_worker_result(raw, batch_id, elapsed)
        agent_id = normalized.get('agent_id') or normalized.get('session_id')
        if isinstance(agent_id, str) and agent_id.strip():
            for file_path in files:
                worker_sessions[file_path] = agent_id.strip()
        return normalized

    for idx in range(0, len(worker_prompts), size):
        wave = worker_prompts[idx : idx + size]
        wave_out = await _run_in_parallel(run_parallel, wave, _run_batch)
        batch_results.extend(wave_out)

    for res in batch_results:
        if res.get('status') == 'blocked':
            return {
                'blocked': True,
                'blocker': res.get('blocker') or 'fix worker blocked',
                'results': batch_results,
            }

    all_dispositions: List[Dict[str, Any]] = []
    changed_files: List[str] = []
    seen_changed = set()
    added_files: Dict[str, str] = {}
    total_seconds = 0.0
    total_tool_calls = 0

    for res in batch_results:
        all_dispositions.extend(res.get('dispositions') or [])
        for path in res.get('changed_files') or ():
            if path not in seen_changed:
                seen_changed.add(path)
                changed_files.append(path)
        raw_added = res.get('added_files')
        if isinstance(raw_added, dict):
            for path, reason in raw_added.items():
                added_files[path] = reason or 'added during fix'
        elif isinstance(raw_added, list):
            for path in raw_added:
                added_files[path] = 'added during fix'
        total_seconds += float(res.get('dispatch_seconds') or 0.0)
        if res.get('tool_calls') is not None:
            total_tool_calls += int(res['tool_calls'])

    return {
        'blocked': False,
        'dispositions': all_dispositions,
        'changed_files': changed_files,
        'added_files': added_files,
        'worker_seconds': round(total_seconds, 4),
        'worker_tool_calls': total_tool_calls,
        'results': batch_results,
    }


async def _fix_round(
    run_dir: str,
    round_num: int,
    ingest_out: Dict[str, Any],
    *,
    fallback_repo: str,
    wave_size: int,
    max_parallel: int,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    type_name: str,
    worker_sessions: Dict[str, str],
    record_flags: Sequence[str],
    log: Optional[LogFn],
) -> Dict[str, Any]:
    retry_outcome = await _resolve_verification_retries(
        run_dir,
        round_num,
        ingest_out,
        fallback_repo,
        wave_size,
        run_agent,
        run_parallel,
        type_name,
        log,
    )
    if retry_outcome['blocked']:
        return {
            'blocked': True,
            'reason': retry_outcome['reason'],
            'blocker': 'unverified findings remain after verification retry',
            'unverified_findings': retry_outcome.get('unverified_findings') or [],
        }

    fix_ingest_out = {
        **ingest_out,
        'worker_prompts': [
            *(ingest_out.get('worker_prompts') or []),
            *retry_outcome['extra_worker_prompts'],
        ],
    }
    fix_summary = await _dispatch_fix_batches(
        run_dir,
        round_num,
        fix_ingest_out,
        run_agent,
        run_parallel,
        max_parallel,
        type_name,
        worker_sessions,
    )
    if fix_summary['blocked']:
        return {
            'blocked': True,
            'reason': 'worker_blocked',
            'blocker': fix_summary['blocker'],
            'fix_summary': fix_summary,
        }

    merged_dispositions = _merge_dispositions(
        run_dir, retry_outcome['retry_dispositions'], fix_summary['dispositions']
    )
    rec_args = _build_record_fixes_args(
        run_dir,
        round_num,
        {**fix_summary, 'dispositions': merged_dispositions},
        record_flags,
    )
    rec_rc, rec_out = await _run_script(FLOW_SCRIPT, rec_args, allow_error_codes=(2,))
    if rec_rc != 0:
        err_text = str(rec_out.get('error') or '')
        if 'pass_budget_exhausted' not in err_text:
            raise OrchestratorError(
                f'flow.py record-fixes failed: {err_text}',
                returncode=rec_rc,
                payload=rec_out,
            )
        return {
            'blocked': True,
            'reason': 'pass_budget_exhausted',
            'error': err_text,
            'fix_summary': fix_summary,
        }
    return {'blocked': False, 'fix_summary': fix_summary, 'record_output': rec_out}


async def run_wrapup_loop(
    repo: str,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn] = None,
    *,
    harness: str = 'antigravity',
    run_dir: Optional[str] = None,
    scope: Optional[Sequence[str]] = None,
    scope_from: Optional[str] = None,
    baseline: Optional[str] = None,
    current_baseline: Optional[str] = None,
    mode: Optional[str] = None,
    gate: bool = False,
    no_commit: bool = False,
    acceptance: Any = None,
    constraints: Any = None,
    provider: Optional[str] = None,
    check_results: Any = None,
    prior_verdicts: Any = None,
    reuse_prior_verdicts: bool = True,
    check: Optional[Sequence[str]] = None,
    auto_checks: bool = True,
    async_checks: bool = True,
    verify_regression: bool = False,
    isolated_worktree: bool = False,
    lenses: bool = False,
    auto_lenses: bool = False,
    wave_size: Optional[int] = None,
    max_parallel: int = 5,
    type_name: str = 'self',
    style_gate_report: Optional[str] = None,
    base_start_argv: Optional[Sequence[str]] = None,
    stop_before_fixes: bool = False,
    on_gate_approval: Optional[Callable[[Dict[str, Any]], Any]] = None,
    worker_sessions: Optional[Dict[str, str]] = None,
    phase: Optional[PhaseFn] = None,
    log: Optional[LogFn] = None,
) -> Dict[str, Any]:
    """Drive `flow.py` wrap-up rounds to readiness, blocker, or pass exhaustion."""

    sessions = dict(worker_sessions or {})
    with tempfile.TemporaryDirectory(prefix='wrapup-orch-') as scratch_tmp:
        scratch_dir = Path(scratch_tmp)
        start_argv = _build_flow_start_argv(
            repo,
            harness,
            scratch_dir,
            run_dir=run_dir,
            scope=scope,
            scope_from=scope_from,
            baseline=baseline,
            current_baseline=current_baseline,
            mode=mode,
            gate=gate,
            no_commit=no_commit,
            acceptance=acceptance,
            constraints=constraints,
            provider=provider,
            check_results=check_results,
            prior_verdicts=prior_verdicts,
            reuse_prior_verdicts=reuse_prior_verdicts,
            check=check,
            auto_checks=auto_checks,
            async_checks=async_checks,
            verify_regression=verify_regression,
            isolated_worktree=isolated_worktree,
            lenses=lenses,
            auto_lenses=auto_lenses,
            base_start_argv=base_start_argv,
        )
        effective_run_dir = run_dir or _extract_flag_value(start_argv, '--run-dir')
        if (
            style_gate_report
            and effective_run_dir
            and Path(style_gate_report).is_file()
        ):
            target_dir = Path(effective_run_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(style_gate_report, target_dir / 'style-gate.json')

        _emit_phase(phase, 'Wrap-up start')
        rc, payload, stdout, stderr = await _run_cli(start_argv)
        if rc != 0 or not isinstance(payload, dict):
            raise OrchestratorError(
                _format_cli_error('flow.py start', rc, payload, stdout, stderr),
                returncode=rc,
                payload=payload,
            )

        active_run_dir = payload.get('run_dir') or effective_run_dir
        if not active_run_dir:
            raise OrchestratorError('flow.py start did not return run_dir')

        rounds_history: List[Dict[str, Any]] = []
        style_gate_attempts = 0
        keep_worktree = False
        check_flags = _check_flags(
            check,
            auto_checks=auto_checks,
            async_checks=async_checks,
            lenses=lenses,
            auto_lenses=auto_lenses,
        )

        async def _prepare_round(round_kind: Optional[str] = None) -> Dict[str, Any]:
            args = ['prepare-round', '--run-dir', active_run_dir]
            if round_kind:
                args.extend(['--round-kind', round_kind])
            args.extend(check_flags)
            if verify_regression:
                args.append('--verify-regression')
            _, out = await _run_script(FLOW_SCRIPT, args)
            return out

        def _blocked(reason: str, **details: Any) -> Dict[str, Any]:
            return {
                'status': 'blocked',
                'reason': reason,
                'run_dir': active_run_dir,
                **details,
                'rounds': rounds_history,
            }

        async def _fix_and_record(
            round_num: int, fix_input: Dict[str, Any], wave: int
        ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
            outcome = await _fix_round(
                active_run_dir,
                round_num,
                fix_input,
                fallback_repo=repo,
                wave_size=wave,
                max_parallel=max_parallel,
                run_agent=run_agent,
                run_parallel=run_parallel,
                type_name=type_name,
                worker_sessions=sessions,
                record_flags=['--prepare-next', *check_flags],
                log=log,
            )
            if not outcome['blocked']:
                return outcome['record_output'], None
            details = {
                key: outcome[key]
                for key in ('blocker', 'unverified_findings', 'error')
                if key in outcome
            }
            return None, _blocked(outcome['reason'], payload=fix_input, **details)

        try:
            while True:
                action = payload.get('action')
                next_action = payload.get('next_action')

                if next_action == 'checks' and action is None:
                    if auto_checks or check:
                        payload = await _prepare_round()
                        continue
                    _emit_log(log, 'Wrap-up skipped review via cached prior_verdicts')
                    return {
                        'status': 'ready',
                        'run_dir': active_run_dir,
                        'prior_verified_paths': payload.get('prior_verified_paths')
                        or [],
                        'check_results': payload.get('check_results') or [],
                        'rounds': rounds_history,
                    }

                if action == 'fix_style_gate':
                    if (
                        payload.get('deadline_exceeded')
                        or style_gate_attempts >= MAX_STYLE_GATE_RETRIES
                    ):
                        return _blocked('fix_style_gate', payload=payload)
                    style_gate_attempts += 1
                    _emit_phase(phase, f'Wrap-up style-gate fix {style_gate_attempts}')
                    fix_res = await _maybe_await(
                        run_agent(
                            AgentRequest(
                                role='worker',
                                prompt=_style_gate_fix_prompt(payload, repo),
                                schema=STYLE_GATE_FIX_SCHEMA,
                                title=f'worker style-gate fix {style_gate_attempts}',
                                workspace='inherit',
                                type_name=type_name,
                            )
                        )
                    )
                    if isinstance(fix_res, dict) and fix_res.get('status') == 'blocked':
                        return _blocked(
                            'worker_blocked',
                            blocker=fix_res.get('blocker') or 'style-gate fix blocked',
                        )
                    payload = await _prepare_round(payload.get('round_kind'))
                    continue

                if action == 'fix_failed_checks':
                    return _blocked(
                        'failed_checks',
                        failed_checks=payload.get('failed_checks') or [],
                        check_results=payload.get('collected_checks') or [],
                    )

                if action == 'checks_and_ready':
                    collected, failed = await _collect_checks_if_needed(
                        active_run_dir, payload
                    )
                    if failed:
                        return _blocked(
                            'failed_checks',
                            failed_checks=failed,
                            check_results=collected,
                        )
                    _emit_log(log, f'Wrap-up ready ({active_run_dir})')
                    ready = {
                        'status': 'ready',
                        'run_dir': active_run_dir,
                        'verified_verdicts_path': payload.get('verified_verdicts_path'),
                        'check_results': collected,
                        'prior_verified_paths': payload.get('prior_verified_paths')
                        or [],
                        'rounds': rounds_history,
                    }
                    if payload.get('verification_skipped') is not None:
                        ready['verification_skipped'] = payload['verification_skipped']
                    return ready

                if isinstance(action, str) and action.startswith('stop_'):
                    return _blocked(action, payload=payload)

                if action != 'dispatch':
                    raise OrchestratorError(
                        f'unexpected flow.py action: {action!r}',
                        payload=payload,
                    )

                round_num = int(payload['round'])
                round_kind = payload.get('round_kind') or 'initial-correctness'
                _emit_phase(phase, f'Wrap-up round {round_num} ({round_kind})')
                _emit_log(
                    log,
                    f'Dispatching round {round_num} ({round_kind}, groups={len(payload.get("dispatches") or [])})',
                )
                eff_wave_size = (
                    wave_size or payload.get('wave_size') or DEFAULT_WAVE_SIZE
                )
                await _dispatch_reviewer_wave(
                    active_run_dir,
                    round_num,
                    payload.get('dispatches') or [],
                    eff_wave_size,
                    run_agent,
                    run_parallel,
                    type_name,
                )

                _, ingest_out = await _run_script(
                    FLOW_SCRIPT, ['ingest-round', '--run-dir', active_run_dir]
                )
                while ingest_out.get('action') in (
                    'retry_coverage',
                    'retry_acceptance',
                ):
                    retry_action = ingest_out['action']
                    retry_dispatches = ingest_out.get('retry_dispatches') or []
                    _emit_log(
                        log,
                        f'Round {round_num} {retry_action}: retrying {len(retry_dispatches)} group(s)',
                    )
                    await _dispatch_reviewer_wave(
                        active_run_dir,
                        round_num,
                        retry_dispatches,
                        eff_wave_size,
                        run_agent,
                        run_parallel,
                        type_name,
                        merge=retry_action == 'retry_acceptance',
                    )
                    _, ingest_out = await _run_script(
                        FLOW_SCRIPT, ['ingest-round', '--run-dir', active_run_dir]
                    )

                ingest_action = ingest_out.get('action')
                rounds_history.append(
                    {
                        'round': round_num,
                        'round_kind': round_kind,
                        'action': ingest_action,
                    }
                )

                if ingest_action == 'checks_and_ready':
                    payload = ingest_out
                    continue

                if ingest_action == 'mutation_detected' or (
                    isinstance(ingest_action, str) and ingest_action.startswith('stop_')
                ):
                    return _blocked(ingest_action, payload=ingest_out)

                if ingest_action == 'ask_gate_approval':
                    approved = False
                    if on_gate_approval is not None:
                        approved = bool(
                            await _maybe_await(on_gate_approval(ingest_out))
                        )
                    if not approved:
                        keep_worktree = True
                        return _blocked('ask_gate_approval', payload=ingest_out)
                    _, approved_out = await _run_script(
                        FLOW_SCRIPT, ['approve-gate', '--run-dir', active_run_dir]
                    )
                    if approved_out.get('action') not in ('fix', 'fix_terminal'):
                        payload = await _prepare_round()
                        continue
                    _emit_phase(phase, f'Wrap-up approved fixes round {round_num}')
                    next_payload, blocked = await _fix_and_record(
                        round_num, approved_out, eff_wave_size
                    )
                    if blocked is not None:
                        return blocked
                    payload = next_payload
                    continue

                if ingest_action not in ('fix', 'fix_terminal'):
                    raise OrchestratorError(
                        f'unexpected ingest-round action: {ingest_action!r}',
                        payload=ingest_out,
                    )

                if stop_before_fixes:
                    return {
                        'status': 'findings_found',
                        'run_dir': active_run_dir,
                        'ingest_output': ingest_out,
                        'rounds': rounds_history,
                    }

                _emit_phase(phase, f'Wrap-up fixes round {round_num}')
                next_payload, blocked = await _fix_and_record(
                    round_num, ingest_out, eff_wave_size
                )
                if blocked is not None:
                    return blocked
                payload = next_payload
        finally:
            if not keep_worktree and not stop_before_fixes:
                await _cleanup_worktree_safe(active_run_dir, log)


def _normalize_step_handback(
    raw_result: Any,
    step_id: Any,
    handback_path: Path,
    handback_before: FileFingerprint,
    elapsed_seconds: float,
) -> Tuple[bool, Dict[str, Any]]:
    merged = dict(_read_json_written_since(str(handback_path), handback_before) or {})
    merged.update(_parse_agent_result(raw_result) or {})
    status = _explicit_status(merged)
    if status is None:
        return True, {
            'status': 'blocked',
            'blocker': f'unparseable worker result for step {step_id}',
        }
    if status == 'blocked':
        return True, merged
    merged['status'] = status
    merged.setdefault('handback', f'Completed step {step_id}')
    merged.setdefault('checks', [])
    if not merged.get('dispatch_seconds'):
        merged['dispatch_seconds'] = round(max(0.0, elapsed_seconds), 4)
    _write_json_file(handback_path, merged)
    return False, merged


async def _run_streaming_review_task(
    argv: Sequence[str],
    repo: str,
    harness: str,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    type_name: str,
    phase: Optional[PhaseFn],
    log: Optional[LogFn],
    semaphore: Optional[asyncio.Semaphore] = None,
) -> Dict[str, Any]:
    effective_argv = _append_missing_flags(list(argv), ('--isolated-worktree',))
    stream_run_dir = _extract_flag_value(effective_argv, '--run-dir')

    async def _run() -> Dict[str, Any]:
        return await run_wrapup_loop(
            repo,
            run_agent,
            run_parallel,
            harness=harness,
            run_dir=stream_run_dir,
            no_commit=True,
            mode='fast',
            auto_checks=False,
            async_checks=False,
            isolated_worktree=True,
            base_start_argv=effective_argv,
            stop_before_fixes=True,
            type_name=type_name,
            phase=phase,
            log=log,
        )

    try:
        if semaphore is not None:
            async with semaphore:
                return await _run()
        return await _run()
    except asyncio.CancelledError:
        await _cleanup_worktree_safe(stream_run_dir, log)
        raise


async def _resolve_streaming_reviews(
    tasks: List[Tuple[str, Optional[str], 'asyncio.Task[Dict[str, Any]]']],
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn],
    max_parallel: int,
    type_name: str,
    worker_sessions: Dict[str, str],
    fix_streaming_findings: bool,
    log: Optional[LogFn],
) -> List[Dict[str, Any]]:
    outcomes: List[Dict[str, Any]] = []
    for label, stream_run_dir, task in tasks:
        try:
            outcome = await task
        except asyncio.CancelledError:
            await _cleanup_worktree_safe(stream_run_dir, log)
            raise
        except Exception as exc:
            await _cleanup_worktree_safe(stream_run_dir, log)
            _emit_log(log, f'Streaming review {label} failed: {exc}')
            outcomes.append(
                {
                    'label': label,
                    'run_dir': stream_run_dir,
                    'status': 'error',
                    'error': str(exc),
                }
            )
            continue

        entry: Dict[str, Any] = {'label': label, **outcome}
        s_run_dir = outcome.get('run_dir') or stream_run_dir
        status = outcome.get('status')
        if status not in ('ready', 'findings_found'):
            _emit_log(
                log,
                f'Streaming review {label} ended {status} ({outcome.get("reason")}); final wrap-up reviews the full scope',
            )
        elif status == 'findings_found' and not fix_streaming_findings:
            _emit_log(
                log,
                f'Streaming review {label} findings left unfixed; final wrap-up reviews the full scope',
            )
        elif status == 'findings_found':
            ingest_out = outcome.get('ingest_output') or {}
            fixed = await _fix_round(
                s_run_dir,
                int(ingest_out.get('round') or 1),
                ingest_out,
                fallback_repo='',
                wave_size=max_parallel,
                max_parallel=max_parallel,
                run_agent=run_agent,
                run_parallel=run_parallel,
                type_name=type_name,
                worker_sessions=worker_sessions,
                record_flags=(),
                log=log,
            )
            if fixed['blocked']:
                entry['fix_summary'] = {
                    'blocked': True,
                    'blocker': fixed.get('blocker') or fixed['reason'],
                    'unverified_findings': fixed.get('unverified_findings') or [],
                }
            else:
                entry['fix_summary'] = fixed['fix_summary']
                _emit_log(log, f'Streaming review {label} findings fixed and recorded')
        await _cleanup_worktree_safe(s_run_dir, log)
        outcomes.append(entry)
    return outcomes


async def run_plan_do_loop(
    plan: str,
    state_root: str,
    run_agent: RunAgentFn,
    run_parallel: Optional[RunParallelFn] = None,
    *,
    run_dir: Optional[str] = None,
    repo: Optional[str] = None,
    harness: str = 'antigravity',
    provider: Optional[str] = None,
    max_parallel: int = 5,
    no_commit: bool = False,
    mode: Optional[str] = None,
    verify_regression: bool = False,
    isolated_worktree: bool = False,
    streaming_review: bool = True,
    fix_streaming_findings: bool = True,
    type_name: str = 'self',
    phase: Optional[PhaseFn] = None,
    log: Optional[LogFn] = None,
) -> Dict[str, Any]:
    """Execute ready plan steps in parallel waves, stream reviews, and run wrap-up."""

    run_dir_path = Path(run_dir or tempfile.mkdtemp(prefix='plan-do-orch-')).resolve()
    run_dir_path.mkdir(parents=True, exist_ok=True)
    active_run_dir = str(run_dir_path)

    finish_lock = asyncio.Lock()
    streaming_lock = asyncio.Lock()
    streaming_limit = max(
        1,
        min(
            int(max_parallel if max_parallel is not None else DEFAULT_WAVE_SIZE),
            DEFAULT_WAVE_SIZE,
        ),
    )
    streaming_semaphore = asyncio.Semaphore(streaming_limit)
    streaming_tasks: List[
        Tuple[str, Optional[str], 'asyncio.Task[Dict[str, Any]]']
    ] = []
    worker_sessions: Dict[str, str] = {}
    step_outcomes: List[Dict[str, Any]] = []
    wave_num = 0
    resolved_repo = repo or str(Path(plan).resolve().parent)

    try:
        while True:
            next_args = [
                'next',
                '--plan',
                plan,
                '--state-root',
                state_root,
                '--run-dir',
                active_run_dir,
                '--harness',
                harness,
                '--max-parallel',
                str(max_parallel),
            ]
            if repo:
                next_args.extend(['--repo', repo])
            if provider:
                next_args.extend(['--provider', provider])

            _, next_out = await _run_script(PLAN_STEP_SCRIPT, next_args)
            if next_out.get('all_done') or next_out.get('status') == 'done':
                break

            started = list(next_out.get('started') or [])
            if not started:
                return {
                    'status': 'blocked',
                    'reason': 'steps_blocked',
                    'run_dir': active_run_dir,
                    'blocked': next_out.get('blocked') or [],
                    'running': next_out.get('running') or [],
                    'steps': step_outcomes,
                }

            wave_num += 1
            _emit_phase(phase, f'Plan wave {wave_num}')
            _emit_log(
                log,
                f'Wave {wave_num}: dispatching {len(started)} step(s) {[s.get("step_id") for s in started]}',
            )

            async def _execute_step(entry: Dict[str, Any]) -> Dict[str, Any]:
                step_id = entry['step_id']
                prompt = _read_prompt_text(
                    entry.get('prompt_path'),
                    f'Execute plan step {step_id}: {entry.get("title", "")}',
                )
                profile = entry.get('role_profile') or {}
                handback_path = run_dir_path / f'step-{step_id}-handback.json'
                request = AgentRequest(
                    role='worker',
                    prompt=prompt,
                    schema=STEP_WORKER_RESULT_SCHEMA,
                    title=f'step {step_id}: {entry.get("title", "")}',
                    dispatch_mode=entry.get('dispatch_mode', 'fresh'),
                    resume_agent_id=entry.get('resume_agent_id'),
                    model=profile.get('model'),
                    effort=profile.get('effort'),
                    workspace='inherit',
                    type_name=type_name,
                    prompt_path=entry.get('prompt_path'),
                    prompt_sha256=entry.get('prompt_sha256'),
                    metadata={
                        'step_id': step_id,
                        'owned_paths': entry.get('owned_paths') or [],
                        'handback_path': str(handback_path),
                    },
                )
                handback_before = _file_fingerprint(str(handback_path))
                started_at = time.monotonic()
                raw_res = await _maybe_await(run_agent(request))
                elapsed = time.monotonic() - started_at

                is_blocked, handback = _normalize_step_handback(
                    raw_res, step_id, handback_path, handback_before, elapsed
                )
                if is_blocked:
                    return {
                        'status': 'blocked',
                        'reason': 'worker_blocked',
                        'step_id': step_id,
                        'blocker': handback.get('blocker') or 'step worker blocked',
                    }

                agent_id = handback.get('agent_id') or handback.get('session_id')
                if isinstance(agent_id, str) and agent_id.strip():
                    clean_agent_id = agent_id.strip()
                    worker_sessions[str(step_id)] = clean_agent_id
                    for path in handback.get('changed_files') or ():
                        worker_sessions[path] = clean_agent_id

                style_attempts = 0
                while True:
                    finish_args = [
                        'finish',
                        '--plan',
                        plan,
                        '--state-root',
                        state_root,
                        '--run-dir',
                        active_run_dir,
                        '--step',
                        str(step_id),
                        '--handback',
                        f'@{handback_path}',
                        '--harness',
                        harness,
                    ]
                    if repo:
                        finish_args.extend(['--repo', repo])
                    if verify_regression:
                        finish_args.append('--verify-regression')

                    async with finish_lock:
                        fin_rc, fin_out = await _run_script(
                            PLAN_STEP_SCRIPT, finish_args, allow_error_codes=(1,)
                        )

                    if fin_rc != 0:
                        return {
                            'status': 'blocked',
                            'reason': fin_out.get('status') or 'finish_failed',
                            'step_id': step_id,
                            'blocker': (fin_out.get('error') or {}).get('message')
                            or fin_out.get('blocker'),
                            'payload': fin_out,
                        }

                    if fin_out.get('status') == 'style_gate_failed':
                        if (
                            fin_out.get('deadline_exceeded')
                            or style_attempts >= MAX_STYLE_GATE_RETRIES
                        ):
                            return {
                                'status': 'blocked',
                                'reason': 'style_gate_failed',
                                'step_id': step_id,
                                'payload': fin_out,
                            }
                        style_attempts += 1
                        fix_req = AgentRequest(
                            role='worker',
                            prompt=_style_gate_fix_prompt(fin_out, resolved_repo),
                            schema=STYLE_GATE_FIX_SCHEMA,
                            title=f'step {step_id} style-gate fix {style_attempts}',
                            dispatch_mode='resume' if agent_id else 'fresh',
                            resume_agent_id=agent_id
                            if isinstance(agent_id, str)
                            else None,
                            workspace='inherit',
                            type_name=type_name,
                            metadata={'step_id': step_id},
                        )
                        fix_res = await _maybe_await(run_agent(fix_req))
                        if (
                            isinstance(fix_res, dict)
                            and fix_res.get('status') == 'blocked'
                        ):
                            return {
                                'status': 'blocked',
                                'reason': 'worker_blocked',
                                'step_id': step_id,
                                'blocker': fix_res.get('blocker')
                                or 'style-gate fix blocked',
                            }
                        continue

                    break

                stream_argv = fin_out.get('streaming_review_argv')
                if streaming_review and stream_argv:
                    stream_argv = _append_missing_flags(
                        list(stream_argv), ('--isolated-worktree',)
                    )
                    stream_run_dir = _extract_flag_value(stream_argv, '--run-dir')
                    stream_repo = (
                        _extract_flag_value(stream_argv, '--repo') or resolved_repo
                    )
                    async with streaming_lock:
                        task = asyncio.create_task(
                            _run_streaming_review_task(
                                stream_argv,
                                stream_repo,
                                harness,
                                run_agent,
                                run_parallel,
                                type_name,
                                phase,
                                log,
                                semaphore=streaming_semaphore,
                            )
                        )
                        streaming_tasks.append(
                            (f'step-{step_id}', stream_run_dir, task)
                        )

                return {
                    'status': 'done',
                    'step_id': step_id,
                    'dispatch_mode': entry.get('dispatch_mode', 'fresh'),
                    'resume_agent_id': entry.get('resume_agent_id'),
                    'agent_id': agent_id,
                    'finish': fin_out,
                }

            wave_results = await _run_in_parallel(run_parallel, started, _execute_step)
            step_outcomes.extend(wave_results)
            for item in wave_results:
                if item.get('status') != 'done':
                    return {
                        'status': 'blocked',
                        'reason': item.get('reason') or 'step_blocked',
                        'step_id': item.get('step_id'),
                        'blocker': item.get('blocker'),
                        'payload': item.get('payload'),
                        'run_dir': active_run_dir,
                        'steps': step_outcomes,
                    }

        streaming_results: List[Dict[str, Any]] = []
        if streaming_tasks:
            _emit_phase(phase, 'Streaming review drain')
            streaming_results = await _resolve_streaming_reviews(
                streaming_tasks,
                run_agent,
                run_parallel,
                max_parallel,
                type_name,
                worker_sessions,
                fix_streaming_findings,
                log,
            )
            streaming_tasks.clear()
        streaming_errors = [
            sr
            for sr in streaming_results
            if sr.get('status') not in ('ready', 'findings_found')
        ]
        for sr in streaming_results:
            fix_sum = sr.get('fix_summary') or {}
            if fix_sum.get('blocked'):
                return {
                    'status': 'blocked',
                    'reason': 'streaming_fix_blocked',
                    'run_dir': active_run_dir,
                    'blocker': fix_sum.get('blocker'),
                    'steps': step_outcomes,
                    'streaming_reviews': streaming_results,
                    'streaming_errors': streaming_errors,
                }

        _emit_phase(phase, 'Wrap-up prep')
        prep_args = [
            'wrapup-prep',
            '--plan',
            plan,
            '--state-root',
            state_root,
            '--run-dir',
            active_run_dir,
            '--harness',
            harness,
        ]
        if repo:
            prep_args.extend(['--repo', repo])
        if no_commit:
            prep_args.append('--no-commit')
        if mode:
            prep_args.extend(['--mode', mode])

        _, prep_out = await _run_script(PLAN_STEP_SCRIPT, prep_args)
        flow_start_argv = prep_out.get('flow_start_argv') or []
        wrapup_repo = _extract_flag_value(flow_start_argv, '--repo') or resolved_repo
        wrapup_run_dir = _extract_flag_value(flow_start_argv, '--run-dir') or str(
            run_dir_path / 'wrapup'
        )
        wrapup_outcome = await run_wrapup_loop(
            wrapup_repo,
            run_agent,
            run_parallel,
            harness=harness,
            run_dir=wrapup_run_dir,
            mode=mode,
            no_commit=no_commit,
            verify_regression=verify_regression,
            isolated_worktree=isolated_worktree,
            max_parallel=max_parallel,
            type_name=type_name,
            style_gate_report=prep_out.get('style_gate_report'),
            base_start_argv=flow_start_argv,
            phase=phase,
            log=log,
        )
        return {
            'status': wrapup_outcome['status'],
            'reason': wrapup_outcome.get('reason'),
            'run_dir': active_run_dir,
            'steps': step_outcomes,
            'streaming_reviews': streaming_results,
            'streaming_errors': streaming_errors,
            'wrapup': wrapup_outcome,
        }
    finally:
        if streaming_tasks:
            for _label, _stream_dir, task in streaming_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for _label, _dir, task in streaming_tasks),
                return_exceptions=True,
            )
            for _label, stream_dir, _task in streaming_tasks:
                await _cleanup_worktree_safe(stream_dir, log)
