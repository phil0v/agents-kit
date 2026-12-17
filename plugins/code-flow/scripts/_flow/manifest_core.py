import json
import os
from pathlib import Path
import re
import subprocess

from repository import (
    DEFAULT_GIT_TIMEOUT_SECONDS as GIT_SUBPROCESS_TIMEOUT_SECONDS,
    DIFF_ENV_STRIP,
    clean_git_env,
    repository_identity,
    run_git,
)

MANIFEST_VERSION = 1
ROUND_KINDS = (
    'initial-correctness',
    'targeted-correctness',
    'final-style',
    'post-exit-correctness',
)
_DEFAULT_GROUPING = {
    'max_group_files': 24,
    'small_diff_max_group_files': 60,
    'small_diff_line_threshold': 500,
    'max_group_lines': 3000,
}
_SCOPE_DEFAULTS_PATH = Path(__file__).resolve().with_name('scope-defaults.json')


def _load_grouping_defaults():
    defaults = dict(_DEFAULT_GROUPING)
    if not _SCOPE_DEFAULTS_PATH.is_file():
        return defaults
    try:
        data = json.loads(_SCOPE_DEFAULTS_PATH.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return defaults
    grouping = data.get('grouping') if isinstance(data, dict) else None
    if isinstance(grouping, dict):
        for key in defaults:
            val = grouping.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                defaults[key] = val
    return defaults


_GROUPING_DEFAULTS = _load_grouping_defaults()
MAX_GROUP_FILES = _GROUPING_DEFAULTS['max_group_files']
SMALL_DIFF_MAX_GROUP_FILES = _GROUPING_DEFAULTS['small_diff_max_group_files']
SMALL_DIFF_LINE_THRESHOLD = _GROUPING_DEFAULTS['small_diff_line_threshold']
MAX_GROUP_LINES = _GROUPING_DEFAULTS['max_group_lines']
TOP_LEVEL_FIELDS = frozenset(
    {
        'version',
        'repository',
        'round_kind',
        'original_scope',
        'round_scope',
        'added_paths',
        'excluded',
        'scoped_untracked',
        'constraints',
        'groups',
        'acceptance',
    }
)


def valid_path(value):
    return (
        isinstance(value, str)
        and bool(value)
        and '\0' not in value
        and all(part not in ('', '.', '..') for part in value.split('/'))
    )


def validate_path_or_external(value):
    return valid_path(value) or (
        isinstance(value, str)
        and bool(value)
        and '\0' not in value
        and os.path.isabs(value)
    )


def require_path_list(value, label, allow_external=False):
    checker = validate_path_or_external if allow_external else valid_path
    if not isinstance(value, list) or not all(checker(path) for path in value):
        expected = (
            'repository-relative or absolute paths'
            if allow_external
            else 'repository-relative paths'
        )
        raise ValueError(f'invalid {label}: expected {expected}')
    if len(set(value)) != len(value):
        raise ValueError(f'invalid {label}: duplicate paths')
    return set(value)


def load_manifest(path):
    with open(path, encoding='utf-8') as source:
        manifest = json.load(source)
    if not isinstance(manifest, dict):
        raise ValueError(f'invalid manifest: {path}')
    return manifest


def validate_scope(manifest):
    if (
        set(manifest) - {'run'} != TOP_LEVEL_FIELDS
        or type(manifest['version']) is not int
        or manifest['version'] != MANIFEST_VERSION
    ):
        raise ValueError('invalid manifest schema')
    if 'run' in manifest and (
        not isinstance(manifest['run'], str)
        or not manifest['run']
        or '\0' in manifest['run']
    ):
        raise ValueError('invalid run id')
    original = require_path_list(manifest['original_scope'], 'original_scope')
    round_scope = require_path_list(manifest['round_scope'], 'round_scope')
    scoped_untracked = require_path_list(
        manifest['scoped_untracked'], 'scoped_untracked'
    )
    excluded = require_path_list(manifest['excluded'], 'excluded')
    require_path_list(manifest['constraints'], 'constraints', allow_external=True)
    if not original or not round_scope:
        raise ValueError('empty scope')
    added = manifest['added_paths']
    if not isinstance(added, list):
        raise ValueError('invalid added_paths')
    added_paths = set()
    for entry in added:
        if (
            not isinstance(entry, dict)
            or set(entry) != {'path', 'reason'}
            or not valid_path(entry['path'])
        ):
            raise ValueError('invalid added_paths entry')
        if not isinstance(entry['reason'], str) or not entry['reason'].strip():
            raise ValueError(f"added path {entry['path']}: reason required")
        if entry['path'] in added_paths:
            raise ValueError(f"duplicate added path: {entry['path']}")
        added_paths.add(entry['path'])
    if added_paths & original:
        raise ValueError('added path already in original scope')
    if excluded & added_paths:
        raise ValueError(
            f'excluded path also in added paths: {sorted(excluded & added_paths)}'
        )
    if not excluded <= original:
        raise ValueError(
            f'excluded path outside the original scope: {sorted(excluded - original)}'
        )
    if excluded & round_scope:
        raise ValueError(
            f'excluded path inside the round scope: {sorted(excluded & round_scope)}'
        )
    if excluded & scoped_untracked:
        raise ValueError(
            f'excluded path in scoped untracked: {sorted(excluded & scoped_untracked)}'
        )
    if not round_scope <= original | added_paths:
        raise ValueError('round scope exceeds original scope plus added paths')
    if not scoped_untracked <= round_scope:
        raise ValueError('scoped untracked path outside the round scope')
    return original, round_scope, scoped_untracked, added_paths


def parse_diff_arguments(value, paths):
    if (
        not isinstance(value, list)
        or not all(
            isinstance(part, str) and part and '\0' not in part for part in value
        )
        or value[:2] != ['git', 'diff']
        or '--' not in value[2:]
    ):
        raise ValueError('expected git diff with explicit paths')
    separator = value.index('--')
    supplied_paths = value[separator + 1 :]
    if len(supplied_paths) != len(paths) or set(supplied_paths) != set(paths):
        raise ValueError('diff paths must exactly match group paths')
    options = {
        '--find-renames',
        '-M',
        '--cached',
        '--staged',
        '--patch',
        '-p',
        '--no-ext-diff',
        '--no-textconv',
        '--no-color',
        '--no-relative',
    }
    revisions = []
    staged = False
    for part in value[2:separator]:
        if part in options:
            staged |= part in ('--cached', '--staged')
        elif not part.startswith(('-', '^')) and ':' not in part:
            revisions.append(part)
        else:
            raise ValueError('unsupported diff option or revision')
    if len(revisions) > (1 if staged else 2):
        raise ValueError('too many diff revisions')
    if any('..' in revision for revision in revisions):
        if (
            staged
            or len(revisions) != 1
            or not re.fullmatch(
                r'[^.]+(?:\.[^.]+)*\.{2,3}[^.]+(?:\.[^.]+)*', revisions[0]
            )
        ):
            raise ValueError('invalid diff range')
    return staged, revisions


def build_protected_diff_argv(argv, paths, output_options=()):
    staged, revisions = parse_diff_arguments(argv, paths)
    return [
        'git',
        '--no-pager',
        '--literal-pathspecs',
        'diff',
        '--no-ext-diff',
        '--no-textconv',
        '--no-color',
        '--no-relative',
        '--find-renames=50%',
        '--diff-algorithm=myers',
        '--indent-heuristic',
        '--ignore-submodules=none',
        '-l0',
        *output_options,
        *(['--cached'] if staged else []),
        *revisions,
        '--',
        *paths,
    ]


def validate_groups(manifest, round_scope):
    groups = manifest['groups']
    if not isinstance(groups, list) or not groups:
        raise ValueError('invalid groups')
    ids = set()
    assigned = []
    for group in groups:
        if not isinstance(group, dict) or set(group) - {'context_pack'} != {
            'id',
            'paths',
            'original_diff',
            'current_diff',
        }:
            raise ValueError('invalid group schema')
        if 'context_pack' in group:
            pack = group['context_pack']
            if (
                not isinstance(pack, str)
                or not pack
                or '\0' in pack
                or not os.path.isabs(pack)
            ):
                raise ValueError(f"group {group.get('id')}: invalid context_pack path")
        if not isinstance(group['id'], str) or not group['id'].strip():
            raise ValueError('invalid group id')
        if group['id'] in ids:
            raise ValueError(f"duplicate group id: {group['id']}")
        ids.add(group['id'])
        paths = require_path_list(group['paths'], f"group {group['id']} paths")
        if not paths:
            raise ValueError(f"group {group['id']}: empty paths")
        assigned.extend(group['paths'])
        for key in ('original_diff', 'current_diff'):
            try:
                parse_diff_arguments(group[key], paths)
            except ValueError as error:
                raise ValueError(
                    f"group {group['id']}: invalid {key} argv: {error}"
                ) from error
    if len(assigned) != len(set(assigned)):
        raise ValueError('path assigned to more than one group')
    assigned_set = set(assigned)
    unexpected = assigned_set - round_scope
    if unexpected:
        raise ValueError(
            f'assigned paths outside the round scope: {sorted(unexpected)}'
        )
    missing = round_scope - assigned_set
    if missing:
        raise ValueError(f'scoped paths without a group assignment: {sorted(missing)}')
    return ids


def criterion_owners(criterion):
    owner = criterion.get('group')
    if owner is None:
        return []
    if isinstance(owner, str):
        return [owner]
    if isinstance(owner, list) and all(isinstance(gid, str) for gid in owner):
        return owner
    raise ValueError(f"criterion {criterion.get('id')}: unknown owning group")


def group_matches_criterion(criterion, group_id):
    return group_id in criterion_owners(criterion)


def validate_acceptance(manifest, group_ids):
    acceptance = manifest['acceptance']
    if not isinstance(acceptance, list):
        raise ValueError('invalid acceptance')
    ids = set()
    for criterion in acceptance:
        if not isinstance(criterion, dict) or set(criterion) != {
            'id',
            'text',
            'source',
            'group',
            'evidence',
        }:
            raise ValueError('invalid acceptance criterion schema')
        if (
            not isinstance(criterion['id'], str)
            or not criterion['id'].strip()
            or not isinstance(criterion['text'], str)
            or not criterion['text'].strip()
            or not isinstance(criterion['source'], str)
            or not criterion['source'].strip()
        ):
            raise ValueError('invalid acceptance criterion identity')
        if criterion['id'] in ids:
            raise ValueError(f"duplicate criterion id: {criterion['id']}")
        ids.add(criterion['id'])
        owner, evidence = criterion['group'], criterion['evidence']
        owners = criterion_owners(criterion)
        if owner is not None and (
            not owners or not all(gid in group_ids for gid in owners)
        ):
            raise ValueError(f"criterion {criterion['id']}: unknown owning group")
        if len(set(owners)) != len(owners):
            raise ValueError(f"criterion {criterion['id']}: repeated owning group")
        if not isinstance(evidence, list) or not all(
            isinstance(reference, str) and reference.strip() for reference in evidence
        ):
            raise ValueError(
                f"criterion {criterion['id']}: invalid evidence references"
            )
        if owners and evidence:
            raise ValueError(
                f"criterion {criterion['id']}: contradictory assignment and carried evidence"
            )
        if not owners and not evidence:
            raise ValueError(
                f"criterion {criterion['id']}: unowned criterion without carried evidence"
            )
    round_kind = manifest['round_kind']
    if round_kind == 'initial-correctness':
        unassigned = [
            criterion['id'] for criterion in acceptance if criterion['group'] is None
        ]
        if unassigned:
            raise ValueError(
                f'initial correctness round must assign every criterion: {sorted(unassigned)}'
            )
    if round_kind == 'final-style':
        assigned = [
            criterion['id']
            for criterion in acceptance
            if criterion['group'] is not None
        ]
        if assigned:
            raise ValueError(
                f'final style round assigns no correctness criteria: {sorted(assigned)}'
            )


def changed_line_details(root, argv, paths):
    staged, revisions = parse_diff_arguments(argv, paths)
    resolved = []
    for revision in revisions:
        endpoints = re.split(r'(\.{2,3})', revision)
        object_type = 'commit' if '...' in endpoints else 'tree'
        for index in range(0, len(endpoints), 2):
            endpoints[index] = os.fsdecode(
                run_git(
                    root,
                    'rev-parse',
                    '--verify',
                    '--end-of-options',
                    endpoints[index] + '^{' + object_type + '}',
                    text=False,
                )
            ).strip()
        resolved.append(''.join(endpoints))
    try:
        result = subprocess.run(
            build_protected_diff_argv(
                [
                    'git',
                    'diff',
                    *(['--cached'] if staged else []),
                    *resolved,
                    '--',
                    *paths,
                ],
                paths,
                ('--numstat', '-z'),
            ),
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS,
            env=clean_git_env(strip=DIFF_ENV_STRIP),
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f'git diff: timed out after {GIT_SUBPROCESS_TIMEOUT_SECONDS}s'
        ) from error
    if result.returncode != 0:
        raise ValueError(f"git diff: {os.fsdecode(result.stderr).strip()}")
    counts = {}
    renames = []
    records = iter(result.stdout.split(b'\0')[:-1])
    for record in records:
        added, deleted, name = record.split(b'\t', 2)
        if not name:
            old_name, name = next(records), next(records)
            old_path = os.fsdecode(old_name)
            path = os.fsdecode(name)
            if old_path not in paths or path not in paths:
                raise ValueError('rename diff paths must belong to the group')
            renames.append((old_path, path))
        else:
            path = os.fsdecode(name)
            if path not in paths:
                raise ValueError(f'diff returned path outside the group: {path}')
        counts[path] = 0 if added == b'-' else int(added) + int(deleted)
    return counts, renames


def untracked_line_count(root, path):
    full = Path(root) / path
    if full.is_symlink():
        return 0
    return len(full.read_bytes().splitlines())


def effective_max_group_files(total_lines):
    return (
        SMALL_DIFF_MAX_GROUP_FILES
        if total_lines <= SMALL_DIFF_LINE_THRESHOLD
        else MAX_GROUP_FILES
    )


def _check_group_limits(manifest, root, scoped_untracked):
    for group in manifest['groups']:
        per_path, renames = per_path_line_details(
            root, group['current_diff'], scoped_untracked, group['paths']
        )
        total = sum(per_path.values())
        max_files = effective_max_group_files(total)
        if len(group['paths']) > max_files:
            raise ValueError(f"group {group['id']}: more than {max_files} files")
        if total > MAX_GROUP_LINES:
            units = atomic_units(group['paths'], renames)
            if len(units) != 1:
                raise ValueError(
                    f"group {group['id']}: {total} changed lines exceed {MAX_GROUP_LINES}"
                )


def validate_identity(manifest, repo):
    identity = manifest['repository']
    if (
        not isinstance(identity, dict)
        or set(identity) != {'root', 'git_dir'}
        or not all(
            isinstance(identity[key], str)
            and os.path.isabs(identity[key])
            and '\0' not in identity[key]
            for key in ('root', 'git_dir')
        )
    ):
        raise ValueError('invalid repository identity')
    resolved = repository_identity(repo)
    if identity != resolved:
        raise ValueError('manifest repository identity does not match --repo')
    return resolved


def validate_manifest(manifest, repo=None):
    _, round_scope, scoped_untracked, _ = validate_scope(manifest)
    if manifest['round_kind'] not in ROUND_KINDS:
        raise ValueError(f"invalid round_kind: {manifest.get('round_kind')!r}")
    group_ids = validate_groups(manifest, round_scope)
    validate_acceptance(manifest, group_ids)
    if repo is not None:
        resolved = validate_identity(manifest, repo)
        _check_group_limits(manifest, resolved['root'], scoped_untracked)


def render_group(manifest, group_id, manifest_path):
    groups = {group['id']: group for group in manifest['groups']}
    if group_id not in groups:
        raise ValueError(f'unknown group: {group_id}')
    group = groups[group_id]

    packet = {
        'group_id': group_id,
        'manifest_path': str(manifest_path),
        'round_kind': manifest['round_kind'],
        'assigned_paths': group['paths'],
        'original_diff': build_protected_diff_argv(
            group['original_diff'], group['paths']
        ),
        'current_diff': build_protected_diff_argv(
            group['current_diff'], group['paths']
        ),
        'scoped_untracked': [
            path for path in manifest['scoped_untracked'] if path in set(group['paths'])
        ],
        'constraints': manifest['constraints'],
        'criteria': [
            criterion
            for criterion in manifest['acceptance']
            if group_matches_criterion(criterion, group_id)
        ],
        'carried_evidence': [
            criterion
            for criterion in manifest['acceptance']
            if criterion['group'] is None
        ],
    }
    if 'context_pack' in group:
        packet['context_pack'] = group['context_pack']
    return packet


def load_json_arg(raw, label='argument'):
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f'invalid {label} JSON: expected a string')
    text = raw
    origin = ''
    if raw.startswith('@'):
        path = raw[1:]
        origin = f' in {path}'
        try:
            with open(path, encoding='utf-8') as source:
                text = source.read().strip()
        except OSError as error:
            raise ValueError(
                f'cannot read {label} file {path}: {error.strerror or error}'
            ) from error
        except UnicodeError as error:
            raise ValueError(
                f'cannot read {label} file {path}: not valid UTF-8'
            ) from error
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f'invalid {label} JSON{origin}: {error.msg}') from error


