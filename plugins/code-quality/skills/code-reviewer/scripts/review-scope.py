#!/usr/bin/env python3
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

DEFAULTS_PATH = Path(__file__).resolve().with_name('review-scope-defaults.json')
_DEFAULT_GROUPING = {
    'max_group_files': 24,
    'small_diff_max_group_files': 60,
    'small_diff_line_threshold': 500,
    'max_group_lines': 3000,
}


def _load_grouping_defaults(path=DEFAULTS_PATH):
    grouping = dict(_DEFAULT_GROUPING)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return grouping
    if not isinstance(raw, dict) or not isinstance(raw.get('grouping'), dict):
        return grouping
    for key in _DEFAULT_GROUPING:
        value = raw['grouping'].get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            grouping[key] = value
    return grouping


_GROUPING = _load_grouping_defaults()
MAX_GROUP_FILES = _GROUPING['max_group_files']
SMALL_DIFF_MAX_GROUP_FILES = _GROUPING['small_diff_max_group_files']
SMALL_DIFF_LINE_THRESHOLD = _GROUPING['small_diff_line_threshold']
MAX_GROUP_LINES = _GROUPING['max_group_lines']
_JS_TEST_BASENAME_RE = re.compile(r'^(.+?)\.(?:test|spec)\.(ts|tsx|js|jsx|mjs|cjs)$')
NUMSTAT_BATCH_MAX_ARGS = 400
NUMSTAT_BATCH_MAX_BYTES = 65536
BINARY_SNIFF_BYTES = 8000
READ_CHUNK_BYTES = 65536
STRIPPED_GIT_ENV = frozenset(
    {
        'GIT_EXTERNAL_DIFF',
        'GIT_DIFF_OPTS',
        'GIT_LITERAL_PATHSPECS',
        'GIT_GLOB_PATHSPECS',
        'GIT_NOGLOB_PATHSPECS',
        'GIT_ICASE_PATHSPECS',
    }
)
PROTECTED_DIFF_COMMON = (
    '--no-pager',
    'diff',
    '--no-ext-diff',
    '--no-textconv',
    '--no-color',
    '--no-relative',
    '--ignore-submodules=none',
    '--no-renames',
)
PROTECTED_NAME_ARGS = (*PROTECTED_DIFF_COMMON, '--name-only', '-z')
PROTECTED_DIFF_ARGS = (
    *PROTECTED_DIFF_COMMON,
    '--diff-algorithm=myers',
    '--indent-heuristic',
    '--numstat',
    '-z',
)


@dataclass(frozen=True)
class CompiledPattern:
    raw: str
    negated: bool
    dir_only: bool
    anchored: bool
    segments: tuple


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def git_env():
    env = {
        key: value for key, value in os.environ.items() if key not in STRIPPED_GIT_ENV
    }
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def run_git(repo, *arguments, allowed=(0,), timeout=30):
    result = subprocess.run(
        ['git', '-C', str(repo), *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=git_env(),
        timeout=timeout,
    )
    if result.returncode not in allowed:
        detail = os.fsdecode(result.stderr).strip() or f'exit {result.returncode}'
        raise ValueError(f'git {arguments[0]}: {detail}')
    return result.returncode, result.stdout


def repository_context(repo):
    if not os.path.isdir(repo):
        raise ValueError(f'repository path is not a directory: {repo}')
    _, toplevel_raw = run_git(repo, 'rev-parse', '--show-toplevel')
    repo_root = Path(os.path.realpath(os.fsdecode(toplevel_raw).rstrip('\r\n')))
    rc, head_raw = run_git(
        repo, 'rev-parse', '--verify', '--quiet', 'HEAD', allowed=(0, 1)
    )
    head = os.fsdecode(head_raw).strip() if rc == 0 else None
    return repo_root, head


def empty_tree_sha(repo):
    _, stdout = run_git(repo, 'hash-object', '-t', 'tree', '/dev/null')
    return os.fsdecode(stdout).strip()


def resolve_commit(repo, ref):
    _, stdout = run_git(
        repo, 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}'
    )
    return os.fsdecode(stdout).strip()


def commit_parent_or_empty(repo, commit_sha):
    _, stdout = run_git(repo, 'rev-list', '--parents', '-n', '1', commit_sha)
    parts = os.fsdecode(stdout).strip().split()
    if len(parts) > 1:
        return parts[1]
    return empty_tree_sha(repo)


