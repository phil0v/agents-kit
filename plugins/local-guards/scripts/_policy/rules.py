import fnmatch
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
from typing import NamedTuple

from .metrics import agents_home
from .shell_parse import resolve_under

SCRIPTS_DIR = Path(__file__).resolve().parents[1]

try:
    import tomllib  # novermin
except ModuleNotFoundError:
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import _tomli as tomllib


class EditTarget(NamedTuple):
    path: str
    old_string: str
    replace_all: bool = False


def default_policy():
    return {
        'secrets': {'enabled': True, 'allow_paths': [], 'extra_patterns': []},
        'destructive_rm': {'enabled': True, 'allow_outside_workspace': False},
        'protected_paths': {'deny_write': [], 'allow_write': []},
        'rules': [],
        'git_root': None,
    }


def _require_bool(table, key, section, default):
    if key not in table:
        return default
    val = table[key]
    if not isinstance(val, bool):
        raise ValueError(f'{section}.{key} must be a boolean')
    return val


def _require_optional_str(table, key, section):
    if key not in table:
        return None
    val = table[key]
    if not isinstance(val, str):
        raise ValueError(f'{section}.{key} must be a string')
    return val


def _require_str_list(table, key, section):
    if key not in table:
        return []
    val = table[key]
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise ValueError(f'{section}.{key} must be a list of strings')
    return list(val)


def _require_table(data, key):
    table = data.get(key)
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ValueError(f'{key} must be a table')
    return table


def _compile_regex(pattern, label):
    try:
        re.compile(pattern)
    except re.error as error:
        raise ValueError(f'invalid {label}: {error}') from error


def _merge_secrets(base_secrets, section):
    base_secrets['enabled'] = _require_bool(
        section, 'enabled', 'secrets', base_secrets['enabled']
    )
    base_secrets['allow_paths'].extend(
        _require_str_list(section, 'allow_paths', 'secrets')
    )
    extra_patterns = _require_str_list(section, 'extra_patterns', 'secrets')
    for idx, pattern in enumerate(extra_patterns):
        _compile_regex(pattern, f'secrets.extra_patterns[{idx}]')
    base_secrets['extra_patterns'].extend(extra_patterns)


def _merge_rule(base_rules, idx, rule):
    if not isinstance(rule, dict):
        raise ValueError(f'rules[{idx}] must be a table')
    if rule.get('action') not in ('allow', 'deny'):
        raise ValueError(f'rules[{idx}].action must be allow or deny')
    for field in ('id', 'match_command_regex', 'match_path_glob', 'reason'):
        _require_optional_str(rule, field, f'rules[{idx}]')
    command_regex = rule.get('match_command_regex')
    if command_regex is not None:
        _compile_regex(command_regex, f'rules[{idx}].match_command_regex')
    if not command_regex and not rule.get('match_path_glob'):
        raise ValueError(
            f'rules[{idx}] must set match_command_regex or match_path_glob'
        )
    base_rules.append(dict(rule))


def _merge_policy(base, path):
    try:
        data = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ValueError(f'malformed guard policy {path}: {error}') from error
    if not isinstance(data, dict):
        raise ValueError(f'guard policy {path} must be a TOML table')

    secrets = _require_table(data, 'secrets')
    if secrets is not None:
        _merge_secrets(base['secrets'], secrets)

    destructive_rm = _require_table(data, 'destructive_rm')
    if destructive_rm is not None:
        base['destructive_rm']['enabled'] = _require_bool(
            destructive_rm,
            'enabled',
            'destructive_rm',
            base['destructive_rm']['enabled'],
        )
        base['destructive_rm']['allow_outside_workspace'] = _require_bool(
            destructive_rm,
            'allow_outside_workspace',
            'destructive_rm',
            base['destructive_rm']['allow_outside_workspace'],
        )

    protected = _require_table(data, 'protected_paths')
    if protected is not None:
        base['protected_paths']['deny_write'].extend(
            _require_str_list(protected, 'deny_write', 'protected_paths')
        )
        base['protected_paths']['allow_write'].extend(
            _require_str_list(protected, 'allow_write', 'protected_paths')
        )

    rules = data.get('rules')
    if rules is not None:
        if not isinstance(rules, list):
            raise ValueError('rules must be an array of tables')
        for idx, rule in enumerate(rules):
            _merge_rule(base['rules'], idx, rule)
    return base