def added_entries(value):
    if not isinstance(value, dict):
        raise ValueError('invalid --added: expected an object mapping paths to reasons')
    entries = []
    for path, reason in value.items():
        if not valid_path(path) or not isinstance(reason, str) or not reason.strip():
            raise ValueError(f'invalid --added entry: {path}')
        entries.append({'path': path, 'reason': reason})
    return sorted(entries, key=lambda entry: entry['path'])


def split_listing(listing):
    return {
        path for path in (os.fsdecode(part) for part in listing.split(b'\0')) if path
    }


def listed_paths(root, *arguments):
    return split_listing(run_git(root, *arguments, '-z', text=False))


def untracked_paths(root):
    return listed_paths(root, 'ls-files', '--others', '--exclude-standard')


def head_tree_paths(root):
    try:
        return listed_paths(root, 'ls-tree', '-r', '--name-only', 'HEAD')
    except ValueError:
        return set()


def baseline_tree_paths(root, baseline):
    if baseline in ('--cached', '--staged'):
        return set()
    endpoints = re.split(r'\.{2,3}', baseline, maxsplit=1)
    left = (endpoints[0] or 'HEAD') if len(endpoints) == 2 else endpoints[0]
    try:
        listing = run_git(
            root,
            'ls-tree',
            '-r',
            '--name-only',
            '-z',
            '--end-of-options',
            left,
            text=False,
        )
    except ValueError:
        return set()
    return split_listing(listing)


