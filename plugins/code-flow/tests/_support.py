import importlib.util
import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

try:
    import tomllib
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT / 'scripts'))
    import _tomli as tomllib
ROLES = ROOT / "roles"
SCRIPT = ROOT / "skills" / "plan-new" / "scripts" / "plan.py"
RUN_STATE_SCRIPT = ROOT / "skills" / "plan-new" / "scripts" / "run_state.py"


def load_role(path):
    return tomllib.loads(path.read_text())


def copy_package(directory, name='package'):
    relocated = Path(directory) / name
    relocated.mkdir()
    for entry in ('roles', 'harnesses', 'standards', 'scripts'):
        shutil.copytree(
            ROOT / entry,
            relocated / entry,
            ignore=shutil.ignore_patterns('__pycache__'),
        )
    return relocated


def load_plan_module():
    return load_script_module(SCRIPT, "plan_script")


def load_script_module(script, name):
    spec = importlib.util.spec_from_file_location(name, script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