def merge_base(repo, from_ref, to_ref):
    from_sha = resolve_commit(repo, from_ref)
    to_sha = resolve_commit(repo, to_ref)
    _, stdout = run_git(repo, 'merge-base', from_sha, to_sha)
    bases = os.fsdecode(stdout).strip().splitlines()
    if not bases:
        raise ValueError(f'no merge base between {from_ref} and {to_ref}')
    return bases[0], to_sha


def parse_numstat(output):
    counts = {}
    for record in output.split(b'\0')[:-1]:
        added_raw, deleted_raw, name = record.split(b'\t', 2)
        path = os.fsdecode(name)
        if added_raw == b'-' or deleted_raw == b'-':
            counts[path] = (None, None)
        else:
            counts[path] = (int(added_raw), int(deleted_raw))
    return counts


def parse_char_class(segment, start):
    index = start
    negate = False
    if index < len(segment) and segment[index] in ('!', '^'):
        negate = True
        index += 1
    first = index
    chars = []
    while index < len(segment):
        char = segment[index]
        if char == ']' and index > first:
            prefix = '[^' if negate else '['
            return prefix + ''.join(chars) + ']', index + 1
        if char == '\\' and index + 1 < len(segment):
            chars.append(re.escape(segment[index + 1]))
            index += 2
        elif char in ('[', '\\'):
            chars.append('\\' + char)
            index += 1
        elif char == '^' and not negate and not chars:
            chars.append('\\^')
            index += 1
        else:
            chars.append(char)
            index += 1
    return None


def compile_segment(segment):
    index = 0
    parts = ['\\A']
    while index < len(segment):
        char = segment[index]
        if char == '\\' and index + 1 < len(segment):
            parts.append(re.escape(segment[index + 1]))
            index += 2
        elif char == '*':
            while index < len(segment) and segment[index] == '*':
                index += 1
            parts.append('.*')
        elif char == '?':
            parts.append('.')
            index += 1
        elif char == '[':
            parsed = parse_char_class(segment, index + 1)
            if parsed is not None:
                fragment, index = parsed
                parts.append(fragment)
            else:
                parts.append(re.escape(char))
                index += 1
        else:
            parts.append(re.escape(char))
            index += 1
    parts.append('\\Z')
    return re.compile(''.join(parts), re.DOTALL)


def compile_pattern(raw_pattern):
    if not isinstance(raw_pattern, str) or not raw_pattern or '\0' in raw_pattern:
        raise ValueError(f'invalid pattern: {raw_pattern!r}')
    negated = raw_pattern.startswith('!')
    body = raw_pattern[1:] if negated else raw_pattern
    if not body:
        raise ValueError(f'invalid empty negated pattern: {raw_pattern!r}')
    dir_only = body.endswith('/')
    body = body.rstrip('/')
    if not body:
        raise ValueError(f'invalid pattern with no path body: {raw_pattern!r}')
    anchored = '/' in body
    body = body.lstrip('/')
    raw_parts = [part for part in body.split('/') if part]
    if not raw_parts:
        raise ValueError(f'invalid pattern with no path body: {raw_pattern!r}')
    collapsed = []
    for part in raw_parts:
        if part == '**' and collapsed and collapsed[-1] == '**':
            continue
        collapsed.append(part)
    if len(collapsed) > 1 and collapsed[-1] == '**':
        collapsed.append('*')
    segments = tuple(
        None if part == '**' else compile_segment(part) for part in collapsed
    )
    return CompiledPattern(
        raw=raw_pattern,
        negated=negated,
        dir_only=dir_only,
        anchored=anchored,
        segments=segments,
    )


def match_segments(pattern_segments, target_segments):
    pattern_index = 0
    target_index = 0
    star_pattern_index = -1
    star_target_index = -1
    while target_index < len(target_segments):
        if (
            pattern_index < len(pattern_segments)
            and pattern_segments[pattern_index] is None
        ):
            star_pattern_index = pattern_index
            star_target_index = target_index
            pattern_index += 1
        elif pattern_index < len(pattern_segments) and pattern_segments[
            pattern_index
        ].match(target_segments[target_index]):
            pattern_index += 1
            target_index += 1
        elif star_pattern_index != -1:
            pattern_index = star_pattern_index + 1
            star_target_index += 1
            target_index = star_target_index
        else:
            return False
    while (
        pattern_index < len(pattern_segments)
        and pattern_segments[pattern_index] is None
    ):
        pattern_index += 1
    return pattern_index == len(pattern_segments)