def require_resolvable_paths(root, paths, untracked, baselines):
    known = head_tree_paths(root) | listed_paths(root, 'ls-files') | untracked
    for baseline in baselines:
        known |= baseline_tree_paths(root, baseline)
    for path in paths:
        if path not in known and not (Path(root) / path).exists():
            raise ValueError(f'scope path does not exist in the repository: {path}')


def per_path_line_details(root, argv, scoped_untracked, paths):
    tracked, renames = changed_line_details(root, argv, paths)
    counts = {
        path: untracked_line_count(root, path)
        if path in scoped_untracked
        else tracked.get(path, 0)
        for path in paths
    }
    return counts, renames


def stripped_test_basename(name):
    stem, separator, extension = name.rpartition('.')
    if not separator:
        stem, extension = name, ''
    if stem.startswith('test_'):
        stripped = stem[len('test_') :]
    elif stem.endswith('_test'):
        stripped = stem[: -len('_test')]
    else:
        return None
    if not stripped:
        return None
    return f'{stripped}.{extension}' if extension else stripped


def _pack_units_lpt(unit_records):
    bins = []
    for unit_lines, unit_paths in sorted(
        unit_records, key=lambda rec: (-rec[0], rec[1][0])
    ):
        if unit_lines > MAX_GROUP_LINES:
            bins.append([unit_lines, list(unit_paths)])
            continue
        best_index = None
        best_lines = None
        for idx, (bin_lines, bin_paths) in enumerate(bins):
            if bin_lines > MAX_GROUP_LINES:
                continue
            combined_lines = bin_lines + unit_lines
            combined_limit = effective_max_group_files(combined_lines)
            if (
                len(bin_paths) + len(unit_paths) <= combined_limit
                and combined_lines <= MAX_GROUP_LINES
            ):
                if best_lines is None or bin_lines < best_lines:
                    best_lines = bin_lines
                    best_index = idx
        if best_index is not None:
            bins[best_index][0] += unit_lines
            bins[best_index][1].extend(unit_paths)
        else:
            bins.append([unit_lines, list(unit_paths)])

    normalized_bins = [sorted(paths) for _, paths in bins]
    normalized_bins.sort(key=lambda paths: paths[0])
    return normalized_bins


