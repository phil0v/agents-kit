import os
import stat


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