def matches_target(compiled, target_parts, is_directory):
    if compiled.dir_only and not is_directory:
        return False
    if compiled.anchored:
        return match_segments(compiled.segments, target_parts)
    segment_regex = compiled.segments[0]
    return segment_regex is None or bool(segment_regex.match(target_parts[-1]))


def last_match_reason(patterns, target_parts, is_directory):
    matched_reason = None
    for compiled in patterns:
        if matches_target(compiled, target_parts, is_directory):
            matched_reason = None if compiled.negated else compiled.raw
    return matched_reason


def match_pattern_list(patterns, path_parts):
    for depth in range(1, len(path_parts)):
        ancestor_reason = last_match_reason(patterns, path_parts[:depth], True)
        if ancestor_reason is not None:
            return ancestor_reason
    return last_match_reason(patterns, path_parts, False)


def classify_path(path, secret_patterns, exclude_patterns):
    path_parts = path.split('/')
    secret_reason = match_pattern_list(secret_patterns, path_parts)
    if secret_reason is not None:
        return 'blocked', secret_reason
    exclude_reason = match_pattern_list(exclude_patterns, path_parts)
    if exclude_reason is not None:
        return 'excluded', exclude_reason
    return 'reviewable', None


def load_defaults(path=DEFAULTS_PATH):
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'cannot load defaults {path}: {error}') from error
    if not isinstance(raw, dict):
        raise ValueError(f'defaults file must be a JSON object: {path}')
    compiled = {}
    for key in ('secret_paths', 'exclude'):
        patterns = raw.get(key)
        if not isinstance(patterns, list) or not all(
            isinstance(item, str) for item in patterns
        ):
            raise ValueError(f'defaults {key!r} must be a list of strings: {path}')
        compiled[key] = [compile_pattern(item) for item in patterns]
    return compiled['secret_paths'], compiled['exclude']


def diff_names(repo, diff_args, pathspecs):
    args = [*PROTECTED_NAME_ARGS, *diff_args, '--', *pathspecs]
    _, stdout = run_git(repo, *args)
    return [os.fsdecode(part) for part in stdout.split(b'\0') if part]


def diff_numstat(repo, diff_args, pathspecs):
    args = [*PROTECTED_DIFF_ARGS, *diff_args, '--', *pathspecs]
    _, stdout = run_git(repo, *args)
    return parse_numstat(stdout)


def chunk_literal_pathspecs(paths):
    batch = []
    batch_bytes = 0
    for path in paths:
        spec = f':(top,literal){path}'
        spec_bytes = len(os.fsencode(spec)) + 1
        if batch and (
            len(batch) >= NUMSTAT_BATCH_MAX_ARGS
            or batch_bytes + spec_bytes > NUMSTAT_BATCH_MAX_BYTES
        ):
            yield batch
            batch = []
            batch_bytes = 0
        batch.append(spec)
        batch_bytes += spec_bytes
    if batch:
        yield batch


def diff_numstat_for_paths(repo, diff_specs, reviewable_paths):
    numstat = {}
    for diff_args in diff_specs:
        for batch in chunk_literal_pathspecs(reviewable_paths):
            numstat.update(diff_numstat(repo, diff_args, batch))
    return numstat


def untracked_paths(repo, pathspecs):
    _, stdout = run_git(
        repo,
        'ls-files',
        '--others',
        '--exclude-standard',
        '--full-name',
        '-z',
        '--',
        *(pathspecs or [':(top)']),
    )
    return [os.fsdecode(part) for part in stdout.split(b'\0') if part]


def count_untracked_file(repo_root, rel_path):
    full_path = os.path.join(str(repo_root), rel_path)
    try:
        metadata = os.lstat(full_path)
    except OSError as error:
        raise ValueError(f'cannot stat untracked file {rel_path}: {error}') from error
    if not stat.S_ISREG(metadata.st_mode):
        return (0, 0, 0)
    with open(full_path, 'rb') as source:
        chunk = source.read(BINARY_SNIFF_BYTES)
        if b'\0' in chunk:
            return (None, None, None)
        count = 0
        last_byte = b'\n'
        while chunk:
            count += chunk.count(b'\n')
            last_byte = chunk[-1:]
            chunk = source.read(READ_CHUNK_BYTES)
    if last_byte != b'\n':
        count += 1
    return (count, 0, count)


