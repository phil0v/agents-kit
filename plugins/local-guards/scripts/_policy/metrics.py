import importlib.util
import os
from pathlib import Path
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parents[1]


def version_key(path):
    parts = path.parents[1].name.split('.')
    if not all(part.isdigit() for part in parts):
        return ()
    return tuple(int(part) for part in parts)


def agents_home():
    return Path(os.path.expanduser(os.environ.get('AGENTS_HOME') or '~/.agents'))


def _resolve_metrics_source(base_dir):
    explicit = os.environ.get('AGENTS_METRICS_MODULE')
    if explicit:
        source = Path(explicit).expanduser()
        return source if source.is_file() else None

    parents = base_dir.parents
    if len(parents) >= 2:
        source = parents[1] / 'usage-metrics' / 'scripts' / 'metrics.py'
        if source.is_file():
            return source

    if len(parents) >= 3:
        candidates = [
            candidate
            for candidate in parents[2].glob('usage-metrics/*/scripts/metrics.py')
            if version_key(candidate) and candidate.is_file()
        ]
        source = max(candidates, key=version_key, default=None)
        if source is not None:
            return source

    source = agents_home() / 'plugins' / 'usage-metrics' / 'scripts' / 'metrics.py'
    return source if source.is_file() else None


def metrics_recorder(scripts_dir=None):
    base_dir = SCRIPTS_DIR if scripts_dir is None else Path(scripts_dir)
    source = _resolve_metrics_source(base_dir)
    if source is None:
        return None
    try:
        spec = importlib.util.spec_from_file_location('usage_metrics_recorder', source)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules['usage_metrics_recorder'] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def record_metric(
    status, started, outcome=None, event='policy-guard', scripts_dir=None
):
    if os.environ.get('AGENTS_METRICS') == 'off':
        return
    try:
        module = metrics_recorder(scripts_dir=scripts_dir)
        if module is None:
            return
        elapsed = max(0.0, time.monotonic() - started)
        kwargs = {'outcome': outcome} if outcome is not None else {}
        try:
            module.record('local-guards', event, status, elapsed, **kwargs)
        except TypeError:
            module.record('local-guards', event, status, elapsed)
    except Exception:
        pass
