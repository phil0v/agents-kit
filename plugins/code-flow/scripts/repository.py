import os
from pathlib import Path
import re
import stat
import subprocess

EXCLUDED_DIRECTORY_NAMES = frozenset(
    {
        '.git',
        '.hg',
        '.svn',
        '.tox',
        '.venv',
        '__pycache__',
        'build',
        'dist',
        'node_modules',
        'vendor',
    }
)
TEST_DIRECTORY_NAMES = frozenset({'test', 'tests', '__tests__', 'spec', 'specs'})
TEST_NAME_PATTERNS = (
    re.compile(r'^test_.+\.py$'),
    re.compile(r'^.+_test\.py$'),
    re.compile(r'^.+_test\.go$'),
    re.compile(r'^.+Test\.php$'),
    re.compile(r'^.+(?:Test|Tests|IT|Spec)\.(?:java|kt)$'),
    re.compile(r'^.+\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$'),
)
GIT_ENV_STRIP = frozenset(
    {
        'GIT_DIR',
        'GIT_WORK_TREE',
        'GIT_INDEX_FILE',
        'GIT_OBJECT_DIRECTORY',
        'GIT_ALTERNATE_OBJECT_DIRECTORIES',
        'GIT_COMMON_DIR',
    }
)
DIFF_ENV_STRIP = frozenset(
    {
        'GIT_EXTERNAL_DIFF',
        'GIT_DIFF_OPTS',
        'GIT_LITERAL_PATHSPECS',
        'GIT_GLOB_PATHSPECS',
        'GIT_NOGLOB_PATHSPECS',
        'GIT_ICASE_PATHSPECS',
    }
)
DEFAULT_GIT_TIMEOUT_SECONDS = 30


def clean_git_env(*, strip=()):
    blocked = GIT_ENV_STRIP | frozenset(strip)
    env = {key: value for key, value in os.environ.items() if key not in blocked}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def run_git(repo, *args, text=True, timeout=DEFAULT_GIT_TIMEOUT_SECONDS):
    label = args[0] if args else 'git'
    try:
        result = subprocess.run(
            ['git', '-C', str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=text,
            timeout=timeout,
            env=clean_git_env(),
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f'git {label}: timed out after {timeout}s') from error
    if result.returncode != 0:
        err = result.stderr if text else os.fsdecode(result.stderr)
        raise ValueError(f'git {label}: {err.strip()}')
    return result.stdout


def repository_identity(repo):
    root = Path(
        os.fsdecode(run_git(repo, 'rev-parse', '--show-toplevel', text=False)).rstrip(
            '\r\n'
        )
    ).resolve(strict=True)
    git_dir = Path(
        os.fsdecode(
            run_git(repo, 'rev-parse', '--absolute-git-dir', text=False)
        ).rstrip('\r\n')
    ).resolve(strict=True)
    return {'git_dir': str(git_dir), 'root': str(root)}


def is_test_path(rel_path):
    parts = rel_path.split('/')
    if any(part in TEST_DIRECTORY_NAMES for part in parts[:-1]):
        return True
    name = parts[-1]
    return any(pat.match(name) for pat in TEST_NAME_PATTERNS)


def is_openspec_repo(root):
    return os.path.isdir(os.path.join(os.path.realpath(root), "openspec"))


def git_toplevel(cwd):
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return cwd
    if result.returncode != 0:
        return cwd
    path = os.fsdecode(result.stdout.rstrip(b"\r\n"))
    return path if path else cwd


def _git_iter_files(root):
    if not os.path.exists(os.path.join(root, '.git')):
        return None
    try:
        result = subprocess.run(
            [
                'git',
                '-C',
                root,
                'ls-files',
                '-z',
                '--cached',
                '--others',
                '--exclude-standard',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            env=dict(os.environ, GIT_OPTIONAL_LOCKS='0'),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    directories = {}
    for entry in result.stdout.split(b'\0'):
        if not entry:
            continue
        parts = os.fsdecode(entry).split('/')
        parents = parts[:-1]
        name = parts[-1]
        if not name or not EXCLUDED_DIRECTORY_NAMES.isdisjoint(parents):
            continue
        for index in range(len(parents)):
            prefix = tuple(parents[:index])
            directories.setdefault(prefix, (set(), set()))[1].add(parents[index])
        directories.setdefault(tuple(parents), (set(), set()))[0].add(name)
    if not directories:
        return []
    collected = []
    stack = [()]
    while stack:
        prefix = stack.pop()
        files, subdirs = directories[prefix]
        for name in sorted(files):
            collected.append(os.path.join(root, *prefix, name))
        stack.extend(prefix + (subdir,) for subdir in sorted(subdirs, reverse=True))
    return collected


def iter_files(root):
    paths = _git_iter_files(root)
    if paths is not None:
        yield from paths
        return
    for directory, subdirectories, names in os.walk(root):
        subdirectories[:] = sorted(
            name for name in subdirectories if name not in EXCLUDED_DIRECTORY_NAMES
        )
        for name in sorted(names):
            yield os.path.join(directory, name)


def iter_text_lines(root):
    root_real = os.path.realpath(root)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    for path in iter_files(root):
        try:
            metadata = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(metadata.st_mode):
            continue
        real = os.path.realpath(path)
        try:
            if os.path.commonpath([real, root_real]) != root_real or real == root_real:
                continue
        except ValueError:
            continue
        try:
            fd = os.open(path, flags)
        except OSError:
            continue
        try:
            source = os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            continue
        try:
            with source:
                opened = os.fstat(source.fileno())
                if not stat.S_ISREG(opened.st_mode):
                    continue
                content = source.read()
        except OSError:
            continue
        if b'\0' in content:
            continue
        relpath = Path(os.path.relpath(path, root)).as_posix()
        yield (
            relpath,
            [line.decode('utf-8', errors='replace') for line in content.splitlines()],
        )