def resolve_literal_file(repo, repo_root, pathspec):
    if not pathspec or '\0' in pathspec:
        raise ValueError('invalid empty or NUL pathspec')
    base_dir = os.path.realpath(repo)
    joined = os.path.normpath(os.path.join(base_dir, pathspec))
    root_str = str(repo_root)
    if os.path.commonpath([joined, root_str]) != root_str or joined == root_str:
        return None
    try:
        metadata = os.lstat(joined)
    except OSError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        return None
    real_parent = os.path.realpath(os.path.dirname(joined))
    if os.path.commonpath([real_parent, root_str]) != root_str:
        return None
    rel_path = Path(os.path.relpath(joined, root_str)).as_posix()
    if '.git' in Path(rel_path).parts:
        return None
    return rel_path


def query_scope_candidates(repo, mode, args, head, git_pathspecs):
    if mode == 'range':
        base_sha, to_sha = merge_base(repo, args.from_ref, args.to_ref)
        diff_specs = [[base_sha, to_sha]]
        return diff_specs, diff_names(repo, diff_specs[0], git_pathspecs), []
    if mode == 'commit':
        commit_sha = resolve_commit(repo, args.commit)
        base_sha = commit_parent_or_empty(repo, commit_sha)
        diff_specs = [[base_sha, commit_sha]]
        return diff_specs, diff_names(repo, diff_specs[0], git_pathspecs), []
    if head is not None:
        diff_specs = [['HEAD']]
        diff_paths = diff_names(repo, ['HEAD'], git_pathspecs)
    else:
        empty_sha = empty_tree_sha(repo)
        diff_specs = [['--cached'], [empty_sha]]
        cached_paths = diff_names(repo, ['--cached'], git_pathspecs)
        worktree_paths = diff_names(repo, [empty_sha], git_pathspecs)
        diff_paths = list(dict.fromkeys([*cached_paths, *worktree_paths]))
    return diff_specs, diff_paths, untracked_paths(repo, git_pathspecs)


def validate_unmatched_pathspecs(
    repo, mode, args, head, resolved_specs, diff_paths, untracked
):
    known = set(diff_paths) | set(untracked)
    for raw_spec, git_spec, literal_path in resolved_specs:
        if literal_path is not None:
            continue
        if len(resolved_specs) == 1:
            if not known:
                raise ValueError(
                    f'pathspec matched no diff or existing path: {raw_spec}'
                )
            continue
        if raw_spec in known:
            continue
        _, sub_diff, sub_untracked = query_scope_candidates(
            repo, mode, args, head, [git_spec]
        )
        if not sub_diff and not sub_untracked:
            raise ValueError(f'pathspec matched no diff or existing path: {raw_spec}')


def collect_scope_entries(
    repo, repo_root, mode, args, head, secret_patterns, exclude_patterns
):
    resolved_specs = []
    for raw_spec in args.pathspecs:
        literal_path = resolve_literal_file(repo, repo_root, raw_spec)
        git_spec = (
            f':(top,literal){literal_path}' if literal_path is not None else raw_spec
        )
        resolved_specs.append((raw_spec, git_spec, literal_path))
    git_pathspecs = [spec[1] for spec in resolved_specs]
    diff_specs, diff_paths, untracked = query_scope_candidates(
        repo, mode, args, head, git_pathspecs
    )
    validate_unmatched_pathspecs(
        repo, mode, args, head, resolved_specs, diff_paths, untracked
    )
    entries = {}
    reviewable_diff_paths = []
    for path in diff_paths:
        status, reason = classify_path(path, secret_patterns, exclude_patterns)
        if status != 'reviewable':
            entries[path] = (status, reason, None, None, None)
        else:
            reviewable_diff_paths.append(path)
    numstat = diff_numstat_for_paths(repo, diff_specs, reviewable_diff_paths)
    for path, (added, deleted) in numstat.items():
        if added is None or deleted is None:
            entries[path] = ('reviewable', None, None, None, None)
        else:
            entries[path] = ('reviewable', None, added, deleted, added + deleted)
    for path in untracked:
        if path in entries:
            continue
        status, reason = classify_path(path, secret_patterns, exclude_patterns)
        if status != 'reviewable':
            entries[path] = (status, reason, None, None, None)
        else:
            added, deleted, lines = count_untracked_file(repo_root, path)
            entries[path] = ('reviewable', None, added, deleted, lines)
    for _, _, literal_path in resolved_specs:
        if literal_path is None or literal_path in entries:
            continue
        status, reason = classify_path(literal_path, secret_patterns, exclude_patterns)
        if status != 'reviewable':
            entries[literal_path] = (status, reason, None, None, None)
        else:
            entries[literal_path] = ('reviewable', None, 0, 0, 0)
    return entries