def partition_paths(units, counts, balanced=False):
    unit_records = []
    for unit in units:
        unit_paths = [unit] if isinstance(unit, str) else list(unit)
        unit_lines = sum(counts[path] for path in unit_paths)
        unit_limit = effective_max_group_files(unit_lines)
        if len(unit_paths) > unit_limit:
            raise ValueError(
                f'atomic unit has {len(unit_paths)} files, exceeding {unit_limit}'
            )
        unit_records.append((unit_lines, unit_paths))

    if not balanced or len(unit_records) <= 1:
        groups = []
        current = []
        current_lines = 0
        for unit_lines, unit_paths in unit_records:
            combined_lines = current_lines + unit_lines
            combined_limit = effective_max_group_files(combined_lines)
            if current and (
                len(current) + len(unit_paths) > combined_limit
                or combined_lines > MAX_GROUP_LINES
            ):
                groups.append(current)
                current, current_lines = [], 0
            if unit_lines > MAX_GROUP_LINES:
                groups.append(unit_paths)
                continue
            current.extend(unit_paths)
            current_lines += unit_lines
        if current:
            groups.append(current)
        return groups

    return _pack_units_lpt(unit_records)


def directory_parts(path):
    parent = path.rpartition('/')[0]
    return parent.split('/') if parent else []


