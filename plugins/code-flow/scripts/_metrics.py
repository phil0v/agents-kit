import importlib.util
import os
from pathlib import Path
import sys
import time


def version_key(path):
    parts = path.parents[1].name.split('.')
    if not all(part.isdigit() for part in parts):
        return ()
    return tuple(int(part) for part in parts)


def cache_recorder(anchor_file=None):
    anchor = Path(anchor_file or __file__).resolve()
    candidates = anchor.parents[3].glob('usage-metrics/*/scripts/metrics.py')
    return max(candidates, key=version_key, default=None)


def recorder_module(anchor_file=None):
    anchor = Path(anchor_file or __file__).resolve()
    explicit = os.environ.get('AGENTS_METRICS_MODULE')
    if explicit:
        source = Path(explicit).expanduser()
        if not source.is_file():
            return None
    else:
        source = anchor.parents[2] / 'usage-metrics' / 'scripts' / 'metrics.py'
        if not source.is_file():
            source = cache_recorder(anchor)
            if source is None:
                home = Path(
                    os.environ.get('AGENTS_HOME') or str(Path.home() / '.agents')
                )
                source = home / 'plugins' / 'usage-metrics' / 'scripts' / 'metrics.py'
            if not source.is_file():
                return None
    try:
        specification = importlib.util.spec_from_file_location(
            'usage_metrics_recorder', source
        )
        module = importlib.util.module_from_spec(specification)
        sys.modules['usage_metrics_recorder'] = module
        specification.loader.exec_module(module)
    except Exception:
        return None
    return module


def record_run(
    event, status, started, anchor_file=None, run_id=None, seconds=None, **fields
):
    if os.environ.get('AGENTS_METRICS') == 'off':
        return
    try:
        module = recorder_module(anchor_file)
        if module is not None:
            elapsed = (
                float(seconds) if seconds is not None else time.monotonic() - started
            )
            if run_id:
                try:
                    module.record(
                        'code-flow', event, status, elapsed, run=run_id, **fields
                    )
                except TypeError:
                    module.record('code-flow', event, status, elapsed, **fields)
            else:
                module.record('code-flow', event, status, elapsed, **fields)
    except Exception:
        pass