def resolve_mode(args):
    has_from = args.from_ref is not None
    has_to = args.to_ref is not None
    if has_from != has_to:
        raise ValueError('--from and --to must be provided together')
    selected = []
    if args.worktree:
        selected.append('worktree')
    if has_from:
        if not args.from_ref or not args.to_ref:
            raise ValueError('--from and --to refs must be non-empty')
        selected.append('range')
    if args.commit is not None:
        if not args.commit:
            raise ValueError('--commit ref must be non-empty')
        selected.append('commit')
    if len(selected) > 1:
        raise ValueError('specify at most one of --worktree, --from/--to, or --commit')
    return selected[0] if selected else 'worktree'


def resolve_budgets(args):
    if args.max_files < 1:
        raise ValueError('--max-files must be at least 1')
    if args.max_lines < 1:
        raise ValueError('--max-lines must be at least 1')
    return args.max_files, args.max_lines


def top_level_dir(path):
    head, separator, _ = path.partition('/')
    return head if separator else ''


def _stripped_test_basename(basename):
    if basename.startswith('test_') and basename.endswith('.py'):
        return basename[5:]
    if basename.endswith('_test.py'):
        return f'{basename[:-8]}.py'
    if basename.endswith('_test.go'):
        return f'{basename[:-8]}.go'
    if basename.endswith('Test.php'):
        return f'{basename[:-8]}.php'
    match = _JS_TEST_BASENAME_RE.match(basename)
    if match:
        return f'{match.group(1)}.{match.group(2)}'
    return None


def _common_dir_depth(left_path, right_path):
    depth = 0
    for left, right in zip(left_path.split('/')[:-1], right_path.split('/')[:-1]):
        if left != right:
            break
        depth += 1
    return depth


def _pair_impl_and_tests(reviewable):
    """Group each implementation file with its nearest matching test file."""
    by_path = {entry['path']: entry for entry in reviewable}
    ordered = sorted(by_path)
    basenames = {p: p.rsplit('/', 1)[-1] for p in ordered}
    impl_by_basename = {}
    for p in ordered:
        if _stripped_test_basename(basenames[p]) is None:
            impl_by_basename.setdefault(basenames[p], []).append(p)

    units = []
    consumed = set()
    test_attached = {}
    for p in ordered:
        stripped = _stripped_test_basename(basenames[p])
        if stripped is None:
            continue
        candidates = impl_by_basename.get(stripped, [])
        if candidates:
            target_impl = max(
                candidates,
                key=lambda c: _common_dir_depth(c, p),
            )
            test_attached.setdefault(target_impl, []).append(p)
            consumed.add(p)

    for p in ordered:
        if p in consumed:
            continue
        group_paths = [p, *test_attached.get(p, ())]
        units.append([by_path[item] for item in group_paths])
    return units


def make_bundle(index, files, line_total):
    return {
        'id': f'bundle-{index}',
        'files': list(files),
        'file_count': len(files),
        'line_total': line_total,
    }


def _effective_max_files(max_files, total_lines, explicit_max_files=False):
    if explicit_max_files:
        return max_files
    if total_lines <= SMALL_DIFF_LINE_THRESHOLD and max_files == MAX_GROUP_FILES:
        return SMALL_DIFF_MAX_GROUP_FILES
    return max_files


