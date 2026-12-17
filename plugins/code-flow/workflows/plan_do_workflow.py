"""Dynamic run_workflow entrypoint for code-flow plan-do."""

from pathlib import Path
import sys
from typing import Any, Dict

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = str(PACKAGE_ROOT / 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from _flow.orchestrator import bind_workflow, finish_workflow, run_plan_do_loop  # noqa: E402


async def _main(workflow_globals: Dict[str, Any]) -> Dict[str, Any]:
    ctx = bind_workflow(workflow_globals)
    args = ctx.args
    plan = args.get('plan')
    state_root = args.get('state_root')
    if not isinstance(plan, str) or not plan.strip():
        raise ValueError('plan_do_workflow requires args["plan"]')
    if not isinstance(state_root, str) or not state_root.strip():
        raise ValueError('plan_do_workflow requires args["state_root"]')
    outcome = await run_plan_do_loop(
        plan,
        state_root,
        ctx.run_agent,
        ctx.run_parallel,
        run_dir=args.get('run_dir'),
        repo=ctx.repo,
        harness=args.get('harness', 'antigravity'),
        provider=args.get('provider'),
        max_parallel=int(args.get('max_parallel', 5)),
        no_commit=bool(args.get('no_commit', False)),
        mode=args.get('mode'),
        verify_regression=bool(args.get('verify_regression', False)),
        isolated_worktree=bool(args.get('isolated_worktree', False)),
        streaming_review=bool(args.get('streaming_review', True)),
        fix_streaming_findings=bool(args.get('fix_streaming_findings', True)),
        type_name=ctx.type_name,
        phase=ctx.phase,
        log=ctx.log,
    )
    return finish_workflow('Plan-do', outcome, ctx.log)


result = await _main(globals())  # noqa: F704  # run_workflow executes top-level await
