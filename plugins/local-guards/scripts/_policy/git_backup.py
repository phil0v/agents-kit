from datetime import datetime
import subprocess

from .shell_parse import (
    GuardDenied,
    guard_has_expanded_args,
    guard_prefilter,
    guard_scan,
    guard_segment,
    guard_unparsed_reason,
)

TRIGGER = 'rebase|merge|branch'
_REM_FLAGS = frozenset({'--rem', '--remo', '--remot', '--remote', '--remotes'})
_NO_REM_FLAGS = frozenset(
    {'--no-rem', '--no-remo', '--no-remot', '--no-remote', '--no-remotes'}
)
_BRANCH_LONG_FLAGS = {
    '--delete': {'delete': True},
    '--no-delete': {'delete': False},
    '--move': {'move': True},
    '--no-move': {'move': False},
    '--copy': {'copy': True},
    '--no-copy': {'copy': False},
    '--force': {'forced': True},
    '--no-force': {'forced': False},
}
_BRANCH_SHORT_FLAGS = {
    'd': {'delete': True},
    'D': {'delete': True, 'forced': True},
    'm': {'move': True},
    'c': {'copy': True},
    'f': {'forced': True},
    'M': {'move': True, 'forced': True},
    'C': {'copy': True, 'forced': True},
    'r': {'namespace': 'refs/remotes'},
}
_REBASE_SKIP_NEXT = frozenset(
    {
        '--onto',
        '-s',
        '--strategy',
        '-X',
        '--strategy-option',
        '-x',
        '--exec',
        '-C',
        '--empty',
        '--whitespace',
        '--trailer',
    }
)


