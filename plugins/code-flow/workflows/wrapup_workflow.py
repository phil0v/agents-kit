"""Dynamic run_workflow entrypoint for code-flow wrap-up."""

from pathlib import Path
import sys
from typing import Any, Dict

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = str(PACKAGE_ROOT / 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from _flow.orchestrator import bind_workflow, finish_workflow, run_wrapup_loop  # noqa: E402


async def _main(workflow_globals: Dict[str, Any]) -> Dict[str, Any]:
    ctx = bind_workflow(workflow_globals)
    args = ctx.args
    outcome = await run_wrapup_loop(
        ctx.repo,
        ctx.run_agent,
        ctx.run_parallel,
        harness=args.get('harness', 'antigravity'),
        run_dir=args.get('run_dir'),
        scope=args.get('scope'),
        scope_from=args.get('scope_from'),
        baseline=args.get('baseline'),
        current_baseline=args.get('current_baseline'),
        mode=args.get('mode'),
        gate=bool(args.get('gate', False)),
        no_commit=bool(args.get('no_commit', False)),
        acceptance=args.get('acceptance'),
        constraints=args.get('constraints'),
        provider=args.get('provider'),
        check_results=args.get('check_results'),
        prior_verdicts=args.get('prior_verdicts'),
        reuse_prior_verdicts=bool(args.get('reuse_prior_verdicts', True)),
        check=args.get('check'),
        auto_checks=bool(args.get('auto_checks', True)),
        async_checks=bool(args.get('async_checks', True)),
        verify_regression=bool(args.get('verify_regression', False)),
        isolated_worktree=bool(args.get('isolated_worktree', False)),
        lenses=bool(args.get('lenses', False)),
        auto_lenses=bool(args.get('auto_lenses', False)),
        wave_size=args.get('wave_size'),
        max_parallel=int(args.get('max_parallel', 5)),
        type_name=ctx.type_name,
        phase=ctx.phase,
        log=ctx.log,
    )
    return finish_workflow('Wrap-up', outcome, ctx.log)


result = await _main(globals())  # noqa: F704  # run_workflow executes top-level await