def common_directory_depth(left, right):
    depth = 0
    for left_part, right_part in zip(directory_parts(left), directory_parts(right)):
        if left_part != right_part:
            break
        depth += 1
    return depth


def atomic_units(paths, renames=()):
    ordered = sorted(paths)
    path_set = set(ordered)
    parent = {path: path for path in ordered}

    def find(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            if left_root < right_root:
                parent[right_root] = left_root
            else:
                parent[left_root] = right_root

    for old_path, new_path in renames:
        if old_path in path_set and new_path in path_set:
            union(old_path, new_path)

    basenames = {path: path.rsplit('/', 1)[-1] for path in ordered}
    stripped = {path: stripped_test_basename(basenames[path]) for path in ordered}
    for path in ordered:
        if stripped[path] is None:
            continue
        candidates = [
            other
            for other in ordered
            if stripped[other] is None and basenames[other] == stripped[path]
        ]
        roots = {find(candidate) for candidate in candidates}
        if len(roots) > 1:
            depths = {
                candidate: common_directory_depth(path, candidate)
                for candidate in candidates
            }
            nearest_depth = max(depths.values())
            nearest = [
                candidate
                for candidate in candidates
                if depths[candidate] == nearest_depth
            ]
            if len({find(candidate) for candidate in nearest}) > 1:
                raise ValueError(
                    f'test file {path} names multiple implementation files: {nearest}'
                )
            candidates = nearest
        if candidates:
            union(path, candidates[0])

    grouped = {}
    for path in ordered:
        grouped.setdefault(find(path), []).append(path)
    return sorted(grouped.values(), key=lambda unit: unit[0])


def auto_group_paths(round_scope, counts, renames=(), balanced=False):
    return partition_paths(
        atomic_units(round_scope, renames), counts, balanced=balanced
    )


def explicit_group_paths(specifications):
    grouped = []
    for specification in specifications:
        identifier, separator, paths = specification.partition('=')
        if not separator or not identifier.strip() or not paths.strip():
            raise ValueError(f'invalid --group specification: {specification}')
        parts = [part.strip() for part in paths.split(',')]
        if any(not part for part in parts):
            raise ValueError(f'invalid --group specification: {specification}')
        grouped.append((identifier, parts))
    return grouped


def owning_groups(identifier, paths, owner_by_path):
    if not isinstance(paths, list) or not paths:
        raise ValueError(f'criterion {identifier}: expected a nonempty paths list')
    owners = []
    for path in paths:
        if not valid_path(path) or path not in owner_by_path:
            raise ValueError(
                f'criterion {identifier}: path outside every group: {path}'
            )
        gid = owner_by_path[path]
        if gid not in owners:
            owners.append(gid)
    return owners[0] if len(owners) == 1 else sorted(owners)


def acceptance_entries(value, grouped):
    if not isinstance(value, list):
        raise ValueError('invalid --acceptance: expected an array of criteria')
    owner_by_path = {
        path: identifier for identifier, paths in grouped for path in paths
    }
    criteria = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError('invalid acceptance criterion')
        criterion = {key: entry.get(key) for key in ('id', 'text', 'source')}
        if any(
            not isinstance(part, str) or not part.strip() for part in criterion.values()
        ):
            raise ValueError('invalid acceptance criterion identity')
        has_group = entry.get('group') is not None
        has_paths = 'paths' in entry
        has_evidence = 'evidence' in entry and entry['evidence'] != []
        bindings = [
            key
            for key, active in (
                ('group', has_group),
                ('paths', has_paths),
                ('evidence', has_evidence),
            )
            if active
        ]
        if not bindings and ('evidence' in entry or 'group' in entry):
            bindings.append('evidence' if 'evidence' in entry else 'group')
        if len(bindings) != 1:
            raise ValueError(
                f"criterion {criterion['id']}: expected one of group, paths, or evidence"
            )
        criterion['group'] = None
        criterion['evidence'] = []
        binding = bindings[0]
        if binding == 'group':
            criterion['group'] = entry['group']
        elif binding == 'paths':
            criterion['group'] = owning_groups(
                criterion['id'], entry['paths'], owner_by_path
            )
        else:
            criterion['evidence'] = entry['evidence']
        criteria.append(criterion)
    return criteria


def resolve_round_scope(arguments, eligible_scope, excluded_set):
    if arguments.round_scope is None:
        return sorted(eligible_scope)
    if arguments.round_kind == 'initial-correctness':
        raise ValueError('initial correctness round cannot narrow --round-scope')
    requested = require_path_list(
        load_json_arg(arguments.round_scope, '--round-scope'), '--round-scope'
    )
    if not requested:
        raise ValueError('empty round scope')
    excluded_overlap = sorted(requested & excluded_set)
    if excluded_overlap:
        raise ValueError(f'excluded path inside --round-scope: {excluded_overlap}')
    outside_eligible = sorted(requested - eligible_scope)
    if outside_eligible:
        raise ValueError(
            f'--round-scope path outside eligible scope: {outside_eligible}'
        )
    return sorted(requested)


def baseline_diff_argv(baseline, paths):
    return ['git', 'diff', baseline, '--', *paths]


def context_pack_paths(specifications, group_ids):
    packs = {}
    for specification in specifications:
        identifier, separator, path = specification.partition('=')
        if not separator or not identifier.strip() or not path or '\0' in path:
            raise ValueError(f'invalid --context-pack specification: {specification}')
        if identifier not in group_ids:
            raise ValueError(f'unknown group for --context-pack: {identifier}')
        if identifier in packs:
            raise ValueError(f'duplicate --context-pack for group: {identifier}')
        packs[identifier] = path
    return packs


def init_manifest(arguments):
    scope = sorted(
        require_path_list(
            load_json_arg(arguments.scope_from, '--scope-from'), '--scope-from'
        )
    )
    added = added_entries(load_json_arg(arguments.added, '--added'))
    excluded = sorted(
        require_path_list(load_json_arg(arguments.exclude, '--exclude'), '--exclude')
    )
    constraints = sorted(
        require_path_list(
            load_json_arg(arguments.constraints, '--constraints'),
            '--constraints',
            allow_external=True,
        )
    )
    acceptance_input = load_json_arg(arguments.acceptance, '--acceptance')
    excluded_set = set(excluded)
    added_paths = {entry['path'] for entry in added}
    if not scope and not added:
        raise ValueError('empty scope')
    if excluded_set & added_paths:
        raise ValueError(
            f'excluded path also in added paths: {sorted(excluded_set & added_paths)}'
        )
    outside_scope = excluded_set - set(scope)
    if outside_scope:
        raise ValueError(f'excluded path outside --scope-from: {sorted(outside_scope)}')
    eligible_scope = (set(scope) | added_paths) - excluded_set
    if not eligible_scope:
        raise ValueError('exclusions empty the scope: every scoped path is generated')
    round_scope = resolve_round_scope(arguments, eligible_scope, excluded_set)
    identity = repository_identity(arguments.repo)
    root = identity['root']
    untracked = untracked_paths(root)
    current_baseline = (
        arguments.current_baseline
        if arguments.current_baseline is not None
        else arguments.baseline
    )
    require_resolvable_paths(
        root,
        sorted(set(scope) | added_paths),
        untracked,
        {arguments.baseline, current_baseline},
    )
    if arguments.auto_groups and arguments.group:
        raise ValueError('expected --group specifications or --auto-groups, not both')
    if arguments.auto_groups:
        scoped_untracked = set(round_scope) & untracked
        counts, renames = per_path_line_details(
            root,
            baseline_diff_argv(current_baseline, round_scope),
            scoped_untracked,
            round_scope,
        )
        grouped = [
            (f'g{index}', paths)
            for index, paths in enumerate(
                auto_group_paths(
                    round_scope,
                    counts,
                    renames,
                    balanced=bool(getattr(arguments, 'balanced_groups', False)),
                ),
                start=1,
            )
        ]
    elif arguments.group:
        grouped = explicit_group_paths(arguments.group)
        if (
            arguments.round_kind != 'initial-correctness'
            and arguments.round_scope is None
        ):
            group_union = {path for _, paths in grouped for path in paths}
            if group_union and group_union <= eligible_scope:
                round_scope = sorted(group_union)
        scoped_untracked = set(round_scope) & untracked
    else:
        raise ValueError('expected --group specifications or --auto-groups')
    packs = context_pack_paths(
        arguments.context_pack, {identifier for identifier, _ in grouped}
    )
    groups = []
    for identifier, paths in grouped:
        group = {
            'id': identifier,
            'paths': list(paths),
            'original_diff': baseline_diff_argv(arguments.baseline, paths),
            'current_diff': baseline_diff_argv(current_baseline, paths),
        }
        if identifier in packs:
            group['context_pack'] = packs[identifier]
        groups.append(group)
    manifest = {
        'version': MANIFEST_VERSION,
        'repository': identity,
        'round_kind': arguments.round_kind,
        'original_scope': scope,
        'round_scope': round_scope,
        'added_paths': added,
        'excluded': excluded,
        'scoped_untracked': sorted(scoped_untracked),
        'constraints': constraints,
        'groups': groups,
        'acceptance': acceptance_entries(acceptance_input, grouped),
    }
    validate_manifest(manifest, root)
    return manifest