def _run_git(repo_dir, *args):
    try:
        return subprocess.run(
            ['git', '-C', str(repo_dir), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _git_stdout(repo_dir, *args):
    proc = _run_git(repo_dir, *args)
    if proc is None or proc.returncode != 0:
        return ''
    return proc.stdout.strip()


def _find_toplevel(repo_dir):
    return _git_stdout(repo_dir, 'rev-parse', '--show-toplevel')


def _record_switch(repo_dir, subcommand, args, switched):
    branch = ''
    take_next = False
    saw_dashdash = False
    has_pathspecs = False
    refs = []
    for arg in args:
        if saw_dashdash:
            has_pathspecs = True
            break
        if take_next:
            branch = arg
            take_next = False
            continue
        if arg == '--':
            saw_dashdash = True
        elif (subcommand, arg) in (
            ('checkout', '-b'),
            ('checkout', '-B'),
            ('switch', '-c'),
            ('switch', '-C'),
        ):
            take_next = True
        elif arg.startswith('-'):
            continue
        else:
            refs.append(arg)

    if saw_dashdash and (has_pathspecs or (not branch and len(refs) != 1)):
        return
    if (
        not branch
        and refs
        and _git_stdout(
            repo_dir, 'rev-parse', '--verify', '-q', f'refs/heads/{refs[0]}'
        )
    ):
        branch = refs[0]

    if not branch:
        branch = '?'
    top = _find_toplevel(repo_dir)
    if not top:
        return
    switched[top] = branch


def _find_branch_in(repo_dir, switched):
    top = _find_toplevel(repo_dir)
    if top and top in switched:
        return switched[top]
    return _git_stdout(repo_dir, 'symbolic-ref', '--short', '-q', 'HEAD')


def _deny_unknown_branch(branch, operation):
    if branch == '?':
        raise GuardDenied(
            f'cannot tell which branch {operation} rewrites after an earlier '
            'checkout or switch — run it as its own command'
        )


def _require_repository(repo_dir):
    proc = _run_git(repo_dir, 'rev-parse', '--git-dir')
    if proc is None or proc.returncode != 0:
        raise GuardDenied(
            f'{repo_dir} does not resolve to a git repository as parsed — '
            'run the git command with a plain path'
        )


def _backup(repo_dir, target_ref, required=False):
    backup_name = target_ref.removeprefix('refs/heads/')
    target_sha = _git_stdout(repo_dir, 'rev-parse', '--verify', '-q', target_ref)
    if not target_sha:
        if required:
            raise GuardDenied(
                f'cannot resolve the branch being rewritten: {backup_name}'
            )
        return

    head_sha = _git_stdout(repo_dir, 'rev-parse', '--verify', '-q', 'HEAD')
    if not head_sha:
        raise GuardDenied(f'cannot resolve HEAD while backing up {backup_name}')

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_ref_base = f'refs/backup/{backup_name}-{stamp}'
    backup_ref = backup_ref_base
    suffix = 0
    while True:
        update_proc = _run_git(repo_dir, 'update-ref', backup_ref, target_sha, '')
        if update_proc is not None and update_proc.returncode == 0:
            break
        check_proc = _run_git(repo_dir, 'show-ref', '--verify', '--quiet', backup_ref)
        if check_proc is None or check_proc.returncode != 0:
            raise GuardDenied(
                f'backup for {backup_name} could not be written to {backup_ref}'
            )
        suffix += 1
        backup_ref = f'{backup_ref_base}-{suffix}'

    reflog_msg = f'local-guards: backup {backup_name} {target_sha}'
    reflog_proc = _run_git(
        repo_dir, 'reflog', 'write', 'HEAD', head_sha, head_sha, reflog_msg
    )
    if reflog_proc is None or reflog_proc.returncode != 0:
        raise GuardDenied(
            f'backup for {backup_name} could not be written to the HEAD reflog; '
            'Git must support reflog write'
        )


def _handle_merge(repo_dir, args, switched):
    for arg in args:
        if arg in ('--abort', '--continue', '--quit'):
            return
    _require_repository(repo_dir)
    branch = _find_branch_in(repo_dir, switched)
    _deny_unknown_branch(branch, 'merge')
    if not branch:
        raise GuardDenied('cannot resolve the branch being rewritten')
    _backup(repo_dir, f'refs/heads/{branch}', required=True)


def _parse_branch_flags(args):
    flags = {
        'move': False,
        'copy': False,
        'forced': False,
        'delete': False,
        'namespace': 'refs/heads',
    }
    operands = False
    names = []
    for arg in args:
        if operands or not arg.startswith('-') or arg == '-':
            names.append(arg)
            continue
        if arg == '--':
            operands = True
            continue
        if arg in _BRANCH_LONG_FLAGS:
            flags.update(_BRANCH_LONG_FLAGS[arg])
            continue
        if arg in _REM_FLAGS:
            flags['namespace'] = 'refs/remotes'
            continue
        if arg in _NO_REM_FLAGS:
            flags['namespace'] = 'refs/heads'
            continue
        if arg.startswith('--'):
            continue
        for letter in arg[1:]:
            flags.update(_BRANCH_SHORT_FLAGS.get(letter, ()))
    return flags, names


def _handle_branch(repo_dir, args, switched):
    flags, names = _parse_branch_flags(args)
    if not flags['forced'] or not names:
        return
    _require_repository(repo_dir)
    namespace = flags['namespace']
    delete = flags['delete']
    move_or_copy = flags['move'] or flags['copy']
    if namespace == 'refs/remotes' and (not delete or move_or_copy):
        raise GuardDenied(
            'remote-tracking branch backups support forced deletion only — '
            'run local branch rewrites without -r or --remotes'
        )
    if delete:
        for name in names:
            _backup(repo_dir, f'{namespace}/{name}')
    elif not move_or_copy:
        _backup(repo_dir, f'{namespace}/{names[0]}')
    elif len(names) > 1:
        _backup(repo_dir, f'{namespace}/{names[0]}')
        _backup(repo_dir, f'{namespace}/{names[1]}')
    else:
        current = _find_branch_in(repo_dir, switched)
        _deny_unknown_branch(current or '?', 'branch')
        _backup(repo_dir, f'{namespace}/{current}')
        _backup(repo_dir, f'{namespace}/{names[0]}')


def _handle_rebase(repo_dir, args, switched):
    root = False
    skip_next = False
    operands = False
    positionals = []
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if operands:
            positionals.append(arg)
            continue
        if arg == '--':
            operands = True
        elif arg in (
            '--continue',
            '--abort',
            '--skip',
            '--quit',
            '--show-current-patch',
        ) or arg.startswith('--edit-'):
            return
        elif arg == '--root':
            root = True
        elif arg in _REBASE_SKIP_NEXT or (
            len(arg) > 2
            and arg[0] == '-'
            and arg[1] != '-'
            and arg[-1] in 'sXxC'
            and not any(ch in 'sXxC' for ch in arg[1:-1])
        ):
            skip_next = True
        elif arg.startswith('-'):
            continue
        else:
            positionals.append(arg)

    _require_repository(repo_dir)
    branch = (
        (positionals[0] if positionals else '')
        if root
        else (positionals[1] if len(positionals) > 1 else '')
    )
    if branch:
        proc = _run_git(repo_dir, 'rev-parse', '--verify', '-q', f'{branch}^{{commit}}')
        if proc is None or proc.returncode != 0:
            raise GuardDenied(f'cannot resolve {branch} in {repo_dir} as parsed')
    else:
        branch = _find_branch_in(repo_dir, switched)
        _deny_unknown_branch(branch, 'rebase')
    if not branch:
        raise GuardDenied('cannot resolve the branch being rewritten')
    _backup(repo_dir, f'refs/heads/{branch}', required=True)


def _deny_unresolved_repository(state):
    subcommand = state.args[0] if state.args else ''
    for opt in state.git_options:
        if opt in ('--git-dir', '--work-tree') or opt.startswith(
            ('--git-dir=', '--work-tree=')
        ):
            flag = opt.split('=', 1)[0]
            raise GuardDenied(
                f'git {subcommand} runs under {flag}, which the hook cannot resolve '
                'to a repository — use -C <path>'
            )


def check_git_backup(command, cwd):
    if not command or not guard_prefilter(command):
        return None

    switched = {}

    def check_segment(state):
        outcome = guard_segment(state, TRIGGER)
        if outcome == 1:
            return
        if outcome == 2:
            raise GuardDenied(guard_unparsed_reason(state, TRIGGER))
        if state.unbalanced:
            raise GuardDenied(
                'a quote is left open in the git command — close it or run the '
                'command on its own'
            )
        subcommand = state.args[0] if state.args else ''
        if not subcommand:
            return
        if subcommand in ('merge', 'branch', 'rebase', 'checkout', 'switch'):
            if guard_has_expanded_args(state):
                raise GuardDenied(guard_unparsed_reason(state, TRIGGER))
            _deny_unresolved_repository(state)
        rest = state.args[1:]
        if subcommand == 'merge':
            _handle_merge(state.dir, rest, switched)
        elif subcommand == 'branch':
            _handle_branch(state.dir, rest, switched)
        elif subcommand == 'rebase':
            _handle_rebase(state.dir, rest, switched)
        elif subcommand in ('checkout', 'switch'):
            _record_switch(state.dir, subcommand, rest, switched)
        elif state.bare_word:
            raise GuardDenied(
                f'git {subcommand} carries the bare word {state.bare_word} — '
                'the hook cannot tell it is not the subcommand; join it into a '
                "longer word (-m 'merge fix') or run the git command with plain options"
            )

    try:
        guard_scan(check_segment, command, cwd)
    except GuardDenied as denied:
        return denied.reason
    return None
