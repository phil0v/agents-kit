import argparse
import os
from pathlib import Path
import stat
import sys

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from _role_profiles import RoleProfiles  # noqa: E402
from native_agent_forms import expected_forms  # noqa: E402


def validate_source(source):
    try:
        source_stat = source.stat()
    except OSError as error:
        return f'invalid source {source}: {error}'
    if not stat.S_ISREG(source_stat.st_mode):
        return f'source is not a regular file: {source}'
    try:
        with source.open('rb') as handle:
            handle.read(1)
    except OSError as error:
        return f'source is not readable {source}: {error}'
    return None


def inspect_destination(source, dest):
    try:
        dest_stat = dest.lstat()
    except FileNotFoundError:
        return True, None
    except OSError as error:
        return False, f'cannot inspect destination {dest}: {error}'
    if stat.S_ISLNK(dest_stat.st_mode):
        target = os.readlink(dest)
        if target == str(source):
            return False, None
        return (
            False,
            f'conflicting symlink at {dest}: points to {target!r}, expected {str(source)!r}',
        )
    if stat.S_ISDIR(dest_stat.st_mode):
        return False, f'conflicting directory at {dest}'
    return False, f'conflicting file at {dest}'


def plan_install(sources, parents, agents_dir):
    errors = []
    parent_error = False
    for directory in parents:
        if (directory.exists() or directory.is_symlink()) and not directory.is_dir():
            errors.append(f'destination parent is not a directory: {directory}')
            parent_error = True
    to_create = []
    unchanged = 0
    for source in sources:
        error = validate_source(source)
        if error:
            errors.append(error)
        if parent_error:
            continue
        dest = agents_dir / source.name
        create, error = inspect_destination(source, dest)
        if error:
            errors.append(error)
        elif create:
            to_create.append((source, dest))
        else:
            unchanged += 1
    return to_create, unchanged, errors


def install_agents(package_root, harness, description, parent_parts):
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    parser.parse_args()
    try:
        profiles = RoleProfiles(package_root)
        sources = expected_forms(package_root, harness, profiles.roles)
    except (ValueError, OSError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
    home = Path.home()
    parents = tuple(
        home.joinpath(*parent_parts[:index])
        for index in range(1, len(parent_parts) + 1)
    )
    agents_dir = parents[-1]
    to_create, unchanged, errors = plan_install(sources, parents, agents_dir)
    if errors:
        for error in errors:
            print(f'error: {error}', file=sys.stderr)
        return 1
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        for source, dest in to_create:
            os.symlink(str(source), str(dest))
    except OSError as error:
        print(f'error: failed to install link: {error}', file=sys.stderr)
        return 1
    print(
        f'{harness}: linked {len(to_create)} agents ({unchanged} unchanged) in {agents_dir}'
    )
    return 0