def load_policy(cwd):
    policy = default_policy()
    global_cfg = agents_home() / 'guards.toml'
    if global_cfg.is_file():
        _merge_policy(policy, global_cfg)

    cwd_path = Path(cwd).resolve()
    candidates = []
    git_root = None
    try:
        probe = subprocess.run(
            ['git', '-C', str(cwd_path), 'rev-parse', '--show-toplevel'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            git_root = Path(probe.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        git_root = None

    policy['git_root'] = git_root
    if git_root is not None and git_root != cwd_path:
        candidates.append(git_root / '.agents-guards.toml')
    candidates.append(cwd_path / '.agents-guards.toml')

    seen = set()
    for cfg in candidates:
        resolved = cfg.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if cfg.is_file():
            _merge_policy(policy, cfg)
    return policy


def parse_apply_patch_writes(patch_text):
    lines = patch_text.strip().splitlines()
    if not lines or lines[0] != '*** Begin Patch' or lines[-1] != '*** End Patch':
        raise ValueError('expected an apply_patch patch')
    writes = []
    index = 1
    while index < len(lines) - 1:
        header = lines[index]
        index += 1
        operation, sep, name = header.partition(': ')
        if not sep or operation not in (
            '*** Add File',
            '*** Update File',
            '*** Delete File',
        ):
            raise ValueError(f'invalid patch header: {header}')
        if operation == '*** Delete File':
            writes.append((name, ''))
            continue
        target = name
        if (
            operation == '*** Update File'
            and index < len(lines) - 1
            and lines[index].startswith('*** Move to: ')
        ):
            writes.append((name, ''))
            target = lines[index][13:]
            index += 1
        added_lines = []
        while index < len(lines) - 1 and (
            not lines[index].startswith('*** ') or lines[index] == '*** End of File'
        ):
            line = lines[index]
            index += 1
            if line.startswith('+'):
                added_lines.append(line[1:])
        writes.append((target, '\n'.join(added_lines)))
    return writes


def _extract_antigravity_action(payload):
    tool_call = payload['toolCall']
    if not isinstance(tool_call, dict):
        raise ValueError('toolCall must be an object')
    name = tool_call.get('name', '')
    args = tool_call.get('args') or {}
    if not isinstance(args, dict):
        raise ValueError('toolCall.args must be an object')
    if name == 'run_command':
        cmd = args.get('CommandLine')
        return cmd if isinstance(cmd, str) else None, [], []
    if name == 'write_file' and isinstance(args.get('Path'), str):
        return None, [(args['Path'], str(args.get('Content', '')))], []
    if name == 'edit_file' and isinstance(args.get('Path'), str):
        if isinstance(args.get('Replacement'), str):
            text = args['Replacement']
        elif isinstance(args.get('Edits'), list):
            text = '\n'.join(
                str(item.get('Replacement', ''))
                for item in args['Edits']
                if isinstance(item, dict)
            )
        else:
            text = ''
        return None, [(args['Path'], text)], _antigravity_edit_targets(args)
    return None, [], []


def _antigravity_edit_targets(args):
    if isinstance(args.get('Target'), str):
        return [EditTarget(args['Path'], args['Target'])]
    if isinstance(args.get('Edits'), list):
        return [
            EditTarget(args['Path'], item['Target'])
            for item in args['Edits']
            if isinstance(item, dict) and isinstance(item.get('Target'), str)
        ]
    return []


def _extract_pi_action(payload):
    name = payload.get('toolName', '')
    inp = payload.get('input') if isinstance(payload.get('input'), dict) else payload
    if name == 'bash':
        cmd = inp.get('command')
        return cmd if isinstance(cmd, str) else None, [], []
    if name == 'write' and isinstance(inp.get('path'), str):
        return None, [(inp['path'], str(inp.get('content', '')))], []
    if name == 'edit' and isinstance(inp.get('path'), str):
        text = inp.get('newText')
        if not isinstance(text, str):
            text = inp.get('replacement', '')
        old = inp.get('oldText')
        edits = [EditTarget(inp['path'], old)] if isinstance(old, str) else []
        return None, [(inp['path'], str(text))], edits
    return None, [], []


def _extract_claude_codex_action(payload):
    tool_name = payload.get('tool_name', '')
    tool_input = payload.get('tool_input')
    if tool_input is None:
        if isinstance(payload.get('command'), str):
            tool_input = {'command': payload['command']}
        else:
            tool_input = {}
    if not isinstance(tool_input, dict):
        raise ValueError('tool_input must be an object')

    if tool_name == 'Write' or ('file_path' in tool_input and 'content' in tool_input):
        file_path = tool_input.get('file_path')
        if isinstance(file_path, str):
            return None, [(file_path, str(tool_input.get('content', '')))], []
    if tool_name == 'Edit' or (
        'file_path' in tool_input and 'new_string' in tool_input
    ):
        file_path = tool_input.get('file_path')
        if isinstance(file_path, str):
            old = tool_input.get('old_string')
            edits = (
                [EditTarget(file_path, old, bool(tool_input.get('replace_all')))]
                if isinstance(old, str)
                else []
            )
            return (
                None,
                [(file_path, str(tool_input.get('new_string', '')))],
                edits,
            )
    if isinstance(tool_input.get('command'), str):
        raw_cmd = tool_input['command']
        stripped_cmd = raw_cmd.strip()
        if tool_name == 'apply_patch' or stripped_cmd.startswith('*** Begin Patch'):
            return None, parse_apply_patch_writes(stripped_cmd), []
        return raw_cmd, [], []
    return None, [], []


def extract_action(payload):
    raw_cwd = payload.get('cwd')
    if raw_cwd is not None and not isinstance(raw_cwd, str):
        raise ValueError('cwd must be a string')
    cwd = Path(raw_cwd or os.getcwd()).resolve()

    if 'toolCall' in payload:
        command, writes, edits = _extract_antigravity_action(payload)
    elif 'toolName' in payload:
        command, writes, edits = _extract_pi_action(payload)
    else:
        command, writes, edits = _extract_claude_codex_action(payload)
    return cwd, command, writes, edits


def resolve_path_info(raw_path, cwd, git_root=None):
    raw_slash = raw_path.replace('\\', '/')
    normalized_raw = posixpath.normpath(raw_slash)
    cwd_resolved = Path(cwd).resolve()
    resolved = resolve_under(cwd_resolved, raw_slash)
    if git_root is not None and resolved.is_relative_to(git_root):
        rel = posixpath.normpath(resolved.relative_to(git_root).as_posix())
        return rel, [rel]
    if resolved.is_relative_to(cwd_resolved):
        rel = posixpath.normpath(resolved.relative_to(cwd_resolved).as_posix())
        return rel, [rel]
    resolved_norm = posixpath.normpath(resolved.as_posix())
    candidates = [resolved_norm]
    if normalized_raw.startswith('/') and normalized_raw != resolved_norm:
        candidates.append(normalized_raw)
    display = normalized_raw if normalized_raw.startswith('/') else resolved_norm
    return display, candidates


def _match_segments(path_parts, pat_parts):
    collapsed = []
    for part in pat_parts:
        if part == '**' and collapsed and collapsed[-1] == '**':
            continue
        collapsed.append(part)
    pat_parts = collapsed
    path_count = len(path_parts)
    pattern_count = len(pat_parts)
    dp = [[False] * (path_count + 1) for _ in range(pattern_count + 1)]
    dp[pattern_count][path_count] = True
    for pattern_index in range(pattern_count - 1, -1, -1):
        if pat_parts[pattern_index] == '**':
            dp[pattern_index][path_count] = dp[pattern_index + 1][path_count]
            for segment_index in range(path_count - 1, -1, -1):
                dp[pattern_index][segment_index] = (
                    dp[pattern_index + 1][segment_index]
                    or dp[pattern_index][segment_index + 1]
                )
        else:
            for segment_index in range(path_count - 1, -1, -1):
                if fnmatch.fnmatch(path_parts[segment_index], pat_parts[pattern_index]):
                    dp[pattern_index][segment_index] = dp[pattern_index + 1][
                        segment_index + 1
                    ]
    return dp[0][0]


def glob_matches(candidates, pattern):
    if not pattern:
        return False
    if '/' not in pattern:
        if pattern == '**':
            return True
        return any(
            fnmatch.fnmatch(cand.rsplit('/', 1)[-1], pattern) for cand in candidates
        )
    pat_parts = pattern.split('/')
    return any(_match_segments(cand.split('/'), pat_parts) for cand in candidates)


def check_protected_paths(writes, cwd, cfg, git_root=None):
    deny_patterns = cfg.get('deny_write', [])
    allow_patterns = cfg.get('allow_write', [])
    if not deny_patterns or not writes:
        return None
    for raw_path, _ in writes:
        rel_path, candidates = resolve_path_info(raw_path, cwd, git_root)
        if any(glob_matches(candidates, pattern) for pattern in allow_patterns):
            continue
        for pattern in deny_patterns:
            if glob_matches(candidates, pattern):
                return (
                    f"local-guards: write to protected path '{rel_path}' "
                    f"is denied by pattern '{pattern}'"
                )
    return None


def check_custom_rules(command, writes, cwd, rules, git_root=None):
    for rule in rules:
        command_regex = rule.get('match_command_regex')
        path_glob = rule.get('match_path_glob')
        if command_regex is not None:
            try:
                if not command or not re.search(command_regex, command):
                    continue
            except re.error as error:
                raise ValueError(
                    f'invalid rule match_command_regex: {error}'
                ) from error
        if path_glob is not None:
            if not any(
                glob_matches(resolve_path_info(raw_path, cwd, git_root)[1], path_glob)
                for raw_path, _ in writes
            ):
                continue
        if rule['action'] == 'allow':
            return None
        reason = (
            rule.get('reason')
            or f"denied by custom guard rule '{rule.get('id', 'unnamed')}'"
        )
        return f'local-guards: {reason}'
    return None


_EDIT_QUOTE_FOLD = str.maketrans(
    {'\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"'}
)


def _normalize_edit_text(text):
    return text.replace('\r\n', '\n').translate(_EDIT_QUOTE_FOLD)


def _edit_match_count(data, old_string):
    count = data.count(old_string.encode('utf-8'))
    if count:
        return count
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    return _normalize_edit_text(text).count(_normalize_edit_text(old_string))


def check_edit_freshness(edits, cwd):
    for target in edits:
        if not target.old_string:
            continue
        try:
            data = resolve_under(cwd, target.path).read_bytes()
        except OSError:
            continue
        count = _edit_match_count(data, target.old_string)
        if count is None or count == 1 or (count > 1 and target.replace_all):
            continue
        if count == 0:
            return f'local-guards: stale edit target: read {target.path} first'
        return (
            f'local-guards: ambiguous edit target: {count} matches; '
            'pass replace_all or a longer old_string'
        )
    return None