def pack_bundles(files, max_files, max_lines, explicit_max_files=False):
    reviewable = sorted(
        (entry for entry in files if entry['status'] == 'reviewable'),
        key=lambda entry: entry['path'],
    )
    units = _pair_impl_and_tests(reviewable)
    bundles = []
    current_files = []
    current_lines = 0
    current_dir = None
    for unit in units:
        unit_paths = [entry['path'] for entry in unit]
        unit_lines = sum(
            0 if entry['lines'] is None else entry['lines'] for entry in unit
        )
        entry_dir = top_level_dir(unit_paths[0])
        combined_lines = current_lines + unit_lines
        eff_max = _effective_max_files(max_files, combined_lines, explicit_max_files)
        cross_dir = entry_dir != current_dir
        if current_files and (
            cross_dir
            or len(current_files) + len(unit_paths) > eff_max
            or combined_lines > max_lines
        ):
            bundles.append(make_bundle(len(bundles) + 1, current_files, current_lines))
            current_files = []
            current_lines = 0
            current_dir = None
        if unit_lines > max_lines or len(unit_paths) > _effective_max_files(
            max_files, unit_lines, explicit_max_files
        ):
            for entry in unit:
                e_lines = 0 if entry['lines'] is None else entry['lines']
                bundles.append(make_bundle(len(bundles) + 1, [entry['path']], e_lines))
            continue
        current_files.extend(unit_paths)
        current_lines += unit_lines
        current_dir = entry_dir
    if current_files:
        bundles.append(make_bundle(len(bundles) + 1, current_files, current_lines))
    return bundles


def build_manifest(
    mode, args, head, entries, max_files, max_lines, explicit_max_files=False
):
    files = []
    for path in sorted(entries):
        status, reason, added, deleted, lines = entries[path]
        files.append(
            {
                'path': path,
                'status': status,
                'reason': reason,
                'added': added,
                'deleted': deleted,
                'lines': lines,
            }
        )
    bundles = pack_bundles(
        files, max_files, max_lines, explicit_max_files=explicit_max_files
    )
    reviewable = sum(1 for entry in files if entry['status'] == 'reviewable')
    excluded = sum(1 for entry in files if entry['status'] == 'excluded')
    blocked = sum(1 for entry in files if entry['status'] == 'blocked')
    return {
        'scope': {
            'mode': mode,
            'refs': {
                'from': args.from_ref if mode == 'range' else None,
                'to': args.to_ref if mode == 'range' else None,
                'commit': args.commit if mode == 'commit' else None,
                'pathspecs': list(args.pathspecs),
            },
            'head': head,
        },
        'files': files,
        'bundles': bundles,
        'coverage': {
            'total': len(files),
            'reviewable': reviewable,
            'excluded': excluded,
            'blocked': blocked,
            'bundles': len(bundles),
        },
    }


class _TrackMaxFilesAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        setattr(namespace, 'max_files_explicit', True)


def build_parser():
    parser = Parser(description='Emit a deterministic review scope manifest as JSON.')
    parser.add_argument('--repo', default='.', type=Path, help='target repository path')
    parser.add_argument(
        '--worktree', action='store_true', help='diff working tree against HEAD'
    )
    parser.add_argument(
        '--from', dest='from_ref', default=None, help='base ref for range diff'
    )
    parser.add_argument(
        '--to', dest='to_ref', default=None, help='target ref for range diff'
    )
    parser.add_argument(
        '--commit', default=None, help='single commit SHA or ref to inspect'
    )
    parser.add_argument(
        '--exclude',
        action='append',
        default=[],
        metavar='PATTERN',
        help='gitignore-style exclusion pattern (repeatable)',
    )
    parser.add_argument(
        '--max-files',
        type=int,
        action=_TrackMaxFilesAction,
        default=MAX_GROUP_FILES,
        help=f'maximum files per bundle (default: {MAX_GROUP_FILES}, or {SMALL_DIFF_MAX_GROUP_FILES} for small diffs)',
    )
    parser.add_argument(
        '--max-lines',
        type=int,
        default=MAX_GROUP_LINES,
        help=f'maximum lines per bundle (default: {MAX_GROUP_LINES})',
    )
    parser.add_argument(
        'pathspecs', nargs='*', help='optional pathspecs to narrow the scope'
    )
    return parser


def main(argv=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        mode = resolve_mode(args)
        explicit_max_files = bool(getattr(args, 'max_files_explicit', False))
        max_files, max_lines = resolve_budgets(args)
        secret_patterns, default_excludes = load_defaults()
        exclude_patterns = [
            *default_excludes,
            *(compile_pattern(item) for item in args.exclude),
        ]
        repo_root, head = repository_context(args.repo)
        entries = collect_scope_entries(
            args.repo, repo_root, mode, args, head, secret_patterns, exclude_patterns
        )
        manifest = build_manifest(
            mode,
            args,
            head,
            entries,
            max_files,
            max_lines,
            explicit_max_files=explicit_max_files,
        )
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2
    print(json.dumps(manifest, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
