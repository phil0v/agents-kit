import ast
import builtins
from dataclasses import dataclass
import functools
import importlib.machinery
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Union


def resolve_under(base: Union[str, Path], raw_path: Union[str, Path]) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate.resolve()
    return (Path(base) / candidate).resolve()


PYTHON_HEREDOC_HEADER = re.compile(
    r"""[ \t]*python3[ \t]+-[ \t]+<<[ \t]*(?P<quote>['"])(?P<delimiter>[a-zA-Z_][a-zA-Z_0-9]*)(?P=quote)[ \t]*"""
)
PYTHON_HEREDOC_DIFF_COMMAND = re.compile(
    r'git[ \t]+diff[ \t]+--check|diff[ \t]+-u(?:[ \t]+[a-zA-Z0-9./_][a-zA-Z0-9./_-]*){2}'
)
PYTHON_HEREDOC_GUARDED_WORD = re.compile(
    r'(?<![\w-])(?:git-)?(?:push|send-pack|http-push|receive-pack|merge|rebase|branch)(?![\w-])'
)
PYTHON_HEREDOC_NODES = {
    ast.Add,
    ast.Assert,
    ast.Assign,
    ast.Attribute,
    ast.AugAssign,
    ast.BinOp,
    ast.BoolOp,
    ast.Call,
    ast.Compare,
    ast.Constant,
    ast.Dict,
    ast.Eq,
    ast.Expr,
    ast.For,
    ast.FormattedValue,
    ast.FunctionDef,
    ast.GeneratorExp,
    ast.Global,
    ast.If,
    ast.IfExp,
    ast.Import,
    ast.ImportFrom,
    ast.In,
    ast.JoinedStr,
    ast.List,
    ast.ListComp,
    ast.Load,
    ast.Module,
    ast.Name,
    ast.Not,
    ast.NotEq,
    ast.NotIn,
    ast.Or,
    ast.And,
    ast.Return,
    ast.Slice,
    ast.Store,
    ast.Subscript,
    ast.Tuple,
    ast.UnaryOp,
    ast.alias,
    ast.arg,
    ast.arguments,
    ast.comprehension,
    ast.keyword,
}
PYTHON_HEREDOC_CALLS = {'Path', 'len', 'print', 'str', 'range'}
PYTHON_HEREDOC_METHODS = {
    'count',
    'exists',
    'find',
    'findall',
    'index',
    'join',
    'read_text',
    'replace',
    'split',
    'splitlines',
    'strip',
    'write_text',
}
PYTHON_HEREDOC_ATTRIBUTES = PYTHON_HEREDOC_METHODS | {'M', 'MULTILINE', 'Path'}
PYTHON_HEREDOC_UNSAFE_BUILTINS = set(vars(builtins)) - PYTHON_HEREDOC_CALLS
PYTHON_PATH_ENV = {
    'PYTHONCASEOK',
    'PYTHONHOME',
    'PYTHONINSPECT',
    'PYTHONPATH',
    'PYTHONPLATLIBDIR',
    'PYTHONPYCACHEPREFIX',
    'PYTHONSTARTUP',
    'PYTHONUSERBASE',
    'PYTHONWARNINGS',
}


def stdlib_can_be_shadowed(cwd: Union[str, Path]) -> bool:
    if any(os.environ.get(name) for name in PYTHON_PATH_ENV):
        return True

    cwd_str = str(cwd)
    finder = importlib.machinery.PathFinder
    stdlib_path = sysconfig.get_path('stdlib')
    platstdlib = sysconfig.get_path('platstdlib')
    stdlib_search_paths = list(
        dict.fromkeys(
            path
            for base in (stdlib_path, platstdlib)
            if base
            for path in (base, os.path.join(base, 'lib-dynload'))
        )
    )
    stdlib_names = set(getattr(sys, 'stdlib_module_names', ())) | set(
        sys.builtin_module_names
    )
    for entry in os.listdir(cwd_str):
        name = entry.partition('.')[0]
        if not name or finder.find_spec(name, [cwd_str]) is None:
            continue
        if (
            name in stdlib_names
            or name in {'sitecustomize', 'usercustomize'}
            or finder.find_spec(name, stdlib_search_paths) is not None
        ):
            return True
    return False


def text_edit_body(body: str) -> bool:
    tree = ast.parse(body)
    functions = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
    }
    for node in ast.walk(tree):
        if type(node) not in PYTHON_HEREDOC_NODES:
            return False
        if isinstance(node, ast.Name) and (
            node.id.startswith('_') or node.id in PYTHON_HEREDOC_UNSAFE_BUILTINS
        ):
            return False
        if isinstance(node, ast.Import) and any(
            name.name not in ('pathlib', 're') for name in node.names
        ):
            return False
        if isinstance(node, ast.ImportFrom) and (
            node.level
            or node.module != 'pathlib'
            or any(name.name != 'Path' for name in node.names)
        ):
            return False
        if (
            isinstance(node, ast.Attribute)
            and node.attr not in PYTHON_HEREDOC_ATTRIBUTES
        ):
            return False
        if isinstance(node, ast.Call):
            target = node.func
            if isinstance(target, ast.Name) and target.id in (
                PYTHON_HEREDOC_CALLS | functions
            ):
                continue
            if isinstance(target, ast.Attribute) and target.attr in (
                PYTHON_HEREDOC_METHODS | {'Path'}
            ):
                continue
            return False
    return True


def shell_suffix(command: str, cwd: Union[str, Path]) -> Optional[str]:
    header, _, remainder = command.partition('\n')
    match = PYTHON_HEREDOC_HEADER.fullmatch(header)
    if match is None:
        return None

    lines = remainder.split('\n')
    delimiter = match['delimiter']
    if delimiter not in lines:
        return None

    end = lines.index(delimiter)
    body = '\n'.join(lines[:end])
    suffix = '\n'.join(lines[end + 1 :]).strip()
    if suffix and PYTHON_HEREDOC_DIFF_COMMAND.fullmatch(suffix) is None:
        return None
    if PYTHON_HEREDOC_GUARDED_WORD.search(body):
        return None
    try:
        if text_edit_body(body) and not stdlib_can_be_shadowed(cwd):
            return suffix
    except (OSError, SyntaxError, ValueError, RecursionError):
        pass
    return None


_SHELL_KEYWORDS = frozenset(
    {
        'then',
        'do',
        'else',
        'elif',
        'if',
        'fi',
        'done',
        'esac',
        'while',
        'until',
        'time',
        '!',
        '{',
        '}',
    }
)
_CMD_START_KEYWORDS = frozenset(
    {'then', 'do', 'else', 'elif', 'if', '!', '{', 'time', 'while', 'until'}
)
_EXEC_VALUE_OPTS = frozenset({'-a'})
_SUDO_VALUE_OPTS = frozenset(
    {
        '-u',
        '-g',
        '-C',
        '-D',
        '-h',
        '-p',
        '-r',
        '-t',
        '-T',
        '-U',
        '-R',
        '--user',
        '--group',
        '--close-from',
        '--chdir',
        '--host',
        '--prompt',
        '--role',
        '--type',
        '--command-timeout',
        '--other-user',
        '--chroot',
    }
)
_ENV_VALUE_OPTS = frozenset({'-u', '-C', '-S', '--unset', '--chdir', '--split-string'})
_TIMEOUT_VALUE_OPTS = frozenset({'-k', '-s', '--kill-after', '--signal'})
_PWD_TOKEN_RE = re.compile(r'\$(?:\{PWD\}|PWD(?![A-Za-z0-9_]))')
_SHELL_C_NAMES = frozenset({'sh', 'bash', 'zsh', 'dash', 'ksh'})
_SHELL_VALUE_LONG_OPTS = frozenset({'--rcfile', '--init-file'})
_ANSI_C_ESCAPES = {
    'a': '\a',
    'b': '\b',
    'e': '\x1b',
    'E': '\x1b',
    'f': '\f',
    'n': '\n',
    'r': '\r',
    't': '\t',
    'v': '\v',
    '\\': '\\',
    "'": "'",
    '"': '"',
    '?': '?',
}
_REDIR_OPS_3 = ('&>>', '<<<', '<<-')
_REDIR_OPS_2 = ('&>', '>>', '<<', '<>', '>&', '<&', '>|')
_REDIR_OPS_1 = ('<', '>')


def _read_single_quoted(command, idx):
    end = command.find("'", idx + 1)
    if end == -1:
        raise ValueError('No closing quotation')
    return command[idx + 1 : end], end + 1


def _read_digits(text, start, max_digits, valid_chars):
    end = min(len(text), start + max_digits)
    pos = start
    while pos < end and text[pos] in valid_chars:
        pos += 1
    return text[start:pos], pos


def _read_ansi_c_quoted(command, idx):
    out = []
    i = idx + 2
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "'":
            return ''.join(out), i + 1
        if ch != '\\':
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            raise ValueError('No closing quotation')
        esc = command[i]
        if esc in _ANSI_C_ESCAPES:
            out.append(_ANSI_C_ESCAPES[esc])
            i += 1
            continue
        if esc == 'x':
            digits, next_i = _read_digits(command, i + 1, 2, '0123456789abcdefABCDEF')
            if digits:
                out.append(chr(int(digits, 16)))
                i = next_i
            else:
                out.append('\\x')
                i += 1
            continue
        if esc in ('u', 'U'):
            max_digits = 4 if esc == 'u' else 8
            digits, next_i = _read_digits(
                command, i + 1, max_digits, '0123456789abcdefABCDEF'
            )
            if digits:
                codepoint = int(digits, 16)
                if codepoint > 0x10FFFF:
                    raise ValueError('Invalid unicode escape')
                out.append(chr(codepoint))
                i = next_i
            else:
                out.append('\\' + esc)
                i += 1
            continue
        if esc in '01234567':
            extra, next_i = _read_digits(command, i + 1, 2, '01234567')
            out.append(chr(int(esc + extra, 8) & 0xFF))
            i = next_i
            continue
        if esc == 'c':
            if i + 1 >= n:
                raise ValueError('No closing quotation')
            ctrl_ch = command[i + 1]
            out.append(chr(127) if ctrl_ch == '?' else chr(ord(ctrl_ch.upper()) & 0x1F))
            i += 2
            continue
        out.append('\\' + esc)
        i += 1
    raise ValueError('No closing quotation')


def _read_backtick(command, idx, in_double=False):
    raw = ['`']
    inner = []
    i = idx + 1
    n = len(command)
    escapables = ('\\', '`', '$', '"') if in_double else ('\\', '`', '$')
    while i < n:
        ch = command[i]
        if ch == '\\' and i + 1 < n:
            nxt = command[i + 1]
            raw.append(ch)
            raw.append(nxt)
            if nxt == '\n':
                pass
            elif nxt in escapables:
                inner.append(nxt)
            else:
                inner.append(ch)
                inner.append(nxt)
            i += 2
            continue
        raw.append(ch)
        if ch == '`':
            return ''.join(raw), i + 1, ''.join(inner)
        inner.append(ch)
        i += 1
    raise ValueError('No closing backtick')


def _new_case_frame(body_depth):
    return {
        'state': 'expect_word',
        'body_depth': body_depth,
        'leading_paren': False,
        'pat_parens': 0,
        'has_pattern': False,
        'expecting_alt': False,
    }


def _reset_case_pattern(frame):
    frame['state'] = 'expect_pattern'
    frame['leading_paren'] = False
    frame['pat_parens'] = 0
    frame['has_pattern'] = False
    frame['expecting_alt'] = False


def _reject_case_states(case_stack, states):
    top = case_stack[-1] if case_stack else None
    if top is not None and top['state'] in states:
        raise ValueError('Invalid case syntax')
    return top


def _advance_case_word(case_stack, word, is_unquoted, sep_ch, depth, cmd_state):
    top = case_stack[-1] if case_stack else None
    if top is not None and top['state'] == 'expect_word':
        if sep_ch in (';', '&', '|', '(', ')', '<', '>'):
            raise ValueError('Invalid case syntax')
        top['state'] = 'expect_in'
        return cmd_state
    if top is not None and top['state'] == 'expect_in':
        if not is_unquoted or word != 'in' or sep_ch in (';', '&', '|', ')', '<', '>'):
            raise ValueError('Invalid case syntax')
        _reset_case_pattern(top)
        return cmd_state
    if top is not None and top['state'] == 'expect_pattern':
        if (
            is_unquoted
            and word == 'esac'
            and not top['has_pattern']
            and not top['leading_paren']
        ):
            if sep_ch in ('|', '('):
                raise ValueError('Invalid case syntax')
            case_stack.pop()
            return 'arg'
        top['has_pattern'] = True
        top['expecting_alt'] = False
        return cmd_state
    if cmd_state == 'after_time' and is_unquoted and word == '-p':
        return 'cmd'
    if cmd_state == 'func_name':
        if is_unquoted and word not in _SHELL_KEYWORDS and word != 'function':
            return 'func_body'
        return 'arg'
    at_cmd_pos = cmd_state in ('cmd', 'after_time', 'func_open_paren', 'func_body')
    if at_cmd_pos and is_unquoted:
        if word == 'case':
            if sep_ch in (';', '&', '|', '(', ')', '<', '>'):
                raise ValueError('Invalid case syntax')
            case_stack.append(_new_case_frame(depth))
            return 'arg'
        if word == 'esac' and top is not None and depth == top['body_depth']:
            case_stack.pop()
            return 'arg'
        if word == 'time':
            return 'after_time'
        if word == 'function':
            return 'func_name'
        if word in _CMD_START_KEYWORDS:
            return 'cmd'
        if word not in _SHELL_KEYWORDS:
            return 'after_cmd_word'
    return 'arg'


def _new_subst_state():
    return {
        'out': ['$('],
        'depth': 1,
        'quote_mode': None,
        'case_stack': [],
        'word_chars': [],
        'has_word': False,
        'word_quoted': False,
        'last_unquoted_ch': None,
        'cmd_state': 'cmd',
        'expecting_redir_target': False,
    }


def _mark_subst_non_keyword(state):
    state['has_word'] = True
    state['word_quoted'] = True
    state['last_unquoted_ch'] = None
    case_stack = state['case_stack']
    if case_stack and case_stack[-1]['state'] == 'expect_pattern':
        case_stack[-1]['expecting_alt'] = False


def _flush_subst_word(state, sep_ch=None):
    if not state['has_word']:
        return
    word = ''.join(state['word_chars'])
    is_unquoted = not state['word_quoted']
    state['word_chars'].clear()
    state['has_word'] = False
    state['word_quoted'] = False
    state['last_unquoted_ch'] = None
    if state['expecting_redir_target']:
        state['expecting_redir_target'] = False
        return
    state['cmd_state'] = _advance_case_word(
        state['case_stack'],
        word,
        is_unquoted,
        sep_ch,
        state['depth'],
        state['cmd_state'],
    )


def _handle_subst_quote_mode(state, command, i, n, nesting):
    ch = command[i]
    mode = state['quote_mode']
    if mode == 'single':
        state['out'].append(ch)
        if ch == "'":
            state['quote_mode'] = None
        return i + 1
    if mode == 'ansi_c':
        if ch == '\\' and i + 1 < n:
            state['out'].extend((ch, command[i + 1]))
            return i + 2
        state['out'].append(ch)
        if ch == "'":
            state['quote_mode'] = None
        return i + 1
    if ch == '\\' and i + 1 < n:
        state['out'].extend((ch, command[i + 1]))
        return i + 2
    if command.startswith('$(', i):
        chunk, next_i = _read_command_substitution(command, i, nesting + 1)
        state['out'].append(chunk)
        return next_i
    if ch == '`':
        chunk, next_i, _ = _read_backtick(command, i, in_double=True)
        state['out'].append(chunk)
        return next_i
    state['out'].append(ch)
    if ch == '"':
        state['quote_mode'] = None
    return i + 1


def _handle_subst_escape_or_quote(state, command, i, n, idx, nesting):
    ch = command[i]
    if ch == '\\' and i + 1 < n:
        nxt = command[i + 1]
        state['out'].extend((ch, nxt))
        if nxt != '\n':
            _mark_subst_non_keyword(state)
        return i + 2
    if command.startswith("$'", i):
        _mark_subst_non_keyword(state)
        state['out'].append("$'")
        state['quote_mode'] = 'ansi_c'
        return i + 2
    if command.startswith('$(', i):
        _mark_subst_non_keyword(state)
        chunk, next_i = _read_command_substitution(command, i, nesting + 1)
        state['out'].append(chunk)
        return next_i
    if ch == '`':
        _mark_subst_non_keyword(state)
        chunk, next_i, _ = _read_backtick(command, i)
        state['out'].append(chunk)
        return next_i
    if (
        ch == '#'
        and not state['has_word']
        and (i == idx + 2 or command[i - 1] in ' \t\n;()&|')
    ):
        newline_pos = command.find('\n', i)
        if newline_pos == -1:
            raise ValueError('No closing command substitution')
        state['out'].append(command[i:newline_pos])
        return newline_pos
    if ch in ("'", '"'):
        _mark_subst_non_keyword(state)
        state['quote_mode'] = 'single' if ch == "'" else 'double'
        state['out'].append(ch)
        return i + 1
    return None


def _handle_case_open_paren(state):
    case_stack = state['case_stack']
    top = case_stack[-1] if case_stack else None
    if top is not None and top['state'] in ('expect_word', 'expect_in'):
        _flush_subst_word(state, '(')
        top = case_stack[-1]
    if top is not None and top['state'] == 'expect_pattern':
        if (
            not top['has_pattern']
            and not top['leading_paren']
            and not state['has_word']
        ):
            top['leading_paren'] = True
            top['expecting_alt'] = False
        elif state['last_unquoted_ch'] in ('@', '*', '+', '?', '!'):
            top['pat_parens'] += 1
            top['has_pattern'] = True
            top['expecting_alt'] = False
            state['word_chars'].append('(')
            state['has_word'] = True
            state['last_unquoted_ch'] = None
        else:
            raise ValueError('Unsupported parenthesis in case pattern')
        state['out'].append('(')
        return
    _flush_subst_word(state, '(')
    state['depth'] += 1
    state['cmd_state'] = (
        'func_open_paren'
        if state['cmd_state'] in ('after_cmd_word', 'func_body')
        else 'cmd'
    )
    state['expecting_redir_target'] = False
    state['out'].append('(')


def _handle_case_close_paren(state):
    case_stack = state['case_stack']
    top = case_stack[-1] if case_stack else None
    if top is not None and top['state'] == 'expect_pattern' and top['pat_parens'] > 0:
        top['pat_parens'] -= 1
        top['has_pattern'] = True
        top['expecting_alt'] = False
        state['word_chars'].append(')')
        state['has_word'] = True
        state['last_unquoted_ch'] = None
        state['out'].append(')')
        return False
    _flush_subst_word(state, ')')
    top = _reject_case_states(case_stack, ('expect_word', 'expect_in'))
    if top is not None and top['state'] == 'expect_pattern':
        if not top['has_pattern'] or top['expecting_alt']:
            raise ValueError('Invalid case pattern')
        top['state'] = 'in_body'
        top['body_depth'] = state['depth']
        state['cmd_state'] = 'cmd'
        state['expecting_redir_target'] = False
        state['out'].append(')')
        return False
    if top is not None and state['depth'] <= top['body_depth']:
        raise ValueError('Unclosed case statement in command substitution')
    state['depth'] -= 1
    state['cmd_state'] = (
        'func_body' if state['cmd_state'] == 'func_open_paren' else 'arg'
    )
    state['expecting_redir_target'] = False
    state['out'].append(')')
    return state['depth'] == 0


def _handle_case_separator(state, command, i):
    ch = command[i]
    case_stack = state['case_stack']
    top = case_stack[-1] if case_stack else None
    if (
        ch == '|'
        and top is not None
        and top['state'] == 'expect_pattern'
        and top['pat_parens'] > 0
    ):
        state['word_chars'].append('|')
        state['has_word'] = True
        state['last_unquoted_ch'] = None
        state['out'].append('|')
        return i + 1
    _flush_subst_word(state, ch)
    if ch == '|':
        top = _reject_case_states(case_stack, ('expect_word', 'expect_in'))
        if top is not None and top['state'] == 'expect_pattern':
            if not top['has_pattern'] or top['expecting_alt']:
                raise ValueError('Invalid case pattern')
            top['expecting_alt'] = True
            state['out'].append('|')
            return i + 1
        op = '||' if command.startswith('||', i) else '|'
    elif ch == ';':
        top = _reject_case_states(
            case_stack, ('expect_word', 'expect_in', 'expect_pattern')
        )
        if (
            top is not None
            and top['state'] == 'in_body'
            and state['depth'] == top['body_depth']
        ):
            for sep in (';;&', ';;', ';&'):
                if command.startswith(sep, i):
                    _reset_case_pattern(top)
                    state['out'].append(sep)
                    state['cmd_state'] = 'cmd'
                    state['expecting_redir_target'] = False
                    return i + len(sep)
        op = ';'
    else:
        _reject_case_states(case_stack, ('expect_word', 'expect_in', 'expect_pattern'))
        op = '&&' if command.startswith('&&', i) else '&'
    state['out'].append(op)
    state['cmd_state'] = 'cmd'
    state['expecting_redir_target'] = False
    return i + len(op)


def _match_redirection_op(command, pos):
    for ops in (_REDIR_OPS_3, _REDIR_OPS_2, _REDIR_OPS_1):
        for op in ops:
            if command.startswith(op, pos):
                return op
    return None


def _handle_subst_redirection(state, command, i):
    case_stack = state['case_stack']
    top = case_stack[-1] if case_stack else None
    if (
        state['has_word']
        and not state['word_quoted']
        and not state['expecting_redir_target']
        and ''.join(state['word_chars']).isdigit()
        and (top is None or top['state'] == 'in_body')
    ):
        state['word_chars'].clear()
        state['has_word'] = False
        state['last_unquoted_ch'] = None
    else:
        _flush_subst_word(state, command[i])
    _reject_case_states(case_stack, ('expect_word', 'expect_in', 'expect_pattern'))
    op = _match_redirection_op(command, i)
    state['out'].append(op)
    state['expecting_redir_target'] = True
    if state['cmd_state'] == 'func_open_paren':
        state['cmd_state'] = 'cmd'
    return i + len(op)


def _append_subst_char(state, ch):
    state['word_chars'].append(ch)
    state['has_word'] = True
    state['last_unquoted_ch'] = ch
    case_stack = state['case_stack']
    if case_stack and case_stack[-1]['state'] == 'expect_pattern':
        case_stack[-1]['expecting_alt'] = False
    state['out'].append(ch)


def _read_command_substitution(command, idx, nesting=0):
    if nesting > 20:
        raise ValueError('Command substitution nesting depth exceeded')
    state = _new_subst_state()
    i = idx + 2
    n = len(command)
    while i < n:
        if state['quote_mode'] is not None:
            i = _handle_subst_quote_mode(state, command, i, n, nesting)
            continue
        next_i = _handle_subst_escape_or_quote(state, command, i, n, idx, nesting)
        if next_i is not None:
            i = next_i
            continue
        ch = command[i]
        if ch in ' \t\r\n':
            _flush_subst_word(state, ch)
            if ch == '\n' and (
                not state['case_stack'] or state['case_stack'][-1]['state'] == 'in_body'
            ):
                state['cmd_state'] = 'cmd'
                state['expecting_redir_target'] = False
            state['out'].append(ch)
            i += 1
            continue
        if ch == '(':
            _handle_case_open_paren(state)
            i += 1
            continue
        if ch == ')':
            closed = _handle_case_close_paren(state)
            i += 1
            if closed:
                return ''.join(state['out']), i
            continue
        if (ch == '&' and command.startswith('&>', i)) or ch in '<>':
            i = _handle_subst_redirection(state, command, i)
            continue
        if ch in '|;&':
            i = _handle_case_separator(state, command, i)
            continue
        _append_subst_char(state, ch)
        i += 1
    raise ValueError('No closing command substitution')


def _read_double_quoted(command, idx):
    out = []
    subs = []
    i = idx + 1
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == '"':
            return ''.join(out), i + 1, subs
        if ch == '\\' and i + 1 < n:
            nxt = command[i + 1]
            if nxt == '\n':
                i += 2
                continue
            if nxt in '"\\$`':
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            i += 1
            continue
        if ch == '$' and i + 1 < n and command[i + 1] == '(':
            chunk, i = _read_command_substitution(command, i)
            out.append(chunk)
            subs.append(chunk[2:-1])
            continue
        if ch == '`':
            chunk, i, inner = _read_backtick(command, i, in_double=True)
            out.append(chunk)
            subs.append(inner)
            continue
        out.append(ch)
        i += 1
    raise ValueError('No closing quotation')


def _lex_shell_command(command):
    segments = []
    current = []
    seg_substitutions = []
    buf = []
    has_token = False
    token_was_quoted = False
    expecting_redir_target = False
    i = 0
    n = len(command)

    def flush_token():
        nonlocal has_token, token_was_quoted, expecting_redir_target
        if has_token or buf:
            tok = ''.join(buf)
            buf.clear()
            has_token = False
            token_was_quoted = False
            if expecting_redir_target:
                expecting_redir_target = False
            else:
                current.append(tok)

    def flush_segment():
        nonlocal current, seg_substitutions
        flush_token()
        if expecting_redir_target:
            raise ValueError('Missing redirection target')
        if current or seg_substitutions:
            segments.append((current, seg_substitutions))
            current = []
            seg_substitutions = []

    while i < n:
        ch = command[i]
        if ch in ' \t\r':
            flush_token()
            i += 1
            continue
        if ch in '\n;()':
            flush_segment()
            i += 1
            continue
        if ch == '&' and i + 1 < n and command[i + 1] == '>':
            flush_token()
            if expecting_redir_target:
                raise ValueError('Missing redirection target')
            op = _match_redirection_op(command, i)
            i += len(op)
            expecting_redir_target = True
            continue
        if ch in '&|':
            if i + 1 < n and command[i + 1] == ch:
                i += 2
            else:
                i += 1
            flush_segment()
            continue
        if ch in '<>':
            if expecting_redir_target:
                if has_token or buf:
                    flush_token()
                else:
                    raise ValueError('Missing redirection target')
            elif (has_token or buf) and not token_was_quoted and ''.join(buf).isdigit():
                buf.clear()
                has_token = False
            else:
                flush_token()
            op = _match_redirection_op(command, i)
            i += len(op)
            expecting_redir_target = True
            continue
        if ch == '#' and not has_token and not buf:
            if expecting_redir_target:
                raise ValueError('Missing redirection target')
            newline_pos = command.find('\n', i)
            if newline_pos == -1:
                break
            i = newline_pos
            continue
        if ch == "'":
            chunk, i = _read_single_quoted(command, i)
            buf.append(chunk)
            has_token = True
            token_was_quoted = True
            continue
        if ch == '"':
            chunk, i, subs = _read_double_quoted(command, i)
            buf.append(chunk)
            seg_substitutions.extend(subs)
            has_token = True
            token_was_quoted = True
            continue
        if ch == '\\':
            if i + 1 >= n:
                raise ValueError('No escaped character')
            nxt = command[i + 1]
            i += 2
            if nxt != '\n':
                buf.append(nxt)
                has_token = True
                token_was_quoted = True
            continue
        if ch == '$' and i + 1 < n and command[i + 1] == "'":
            chunk, i = _read_ansi_c_quoted(command, i)
            buf.append(chunk)
            has_token = True
            token_was_quoted = True
            continue
        if ch == '$' and i + 1 < n and command[i + 1] == '(':
            chunk, i = _read_command_substitution(command, i)
            buf.append(chunk)
            seg_substitutions.append(chunk[2:-1])
            has_token = True
            token_was_quoted = True
            continue
        if ch == '`':
            chunk, i, inner = _read_backtick(command, i)
            buf.append(chunk)
            seg_substitutions.append(inner)
            has_token = True
            token_was_quoted = True
            continue
        buf.append(ch)
        has_token = True
        i += 1

    flush_segment()
    return segments


def _is_env_assignment(token):
    name, sep, _ = token.partition('=')
    return bool(sep and name.isidentifier())


def _consume_option(tokens, idx, value_opts):
    tok = tokens[idx]
    if tok.startswith('--'):
        if '=' in tok:
            name, value = tok.split('=', 1)
            return name, value, idx + 1
        if tok in value_opts:
            value = tokens[idx + 1] if idx + 1 < len(tokens) else None
            return tok, value, min(idx + 2, len(tokens))
        return tok, None, idx + 1

    if tok in value_opts:
        value = tokens[idx + 1] if idx + 1 < len(tokens) else None
        return tok, value, min(idx + 2, len(tokens))

    for pos in range(1, len(tok)):
        short = '-' + tok[pos]
        if short not in value_opts:
            continue
        if pos + 1 < len(tok):
            return short, tok[pos + 1 :], idx + 1
        value = tokens[idx + 1] if idx + 1 < len(tokens) else None
        return short, value, min(idx + 2, len(tokens))
    return tok, None, idx + 1


def _skip_wrapper_options(
    tokens,
    idx,
    value_opts,
    stop_on_env=False,
    chdir_opts=(),
    split_opts=(),
):
    chdir_targets = []
    split_script = None
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == '--':
            idx += 1
            break
        if stop_on_env and _is_env_assignment(tok):
            idx += 1
            continue
        if not tok.startswith('-'):
            break
        opt_name, opt_val, idx = _consume_option(tokens, idx, value_opts)
        if opt_val is None:
            continue
        if opt_name in chdir_opts:
            chdir_targets.append(opt_val)
        elif opt_name in split_opts:
            split_script = opt_val
            break
    return idx, chdir_targets, split_script


def _apply_chdir(chdir_dir, segment_cwd, unsafe_cwd):
    if chdir_dir.startswith('~') or any(
        ch in chdir_dir for ch in ('$', '`', '*', '?', '[')
    ):
        return segment_cwd, True
    return resolve_under(segment_cwd, chdir_dir), unsafe_cwd


def _strip_command_wrappers(tokens, segment_cwd, unsafe_cwd=False):
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        name = Path(tok).name
        if name == 'time':
            idx, _, _ = _skip_wrapper_options(tokens, idx + 1, ())
            continue
        if tok == 'exec':
            idx, _, _ = _skip_wrapper_options(tokens, idx + 1, _EXEC_VALUE_OPTS)
            continue
        if tok in _SHELL_KEYWORDS:
            idx += 1
            continue
        if tok in ('command', 'builtin') or name == 'nohup':
            idx, _, _ = _skip_wrapper_options(tokens, idx + 1, ())
            continue
        if name == 'sudo':
            idx, chdir_targets, _ = _skip_wrapper_options(
                tokens,
                idx + 1,
                _SUDO_VALUE_OPTS,
                chdir_opts=('-D', '--chdir'),
            )
            for target in chdir_targets:
                segment_cwd, unsafe_cwd = _apply_chdir(target, segment_cwd, unsafe_cwd)
            continue
        if name == 'env':
            idx, chdir_targets, split_script = _skip_wrapper_options(
                tokens,
                idx + 1,
                _ENV_VALUE_OPTS,
                stop_on_env=True,
                chdir_opts=('-C', '--chdir'),
                split_opts=('-S', '--split-string'),
            )
            for target in chdir_targets:
                segment_cwd, unsafe_cwd = _apply_chdir(target, segment_cwd, unsafe_cwd)
            if split_script is not None:
                return [], segment_cwd, unsafe_cwd, split_script, tokens[idx:]
            continue
        if name == 'timeout':
            idx, _, _ = _skip_wrapper_options(tokens, idx + 1, _TIMEOUT_VALUE_OPTS)
            if idx < len(tokens):
                idx += 1
            continue
        if _is_env_assignment(tok):
            idx += 1
            continue
        break
    return tokens[idx:], segment_cwd, unsafe_cwd, None, []


def _advance_segment_cwd(tokens, segment_cwd, unsafe_cwd):
    args, _, _, split_script, _ = _strip_command_wrappers(
        tokens, segment_cwd, unsafe_cwd
    )
    if split_script is not None or not args:
        return segment_cwd, unsafe_cwd
    cmd = args[0]
    if cmd in ('pushd', 'popd'):
        return segment_cwd, True
    if cmd != 'cd':
        return segment_cwd, unsafe_cwd
    target = None
    extra_arg = False
    idx = 1
    while idx < len(args):
        tok = args[idx]
        if tok == '--':
            if idx + 1 < len(args):
                target = args[idx + 1]
                extra_arg = idx + 2 < len(args)
            break
        if tok != '-' and tok.startswith('-'):
            idx += 1
            continue
        target = tok
        extra_arg = idx + 1 < len(args)
        break
    if target is None or target == '-' or extra_arg:
        return segment_cwd, True
    return _apply_chdir(target, segment_cwd, unsafe_cwd)


def _extract_shell_c_script(args):
    if not args:
        return None
    shell_name = Path(args[0]).name
    if shell_name not in _SHELL_C_NAMES:
        return None
    has_c = False
    idx = 1
    while idx < len(args):
        tok = args[idx]
        if tok in ('--', '-'):
            idx += 1
            break
        if tok == '+':
            idx += 1
            if shell_name in ('zsh', 'ksh'):
                break
            continue
        if tok.startswith('--'):
            if '=' not in tok and tok in _SHELL_VALUE_LONG_OPTS:
                idx += 2
            else:
                idx += 1
            continue
        if len(tok) > 1 and tok[0] in ('-', '+'):
            is_minus = tok[0] == '-'
            extra_args = 0
            for ch in tok[1:]:
                if ch in ('o', 'O'):
                    extra_args += 1
                elif is_minus and ch == 'c':
                    has_c = True
            idx += 1 + extra_args
            continue
        break
    if has_c and idx < len(args):
        return args[idx]
    return None


def _parse_rm_operands(args):
    recursive = False
    operands = []
    after_double_dash = False
    for tok in args[1:]:
        if after_double_dash:
            operands.append(tok)
        elif tok == '--':
            after_double_dash = True
        elif tok == '--recursive':
            recursive = True
        elif tok.startswith('--'):
            continue
        elif tok.startswith('-') and len(tok) > 1:
            if 'r' in tok[1:] or 'R' in tok[1:]:
                recursive = True
        else:
            operands.append(tok)
    return recursive, operands


def _check_rm_target(target, cwd_resolved, allow_outside, workspace_root=None):
    root = workspace_root if workspace_root is not None else cwd_resolved
    stripped = target.rstrip('/') or ('/' if target.startswith('/') else target)
    if (
        stripped in ('/', '/*', '~', '.', '..')
        or target.startswith('~/')
        or target.startswith('$HOME')
        or target.startswith('${HOME}')
    ):
        return f"local-guards: destructive recursive rm target '{target}' is denied"
    if not allow_outside and (
        target.startswith('~')
        or _PWD_TOKEN_RE.search(target)
        or '$(' in target
        or '`' in target
    ):
        return f"local-guards: destructive recursive rm target '{target}' is denied"
    resolved = resolve_under(cwd_resolved, target)
    if not allow_outside and (resolved == root or not resolved.is_relative_to(root)):
        return (
            f"local-guards: recursive rm target '{target}' resolves outside workspace"
        )
    return None


def _check_substitutions(
    substitutions, segment_cwd, allow_outside, depth, workspace_root, unsafe_cwd
):
    for sub_script in substitutions:
        reason = _check_destructive_rm_command(
            sub_script,
            segment_cwd,
            allow_outside,
            depth + 1,
            workspace_root=workspace_root,
            unsafe_cwd=unsafe_cwd,
        )
        if reason is not None:
            return reason
    return None


def _check_env_split_string(
    split_script,
    remaining,
    segment_cwd,
    allow_outside,
    depth,
    workspace_root,
    unsafe_cwd,
):
    if depth > 10:
        return 'local-guards: shell nesting depth exceeded'
    try:
        split_segments = _lex_shell_command(split_script)
    except ValueError as error:
        return f'local-guards: unable to parse shell command safely ({error})'
    if len(split_segments) <= 1:
        tokens, substitutions = split_segments[0] if split_segments else ([], [])
        if substitutions:
            reason = _check_substitutions(
                substitutions,
                segment_cwd,
                allow_outside,
                depth,
                workspace_root,
                unsafe_cwd,
            )
            if reason is not None:
                return reason
        if tokens or remaining:
            return _check_segment(
                ['env', *tokens, *remaining],
                segment_cwd,
                allow_outside,
                depth,
                workspace_root,
                unsafe_cwd,
            )
        return None
    reason = _check_destructive_rm_segments(
        split_segments,
        segment_cwd,
        allow_outside,
        depth=depth,
        workspace_root=workspace_root,
        unsafe_cwd=unsafe_cwd,
    )
    if reason is not None:
        return reason
    if remaining:
        return _check_segment(
            remaining,
            segment_cwd,
            allow_outside,
            depth,
            workspace_root,
            unsafe_cwd,
        )
    return None


def _check_segment(
    segment, cwd_resolved, allow_outside, depth, workspace_root, unsafe_cwd=False
):
    if depth > 10:
        return 'local-guards: shell nesting depth exceeded'
    args, segment_cwd, unsafe_cwd, split_script, remaining = _strip_command_wrappers(
        segment, cwd_resolved, unsafe_cwd
    )
    if split_script is not None:
        return _check_env_split_string(
            split_script,
            remaining,
            segment_cwd,
            allow_outside,
            depth + 1,
            workspace_root,
            unsafe_cwd,
        )
    if not args:
        return None
    script = _extract_shell_c_script(args)
    if script is not None:
        return _check_destructive_rm_command(
            script,
            segment_cwd,
            allow_outside,
            depth + 1,
            workspace_root=workspace_root,
            unsafe_cwd=unsafe_cwd,
        )
    if Path(args[0]).name != 'rm':
        return None
    recursive, operands = _parse_rm_operands(args)
    if not recursive:
        return None
    if unsafe_cwd and not allow_outside:
        return (
            'local-guards: destructive recursive rm with dynamic working directory '
            'is denied'
        )
    for target in operands:
        reason = _check_rm_target(
            target, segment_cwd, allow_outside, workspace_root=workspace_root
        )
        if reason is not None:
            return reason
    return None


def _check_destructive_rm_segments(
    segments,
    cwd_resolved,
    allow_outside,
    depth=0,
    workspace_root=None,
    unsafe_cwd=False,
):
    root = workspace_root if workspace_root is not None else cwd_resolved
    segment_cwd = cwd_resolved
    current_unsafe_cwd = unsafe_cwd
    for tokens, substitutions in segments:
        reason = _check_substitutions(
            substitutions,
            segment_cwd,
            allow_outside,
            depth,
            root,
            current_unsafe_cwd,
        )
        if reason is not None:
            return reason
        if tokens:
            reason = _check_segment(
                tokens,
                segment_cwd,
                allow_outside,
                depth,
                root,
                current_unsafe_cwd,
            )
            if reason is not None:
                return reason
            segment_cwd, current_unsafe_cwd = _advance_segment_cwd(
                tokens, segment_cwd, current_unsafe_cwd
            )
    return None


def _check_destructive_rm_command(
    command,
    cwd_resolved,
    allow_outside,
    depth=0,
    workspace_root=None,
    unsafe_cwd=False,
):
    if depth > 10:
        return 'local-guards: shell nesting depth exceeded'
    try:
        segments = _lex_shell_command(command)
    except ValueError as error:
        return f'local-guards: unable to parse shell command safely ({error})'
    return _check_destructive_rm_segments(
        segments,
        cwd_resolved,
        allow_outside,
        depth=depth,
        workspace_root=workspace_root,
        unsafe_cwd=unsafe_cwd,
    )


_PYTHON_CMD_RE = re.compile(r'^[ \t]*python3[ \t]')


def check_destructive_rm(
    command: Optional[str], cwd: Union[str, Path], cfg: Dict[str, Any]
) -> Optional[str]:
    if not command or not cfg.get('enabled', True):
        return None
    allow_outside = bool(cfg.get('allow_outside_workspace', False))
    cwd_resolved = Path(cwd).resolve()
    if _PYTHON_CMD_RE.match(command):
        suffix = shell_suffix(command, str(cwd_resolved))
        if suffix is not None:
            command = suffix
            if not command:
                return None
    return _check_destructive_rm_command(command, cwd_resolved, allow_outside)


_GUARD_GIT_WORD_EDGE_BEFORE = r'(?:^|[^A-Za-z0-9_.-]|[^/]\.)'
_GUARD_WORD_EDGE_BEFORE = r'(?:^|[^A-Za-z0-9_-])'
_GUARD_WORD_EDGE_AFTER = r'(?:$|[^A-Za-z0-9_-])'
_GUARD_PREFILTER_RE = re.compile(
    _GUARD_GIT_WORD_EDGE_BEFORE + r'git(?:-[A-Za-z0-9_-]+)?' + _GUARD_WORD_EDGE_AFTER
)
_GUARD_GIT_WORD_RE = re.compile(
    _GUARD_GIT_WORD_EDGE_BEFORE + r'git' + _GUARD_WORD_EDGE_AFTER
)
_GUARD_HEREDOC_OPERATOR = re.compile(r'^[0-9]*<<(-?)$')
_GUARD_HEREDOC_GLUED = re.compile(r'^[0-9]*<<(-?)([^<-].*)$')
_GUARD_REDIRECT_ALONE = re.compile(r'^([0-9]*(?:>|>>|<|>&)|<<<|&>|&>>)$')
_GUARD_REDIRECT_WORD = re.compile(r'^([0-9]*[<>]|&>)')
_GUARD_REDIRECT_PREFIX = re.compile(r'^([0-9]*[<>]?|[0-9]*<<|&>?)$')
_GUARD_ENV_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
_GUARD_COLLECT_ASSIGN_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)=([A-Za-z0-9_.+/-]+)$')
_GUARD_VAR_BARE_RE = re.compile(r'^\$([A-Za-z_][A-Za-z0-9_]*)$')
_GUARD_VAR_BRACED_RE = re.compile(r'^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$')
_GUARD_FN_DEF_RE = re.compile(
    r'(?:^|[^A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*[ \t]*\([ \t]*\)'
)
_GUARD_IFS_RE = re.compile(r'(?:^|[^A-Za-z0-9_])IFS(?:[^A-Za-z0-9_]|$)')
_PYTHON_VER_RE = re.compile(r'^python3\.[0-9]+$')

_GUARD_WRAPPERS = frozenset(
    {
        'command',
        'env',
        'sudo',
        'nohup',
        'time',
        'exec',
        'timeout',
        'nice',
        'xargs',
        'eval',
        'then',
        'do',
        'else',
        'elif',
        'if',
        'while',
        'until',
        '!',
        '{',
    }
)
_GUARD_WRAPPER_VALUE_OPTS = frozenset(
    {
        ('sudo', '-u'),
        ('sudo', '-g'),
        ('sudo', '-C'),
        ('nice', '-n'),
        ('timeout', '-s'),
        ('timeout', '-k'),
        ('exec', '-a'),
        ('env', '-u'),
        ('time', '-f'),
        ('time', '-o'),
        ('xargs', '-n'),
        ('xargs', '-I'),
        ('xargs', '-L'),
        ('xargs', '-P'),
        ('xargs', '-d'),
        ('xargs', '-a'),
        ('xargs', '-E'),
        ('xargs', '-s'),
    }
)
_GUARD_GIT_VALUE_OPTS = frozenset(
    {
        '--git-dir',
        '--work-tree',
        '--namespace',
        '--super-prefix',
        '--attr-source',
        '--shallow-file',
    }
)
_GUARD_EVALUATOR_CMDS = frozenset(
    {'source', '.', 'alias', 'eval', 'ssh', 'su', 'watch', 'osascript'}
)
_GUARD_INTERPRETER_CMDS = frozenset(
    {
        'sh',
        'bash',
        'dash',
        'zsh',
        'ksh',
        'fish',
        'python',
        'python3',
        'perl',
        'ruby',
        'node',
    }
)
_GUARD_GIT_ENV_NAMES = frozenset({'EDITOR', 'VISUAL', 'PAGER', 'LESS', 'SSH_ASKPASS'})
_GUARD_NODE_VALUE_OPTS = frozenset(
    {
        '--env-file',
        '--env-file-if-exists',
        '--conditions',
        '-C',
        '--title',
        '--input-type',
        '--redirect-warnings',
        '--diagnostic-dir',
        '--icu-data-dir',
        '--openssl-config',
        '--snapshot-blob',
        '--build-snapshot-config',
        '--experimental-config-file',
        '--experimental-default-type',
        '--experimental-sea-config',
        '--experimental-test-isolation',
        '--allow-fs-read',
        '--allow-fs-write',
        '--cpu-prof-dir',
        '--cpu-prof-interval',
        '--cpu-prof-name',
        '--heap-prof-dir',
        '--heap-prof-interval',
        '--heap-prof-name',
        '--heapsnapshot-near-heap-limit',
        '--heapsnapshot-signal',
        '--disable-proto',
        '--disable-warning',
        '--dns-result-order',
        '--debug-port',
        '--inspect-port',
        '--inspect-publish-uid',
        '--localstorage-file',
        '--max-http-header-size',
        '--max-old-space-size-percentage',
        '--network-family-autoselection-attempt-timeout',
        '--report-dir',
        '--report-directory',
        '--report-filename',
        '--report-signal',
        '--secure-heap',
        '--secure-heap-min',
        '--test-concurrency',
        '--test-coverage-branches',
        '--test-coverage-exclude',
        '--test-coverage-functions',
        '--test-coverage-include',
        '--test-coverage-lines',
        '--test-name-pattern',
        '--test-reporter',
        '--test-reporter-destination',
        '--test-shard',
        '--test-skip-pattern',
        '--test-timeout',
        '--tls-cipher-list',
        '--tls-keylog',
        '--trace-event-categories',
        '--trace-event-file-pattern',
        '--trace-require-module',
        '--unhandled-rejections',
        '--use-largepages',
        '--v8-pool-size',
        '--watch-kill-signal',
        '--watch-path',
    }
)
_GUARD_COLLECT_FORBIDDEN = frozenset(
    {
        'if',
        'then',
        'else',
        'elif',
        'fi',
        'case',
        'esac',
        'while',
        'until',
        'for',
        'select',
        'do',
        'done',
        'function',
        '{',
        '}',
    }
)


class _Token(NamedTuple):
    text: str
    expanded: bool


@dataclass(frozen=True)
class _EvaluatorSpec:
    value_opts: frozenset = frozenset()
    attached_prefixes: tuple = ()
    clustered_skip_chars: str = ''
    allow_plus_flags: bool = False


_SHELL_SPEC = _EvaluatorSpec(
    value_opts=frozenset({'-o', '+o'}),
    clustered_skip_chars='o',
    allow_plus_flags=True,
)
_BASH_SPEC = _EvaluatorSpec(
    value_opts=frozenset({'-o', '+o', '-O', '+O', '--rcfile', '--init-file'}),
    clustered_skip_chars='oO',
    allow_plus_flags=True,
)
_GUARD_INTERPRETER_SPECS = {
    'sh': _SHELL_SPEC,
    'dash': _SHELL_SPEC,
    'zsh': _SHELL_SPEC,
    'ksh': _SHELL_SPEC,
    'bash': _BASH_SPEC,
    'fish': _EvaluatorSpec(
        value_opts=frozenset(
            {'-d', '--debug', '-o', '--debug-output', '-f', '--features'}
        )
    ),
    'python': _EvaluatorSpec(
        value_opts=frozenset({'-W', '-X', '-Q', '--check-hash-based-pycs'}),
        attached_prefixes=('-W', '-X', '-Q'),
        clustered_skip_chars='WXQ',
    ),
    'perl': _EvaluatorSpec(
        value_opts=frozenset({'-I', '-x'}),
        attached_prefixes=('-I', '-x', '-C'),
        clustered_skip_chars='Ix',
    ),
    'ruby': _EvaluatorSpec(
        value_opts=frozenset({'-I', '-C', '-F', '-K'}),
        attached_prefixes=('-I', '-C', '-F', '-K'),
        clustered_skip_chars='ICFK',
    ),
    'node': _EvaluatorSpec(value_opts=_GUARD_NODE_VALUE_OPTS),
}


class GuardDenied(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GuardState:
    def __init__(self, cwd: Union[str, Path]) -> None:
        self.vars = {}
        self.reset(cwd)

    def reset(self, cwd: Union[str, Path]) -> None:
        self.tokens = []
        self.arg_tokens = []
        self.bare_word = ''
        self.unbalanced = False
        self.unparsed_cause = ''
        self.is_data = False
        self.dir = ''
        self.cwd = str(cwd)
        self.cwd_lost = False
        self.has_git_env = False
        self.builtins = None
        self.in_subshell = False
        self.prev_sep = ''
        self.first_quoted_name = False
        self.git_options = []
        self.strip_index = 0
        self.strip_wrappers = []
        self.strip_split = False
        self.strip_dir = self.cwd

    @property
    def words(self) -> List[str]:
        return [token.text for token in self.tokens]

    @property
    def args(self) -> List[str]:
        return [token.text for token in self.arg_tokens]


class _CharStream:
    def __init__(self, text):
        self.text = text
        self.pos = 0
        self.length = len(text)

    def read(self):
        if self.pos >= self.length:
            return None
        ch = self.text[self.pos]
        self.pos += 1
        return ch

    def read_line(self):
        if self.pos >= self.length:
            return None
        nl = self.text.find('\n', self.pos)
        if nl == -1:
            line = self.text[self.pos :]
            self.pos = self.length
            return line
        line = self.text[self.pos : nl]
        self.pos = nl + 1
        return line


def _guard_resolve(target, base):
    if target.startswith('/'):
        return target
    if base.endswith('/'):
        return base + target
    return f'{base}/{target}'


def _guard_unquote(text):
    return (
        text.replace('"', '')
        .replace("'", '')
        .replace('\\', '')
        .replace('${IFS}', ' ')
        .replace('$IFS', ' ')
    )


def _guard_prefilter_match(text):
    return "$'" in text or bool(_GUARD_PREFILTER_RE.search(text))


def guard_prefilter(command: str) -> bool:
    if "$'" in command:
        return True
    if _guard_prefilter_match(_guard_unquote(command)):
        return True
    if '\\\n' in command:
        joined = command.replace('\\\n', '')
        if "$'" in joined or _guard_prefilter_match(_guard_unquote(joined)):
            return True
    return False


@functools.lru_cache(maxsize=32)
def _anchored_pattern(pattern):
    return re.compile(rf'^({pattern})$')


@functools.lru_cache(maxsize=32)
def _word_edge_pattern(pattern):
    return re.compile(rf'{_GUARD_WORD_EDGE_BEFORE}({pattern}){_GUARD_WORD_EDGE_AFTER}')


def guard_mentions(words: Sequence[str], pattern: str) -> bool:
    joined = ' '.join(words)
    if not _GUARD_GIT_WORD_RE.search(joined):
        return False
    return bool(_word_edge_pattern(pattern).search(joined))


def guard_unparsed_reason(state: GuardState, pattern: str) -> str:
    if state.unparsed_cause == 'evaluator':
        return (
            'an evaluator or command runner shares the command with git; '
            'run git as its own command'
        )
    for word in pattern.split('|'):
        if guard_mentions(state.words, word):
            return f'git {word} could not be parsed; run it in its plain form'
    return 'the git subcommand could not be parsed; run it in its plain form'


def _guard_note_git_env(state, word):
    name = word.split('=', 1)[0]
    if name.startswith('GIT_') or name in _GUARD_GIT_ENV_NAMES:
        state.has_git_env = True


def _guard_strip(state):
    tokens = state.tokens
    count = len(tokens)
    idx = 0
    wrappers = []
    strip_split = False
    strip_dir = state.cwd
    current = ''
    duration = False
    while idx < count:
        word = tokens[idx].text
        if _GUARD_ENV_ASSIGN_RE.match(word):
            _guard_note_git_env(state, word)
            idx += 1
            continue
        base = word.rsplit('/', 1)[-1]
        if base in _GUARD_WRAPPERS:
            current = base
            wrappers.append(current)
            if current == 'timeout':
                duration = True
            idx += 1
            continue
        if word.startswith('-') and current:
            if (current, word) in _GUARD_WRAPPER_VALUE_OPTS:
                idx += 2
            elif (current, word) in (('sudo', '-D'), ('env', '-C')):
                if idx + 1 < count:
                    strip_dir = _guard_resolve(tokens[idx + 1].text, strip_dir)
                idx += 2
            elif word.startswith('--chdir='):
                strip_dir = _guard_resolve(word.split('=', 1)[1], strip_dir)
                idx += 1
            elif current == 'env' and (
                word == '-S'
                or word.startswith('-S')
                or word == '--split-string'
                or word.startswith('--split-string=')
                or (
                    len(word) > 1
                    and word[0] == '-'
                    and word[1] != '-'
                    and 'S' in word[1:]
                )
            ):
                strip_split = True
                idx += 1
            elif current == 'command' and word in (
                '-v',
                '-V',
                '-pv',
                '-vp',
                '-pV',
                '-Vp',
            ):
                idx = count
                break
            else:
                idx += 1
            continue
        if duration:
            duration = False
            idx += 1
            continue
        break
    state.strip_index = min(idx, count)
    state.strip_wrappers = wrappers
    state.strip_split = strip_split
    state.strip_dir = strip_dir


def _guard_evaluator_opt_action(cmd, arg):
    if (
        (cmd == 'perl' and arg[:2] in ('-e', '-E', '-p') and len(arg) > 2)
        or (cmd == 'ruby' and arg[:2] in ('-e', '-p', '-r') and len(arg) > 2)
        or (cmd == 'node' and arg[:2] in ('-e', '-p', '-r') and len(arg) > 2)
    ):
        return 'eval'
    if cmd == 'python' and arg == '-m':
        return 'module'
    if cmd == 'python' and arg.startswith('-m') and len(arg) > 2:
        rest = arg[2:]
        return 'script' if (rest != '-' and not rest.startswith('-')) else 'eval'
    if cmd == 'fish' and (
        arg in ('-C', '--command', '--init-command')
        or arg.startswith(('-C', '--command=', '--init-command='))
    ):
        return 'eval'
    if cmd == 'node' and (
        arg in ('--require', '--loader', '--import', '--experimental-loader', '--run')
        or arg.startswith(
            ('--require=', '--loader=', '--import=', '--experimental-loader=', '--run=')
        )
    ):
        return 'eval'
    if _guard_evaluator_takes_arg(cmd, arg):
        return 'arg'
    if _guard_evaluator_attached_opt(cmd, arg):
        return 'next'
    if _guard_evaluator_clustered_inline(cmd, arg):
        return 'eval'
    if _guard_evaluator_clustered_skip(cmd, arg):
        return 'arg'
    if (
        cmd == 'python'
        and len(arg) >= 2
        and arg[0] == '-'
        and arg[1] != '-'
        and arg.endswith('m')
    ):
        return 'module'
    if arg.startswith('-'):
        return 'next'
    return 'script'


def _guard_evaluator_takes_arg(cmd, arg):
    spec = _GUARD_INTERPRETER_SPECS.get(cmd)
    if spec is None:
        return False
    if arg in spec.value_opts:
        return True
    return (
        spec.allow_plus_flags
        and len(arg) >= 3
        and arg[0] == '+'
        and arg[1] != '-'
        and arg[-1] in spec.clustered_skip_chars
    )


def _guard_evaluator_attached_opt(cmd, arg):
    spec = _GUARD_INTERPRETER_SPECS.get(cmd)
    if spec is None:
        return False
    if len(arg) > 2 and arg[:2] in spec.attached_prefixes:
        return True
    return spec.allow_plus_flags and arg.startswith('+') and len(arg) > 1


def _guard_evaluator_clustered_inline(cmd, arg):
    if len(arg) < 2 or arg[0] != '-' or arg[1] == '-':
        return False
    body = arg[1:]
    if 'c' in body:
        return True
    if cmd in _SHELL_C_NAMES and 's' in body:
        return True
    if cmd == 'fish' and 'C' in body:
        return True
    if cmd == 'perl' and any(ch in body for ch in 'eEp'):
        return True
    if cmd == 'ruby' and any(ch in body for ch in 'eEpr'):
        return True
    if cmd == 'node' and any(ch in body for ch in 'eEp'):
        return True
    return False


def _guard_evaluator_clustered_skip(cmd, arg):
    spec = _GUARD_INTERPRETER_SPECS.get(cmd)
    if spec is None or len(arg) < 2 or arg[0] != '-' or arg[1] == '-':
        return False
    return arg[-1] in spec.clustered_skip_chars


def _guard_evaluator_inline(cmd, index, tokens):
    if cmd == 'python3' or cmd.startswith('python3.'):
        cmd = 'python'
    skip = ''
    end_options = False
    count = len(tokens)
    while index < count:
        arg, is_expanded = tokens[index]
        if is_expanded:
            return True
        if skip:
            if skip == 'module':
                return not (arg and arg != '-' and not arg.startswith('-'))
            skip = ''
            index += 1
            continue
        if end_options:
            return not (arg and arg != '-')
        if arg == '--':
            end_options = True
        elif arg in ('', '-'):
            return True
        elif arg in (
            '-c',
            '-e',
            '-E',
            '-r',
            '-p',
            '-s',
            '--eval',
            '--print',
        ) or arg.startswith(('-c', '--eval=', '--print=')):
            return True
        else:
            action = _guard_evaluator_opt_action(cmd, arg)
            if action == 'eval':
                return True
            if action == 'script':
                return False
            if action in ('arg', 'module'):
                skip = action
        index += 1
    return True


def _guard_evaluates(state):
    index = state.strip_index
    if index >= len(state.tokens):
        return bool(state.strip_split)
    token = state.tokens[index]
    if token.expanded:
        return True
    cmd = token.text.rsplit('/', 1)[-1]
    if cmd == 'git':
        return False
    if cmd in _GUARD_EVALUATOR_CMDS:
        return True
    if state.strip_split or 'eval' in state.strip_wrappers:
        return True
    if cmd in _GUARD_INTERPRETER_CMDS or _PYTHON_VER_RE.match(cmd):
        return _guard_evaluator_inline(cmd, index + 1, state.tokens)
    return False


def _guard_spells_git_call(state, pattern):
    named = False
    triggered = False
    word_re = _anchored_pattern(pattern)
    for token in state.tokens:
        word = token.text
        base = word.rsplit('/', 1)[-1]
        if base == 'git' or (base.startswith('git-') and '.' not in base[4:]):
            named = True
        if word_re.match(word):
            triggered = True
        if base.startswith('git-') and word_re.match(base[4:]):
            triggered = True
    return named and triggered


def _guard_change_dir(state):
    if state.in_subshell:
        return
    tokens = state.tokens
    count = len(tokens)
    index = state.strip_index + 1
    while index < count and tokens[index].text in ('-L', '-P', '-e', '-@'):
        index += 1
    if index >= count:
        state.cwd_lost = True
        return
    target = tokens[index]
    if target.text == '-' or target.expanded:
        state.cwd_lost = True
        return
    state.cwd = _guard_resolve(target.text, state.dir)


def _guard_export(state):
    for token in state.tokens[state.strip_index + 1 :]:
        if not token.text.startswith('-'):
            _guard_note_git_env(state, token.text)


def _guard_resolve_cmd(state):
    idx = state.strip_index
    if idx >= len(state.tokens):
        return False
    if 'eval' in state.strip_wrappers:
        return False
    token = state.tokens[idx]
    if not token.expanded:
        return False
    match = _GUARD_VAR_BARE_RE.match(token.text) or _GUARD_VAR_BRACED_RE.match(
        token.text
    )
    if not match:
        return False
    resolved = state.vars.get(match.group(1))
    if resolved is None:
        return False
    state.tokens[idx] = _Token(resolved, False)
    return True


def _guard_git_call(state):
    state.arg_tokens = []
    state.git_options = []
    _guard_strip(state)
    while _guard_resolve_cmd(state):
        _guard_strip(state)
    state.dir = state.strip_dir
    tokens = state.tokens
    count = len(tokens)
    if state.strip_index >= count:
        if state.strip_split:
            state.unparsed_cause = 'evaluator'
            return 2
        return 1
    token = tokens[state.strip_index]
    word = token.text
    base = word.rsplit('/', 1)[-1]
    if token.expanded:
        return 2
    if word == 'cd':
        _guard_change_dir(state)
        return 1
    if word in ('pushd', 'popd', 'builtin'):
        state.cwd_lost = True
        return 1
    if word == 'export':
        _guard_export(state)
        return 1

    if not (base == 'git' or (base.startswith('git-') and len(base) > 4)):
        if _guard_evaluates(state):
            state.unparsed_cause = 'evaluator'
            return 2
        return 1
    if 'xargs' in state.strip_wrappers:
        return 2

    target_dir = state.dir
    j = state.strip_index + 1
    while j < count:
        arg = tokens[j].text
        if arg == '-C':
            if j + 1 >= count:
                break
            target_dir = _guard_resolve(tokens[j + 1].text, target_dir)
            j += 2
        elif arg.startswith('-C') and len(arg) > 2:
            target_dir = _guard_resolve(arg[2:], target_dir)
            j += 1
        elif (
            arg.startswith('-c')
            or arg in ('--config-env', '--exec-path')
            or arg.startswith(('--config-env=', '--exec-path='))
        ):
            return 2
        elif arg in _GUARD_GIT_VALUE_OPTS:
            if j + 1 >= count:
                return 2
            state.git_options.extend((arg, tokens[j + 1].text))
            j += 2
        elif arg.startswith('-'):
            state.git_options.append(arg)
            j += 1
        else:
            break

    j = min(j, count)
    state.dir = target_dir
    state.arg_tokens = list(tokens[j:])
    if base != 'git':
        state.arg_tokens.insert(0, _Token(base[4:], False))
    for k in range(state.strip_index + 1, min(j + 1, count)):
        if tokens[k].expanded:
            return 2
    return 0


def _guard_alias_safe(state):
    subcommand = state.args[0] if state.args else ''
    if not subcommand:
        return True
    if state.builtins is None:
        try:
            proc = subprocess.run(
                ['git', '--list-cmds=builtins'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if proc.returncode != 0:
            return False
        state.builtins = set(proc.stdout.splitlines())
    if subcommand in state.builtins:
        return True
    if state.cwd_lost:
        return False
    try:
        proc = subprocess.run(
            [
                'git',
                '-C',
                state.dir,
                *state.git_options,
                'config',
                '--get',
                f'alias.{subcommand}',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 1


_HANDED_EXEC_LONG_OPT = {'rebase': '--exec', 'difftool': '--extcmd'}


def _guard_config_readonly(args):
    if args and args[0] in ('get', 'list'):
        return True
    if args and args[0] in ('set', 'unset', 'edit', 'rename-section', 'remove-section'):
        return False
    skip = False
    names = 0
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in (
            '--get',
            '--get-all',
            '--get-regexp',
            '--get-urlmatch',
            '--list',
            '-l',
        ):
            return True
        if arg in (
            '--add',
            '--replace-all',
            '--unset',
            '--unset-all',
            '--rename-section',
            '--remove-section',
            '--edit',
            '-e',
        ):
            return False
        if arg in ('--file', '-f', '--blob', '--type', '--default'):
            skip = True
        elif not arg.startswith('-'):
            names += 1
    return names == 1


def _guard_bare_word(state, pattern):
    from_idx = 2 if (state.args and state.args[0] == 'stash') else 1
    regex = _anchored_pattern(pattern)
    for arg in state.args[from_idx:]:
        if regex.match(arg):
            return arg
    return ''


def _guard_helper_triggers(state):
    subcommand = state.args[0] if state.args else ''
    if subcommand in ('subtree', 'submodule', 'stash'):
        return bool(state.bare_word)
    return False


def _guard_runs_handed_command(state):
    subcommand = state.args[0] if state.args else ''
    long_opt = _HANDED_EXEC_LONG_OPT.get(subcommand)
    for arg in state.args[1:]:
        if (subcommand, arg) in (('submodule', 'foreach'), ('bisect', 'run')):
            return True
        if long_opt and (
            arg in ('-x', long_opt)
            or arg.startswith(('-x', f'{long_opt}='))
            or (len(arg) > 1 and arg[0] == '-' and arg[1] != '-' and 'x' in arg[1:])
        ):
            return True
    return subcommand == 'filter-branch'


def guard_has_expanded_args(state: GuardState) -> bool:
    return any(token.expanded for token in state.arg_tokens[1:])


def _guard_call_literal(state, pattern):
    subcommand = state.args[0] if state.args else ''
    if _anchored_pattern(pattern).match(subcommand):
        if state.cwd_lost or guard_has_expanded_args(state):
            return False
    if subcommand in (
        'config',
        'subtree',
        'submodule',
        'stash',
        'bisect',
        'rebase',
        'difftool',
    ):
        if guard_has_expanded_args(state):
            return False
    if subcommand == 'config' and not _guard_config_readonly(state.args[1:]):
        return False
    if _guard_helper_triggers(state) or _guard_runs_handed_command(state):
        return False
    return True


def guard_segment(state: GuardState, pattern: str) -> int:
    state.bare_word = ''
    state.unparsed_cause = ''
    if state.is_data:
        return 1
    outcome = _guard_git_call(state)
    if outcome == 0:
        state.bare_word = _guard_bare_word(state, pattern)
    if state.has_git_env:
        return 2
    if state.unbalanced and guard_mentions(state.words, pattern):
        return 2
    if outcome == 0:
        if not _guard_alias_safe(state):
            return 2
        return 0 if _guard_call_literal(state, pattern) else 2
    if outcome == 1:
        if _guard_spells_git_call(state, pattern):
            return 2
        return 1
    return 2


@dataclass
class _Heredoc:
    delim: str
    strip: bool
    expands: bool
    state: str = 'pending'

    def strip_tabs(self, line_text):
        return line_text.lstrip('\t') if self.strip else line_text


class _ScanContext:
    def __init__(self, state, callback, end_marker, stream, nesting=0):
        self.state = state
        self.callback = callback
        self.end_marker = end_marker
        self.stream = stream
        self.nesting = nesting
        self.tokens = []
        self.word = ''
        self.in_word = False
        self.quoted = False
        self.expecting_redirect = False
        self.name_quoted = False
        self.first_quoted_name = False
        self.prev_sep = ''
        self.pending_ampersand = False
        self.pending_pipe = False
        self.after_pipe = False
        self.quote = ''
        self.cwd_stack = []
        self.depth = 0
        self.is_dollar = False
        self.was_dollar = False
        self.dollar_at = -1
        self.expand_at = -1
        self.expand_last = -1
        self.heredoc_next = ''
        self.heredocs = []
        self.heredoc_head = 0
        self.in_body = False
        self.body_literal = False
        self.line = ''

    def mark_expansion(self):
        if self.expand_at < 0:
            self.expand_at = len(self.word)
        self.expand_last = len(self.word)

    def add_heredoc(self, delim, strip):
        self.heredocs.append(_Heredoc(delim, strip, not self.quoted))

    def flush_word(self):
        if not self.in_word:
            return
        text = self.word
        name_quoted = self.name_quoted
        self.in_word = False
        self.word = ''
        self.name_quoted = False
        self.dollar_at = -1
        is_bare_home = text.startswith('$HOME') and (
            text == '$HOME'
            or not (text[5].isascii() and (text[5].isalnum() or text[5] == '_'))
        )
        if text.startswith('${HOME}'):
            expanded = self.expand_last >= 7
        elif is_bare_home:
            expanded = self.expand_last >= 5
        else:
            expanded = self.expand_at >= 0
        self.expand_at = -1
        self.expand_last = -1

        if self.heredoc_next:
            self.add_heredoc(text, self.heredoc_next != 'plain')
            self.heredoc_next = ''
            self.quoted = False
            return
        if self.expecting_redirect:
            self.expecting_redirect = False
            self.quoted = False
            return
        if not self.quoted and ('<' in text or '>' in text):
            m_op = _GUARD_HEREDOC_OPERATOR.match(text)
            if m_op:
                self.heredoc_next = 'strip' if m_op.group(1) else 'plain'
                return
            m_glued = _GUARD_HEREDOC_GLUED.match(text)
            if m_glued:
                self.add_heredoc(m_glued.group(2), bool(m_glued.group(1)))
                return
            if _GUARD_REDIRECT_ALONE.match(text):
                self.expecting_redirect = True
                return
            if _GUARD_REDIRECT_WORD.match(text):
                return
        self.quoted = False
        home = os.environ.get('HOME', '')
        if text == '~' or text.startswith('~/'):
            text = home + text[1:]
        elif text.startswith('${HOME}'):
            text = home + text[7:]
        elif is_bare_home:
            text = home + text[5:]
        if not self.tokens:
            self.first_quoted_name = name_quoted
        self.tokens.append(_Token(text, expanded))

    def settle_heredocs(self, separator):
        pending = self.heredocs[self.heredoc_head :]
        if not any(hd.state == 'pending' for hd in pending):
            return
        self.state.tokens = list(self.tokens)
        _guard_strip(self.state)
        while _guard_resolve_cmd(self.state):
            _guard_strip(self.state)
        if _guard_evaluates(self.state):
            hd_state = 'run'
        elif separator == '|':
            return
        else:
            hd_state = 'skip'
        for hd in pending:
            if hd.state == 'pending':
                hd.state = hd_state

    def end_segment(self, separator=''):
        self.flush_word()
        self.expecting_redirect = False
        self.settle_heredocs(separator)
        if not self.tokens:
            if separator == '|':
                self.after_pipe = True
                self.prev_sep = '|'
            elif separator in ('&&', '||', '&'):
                self.prev_sep = separator
            return
        self.state.tokens = list(self.tokens)
        self.state.in_subshell = self.after_pipe or separator in ('|', '&')
        self.state.prev_sep = self.prev_sep
        self.state.first_quoted_name = self.first_quoted_name
        self.after_pipe = separator == '|'
        self.prev_sep = separator
        self.first_quoted_name = False
        self.tokens = []
        self.callback(self.state, separator, self)

    def consume_heredocs(self):
        while self.heredoc_head < len(self.heredocs):
            hd = self.heredocs[self.heredoc_head]
            if hd.state == 'run' or hd.expands:
                self.in_body = True
                self.line = ''
                self.body_literal = hd.expands
                self.state.is_data = hd.state != 'run'
                return
            while True:
                line = self.stream.read_line()
                if line is None or hd.strip_tabs(line) == hd.delim:
                    break
            self.heredoc_head += 1
        self.heredocs = []
        self.heredoc_head = 0

    def end_line(self):
        self.end_segment()
        if self.prev_sep == '&':
            self.prev_sep = ''
        if not self.in_body:
            self.consume_heredocs()

    def body_ends(self):
        hd = self.heredocs[self.heredoc_head]
        if hd.strip_tabs(self.line) != hd.delim:
            return False
        self.tokens = []
        self.word = ''
        self.in_word = False
        self.quoted = False
        self.name_quoted = False
        self.first_quoted_name = False
        self.expecting_redirect = False
        self.quote = ''
        self.line = ''
        self.in_body = False
        self.body_literal = False
        self.state.is_data = False
        self.heredoc_head += 1
        self.consume_heredocs()
        return True

    def substitute(self, end_marker):
        saved_cwd = self.state.cwd
        saved_lost = self.state.cwd_lost
        saved_data = self.state.is_data
        if end_marker == ')' and self.word.endswith('$'):
            self.word = self.word[:-1]
        self.state.is_data = False
        _scan_stream(
            self.state, self.callback, end_marker, self.stream, self.nesting + 1
        )
        self.state.cwd = saved_cwd
        self.state.cwd_lost = saved_lost
        self.state.is_data = saved_data
        self.dollar_at = -1
        self.mark_expansion()
        self.word += '$()'
        self.in_word = True

    def split_ifs(self):
        self.word = self.word[: self.dollar_at]
        if self.expand_at >= self.dollar_at:
            self.expand_at = -1
            self.expand_last = -1
        elif self.expand_last >= self.dollar_at:
            self.expand_last = self.expand_at
        self.dollar_at = -1
        if self.word or self.quoted:
            self.flush_word()
        else:
            self.in_word = False

    def split_operator(self):
        if not self.quoted and _GUARD_HEREDOC_OPERATOR.match(self.word):
            self.flush_word()


def _next_escaped_char(ctx):
    nxt = ctx.stream.read()
    if nxt == '\n':
        ctx.line = ''
        ctx.is_dollar = ctx.was_dollar
        return None
    return '' if nxt is None else nxt


def _handle_scan_quote(ctx, ch, has_escaped, escaped):
    if ctx.quote == "'":
        if ch == "'":
            ctx.quote = ''
        else:
            ctx.word += ch
        return True
    if ctx.quote == "$'":
        if ch == "'":
            ctx.quote = ''
        elif ch == '\\':
            ctx.mark_expansion()
            nxt = ctx.stream.read()
            ctx.word += ch + nxt if nxt is not None else ch
        else:
            ctx.word += ch
        return True
    if ctx.quote == '"':
        if ch == '"':
            ctx.quote = ''
        elif ch == '\\':
            if not has_escaped:
                escaped = _next_escaped_char(ctx)
                if escaped is None:
                    return True
            if escaped in ('"', '\\', '$', '`'):
                ctx.word += escaped
            else:
                ctx.word += ch + escaped
        elif ch == '$':
            ctx.is_dollar = True
            ctx.mark_expansion()
            ctx.word += ch
        elif ch == '(':
            if ctx.was_dollar:
                ctx.substitute(')')
            else:
                ctx.word += ch
        elif ch == '`':
            ctx.substitute('`')
        else:
            ctx.word += ch
        return True
    return False


def _scan_stream(state, callback, end_marker, stream, nesting=0):
    if nesting > 20:
        raise GuardDenied(
            'the git subcommand could not be parsed; run it in its plain form'
        )
    ctx = _ScanContext(state, callback, end_marker, stream, nesting=nesting)
    while True:
        ch = stream.read()
        if ch is None:
            break
        ctx.was_dollar = ctx.is_dollar
        ctx.is_dollar = False
        if ctx.in_body:
            if ch == '\n':
                if ctx.body_ends():
                    continue
                ctx.line = ''
            else:
                ctx.line += ch

        has_escaped = False
        escaped = ''
        if (
            ch == '\\'
            and ctx.quote in ('', '"')
            and (not ctx.in_body or ctx.body_literal)
        ):
            escaped = _next_escaped_char(ctx)
            if escaped is None:
                continue
            has_escaped = True

        if ctx.pending_ampersand:
            ctx.pending_ampersand = False
            if ch == '&':
                ctx.end_segment('&&')
                continue
            if ch == '>':
                ctx.flush_word()
                ctx.word += '&'
                ctx.in_word = True
            else:
                ctx.end_segment('&')

        if ctx.pending_pipe:
            ctx.pending_pipe = False
            if ch == '|':
                ctx.end_segment('||')
                continue
            if ch == '&':
                ctx.end_segment('|')
                continue
            ctx.end_segment('|')

        if ctx.quote and _handle_scan_quote(ctx, ch, has_escaped, escaped):
            continue

        if (
            ctx.dollar_at >= 0
            and not (ch.isascii() and (ch.isalnum() or ch == '_'))
            and ctx.word[ctx.dollar_at :] == '$IFS'
        ):
            ctx.split_ifs()

        if ch in ("'", '"'):
            if ctx.body_literal:
                ctx.word += ch
                ctx.in_word = True
            else:
                if '=' not in ctx.word:
                    ctx.name_quoted = True
                ctx.split_operator()
                if ch == "'" and ctx.was_dollar:
                    ctx.quote = "$'"
                    if ctx.word.endswith('$'):
                        ctx.word = ctx.word[:-1]
                    ctx.dollar_at = -1
                    ctx.mark_expansion()
                else:
                    ctx.quote = ch
                ctx.in_word = True
                ctx.quoted = True
        elif ch == '\\':
            if not has_escaped:
                escaped = _next_escaped_char(ctx)
                if escaped is None:
                    continue
            if '=' not in ctx.word:
                ctx.name_quoted = True
            ctx.split_operator()
            ctx.word += escaped
            ctx.in_word = True
            ctx.quoted = True
        elif ch in (' ', '\t'):
            ctx.flush_word()
        elif ch == '#':
            if ctx.in_word or ctx.body_literal:
                ctx.word += ch
                ctx.in_word = True
            else:
                stream.read_line()
                ctx.line = ''
                ctx.end_line()
        elif ch == '(':
            if ctx.was_dollar:
                ctx.substitute(')')
            elif not ctx.quoted and ctx.word in ('<', '>'):
                ctx.word = ''
                ctx.substitute(')')
            else:
                ctx.end_segment()
                ctx.cwd_stack.append((state.cwd, state.cwd_lost))
                ctx.prev_sep = ''
                if end_marker == ')':
                    ctx.depth += 1
        elif ch == ')':
            ctx.end_segment()
            if end_marker == ')':
                if ctx.depth <= 0:
                    return
                ctx.depth -= 1
            if ctx.cwd_stack:
                state.cwd, state.cwd_lost = ctx.cwd_stack.pop()
            ctx.prev_sep = ''
        elif ch == '`':
            if end_marker == '`':
                ctx.end_segment()
                return
            ctx.substitute('`')
        elif ch == ';':
            ctx.end_segment()
            ctx.prev_sep = ''
        elif ch == '|':
            ctx.pending_pipe = True
        elif ch == '\n':
            ctx.end_line()
        elif ch == '&':
            if ctx.in_word and ctx.word.endswith(('<', '>')):
                ctx.word += '&'
            else:
                ctx.pending_ampersand = True
        elif ch == '$':
            ctx.is_dollar = True
            ctx.dollar_at = len(ctx.word)
            ctx.mark_expansion()
            ctx.word += ch
            ctx.in_word = True
        elif ch in ('<', '>'):
            if ctx.in_word and not _GUARD_REDIRECT_PREFIX.match(ctx.word):
                ctx.flush_word()
            ctx.word += ch
            ctx.in_word = True
        else:
            if ch in ('{', '*', '?', '['):
                ctx.mark_expansion()
            ctx.word += ch
            ctx.in_word = True
            if (
                ch == '}'
                and ctx.dollar_at >= 0
                and ctx.word[ctx.dollar_at :] == '${IFS}'
            ):
                ctx.split_ifs()

    if ctx.pending_ampersand:
        ctx.end_segment('&')
    if ctx.pending_pipe:
        ctx.end_segment('|')
    if ctx.quote or end_marker:
        state.unbalanced = True
    ctx.end_segment()
    state.unbalanced = False


def _guard_var_valid(name, text):
    pattern = re.compile(rf'(^|[^A-Za-z0-9_]){re.escape(name)}([^A-Za-z0-9_]|$)')
    pos = 0
    assign_seen = False
    while True:
        match = pattern.search(text, pos)
        if not match:
            break
        before = match.group(1)
        after = match.group(2)
        name_offset = match.start() + len(before)
        pos = name_offset + len(name)

        if after == '=' and before not in ('$', '{'):
            if assign_seen or before not in ('', ' ', '\t', '\n', ';'):
                return False
            assign_seen = True
            continue

        if not assign_seen:
            return False

        if before == '$':
            idx = name_offset - 2
        elif (
            before == '{'
            and after == '}'
            and name_offset >= 2
            and text[name_offset - 2] == '$'
        ):
            idx = name_offset - 3
        else:
            return False

        if idx >= 0 and text[idx] == '$':
            return False
        backslashes = 0
        while idx >= 0 and text[idx] == '\\':
            backslashes += 1
            idx -= 1
        if backslashes % 2 != 0:
            return False
    return assign_seen


def guard_scan(
    callback: Callable[[GuardState], None], command: str, cwd: Union[str, Path]
) -> None:
    text = command
    if _PYTHON_CMD_RE.match(text):
        suffix = shell_suffix(text, str(cwd))
        if suffix is not None:
            text = suffix
    stream_text = text if text.endswith('\n') else text + '\n'

    collected = {}
    collect_forbidden = False
    collect_unbalanced = False

    def collect_segment(state, _separator, ctx):
        nonlocal collect_forbidden, collect_unbalanced
        if state.is_data:
            return
        if state.unbalanced:
            collect_unbalanced = True
            return
        if any(token.text in _GUARD_COLLECT_FORBIDDEN for token in state.tokens):
            collect_forbidden = True
            return
        if len(state.tokens) != 1:
            return
        match = _GUARD_COLLECT_ASSIGN_RE.match(state.tokens[0].text)
        if not match:
            return
        name, val = match.group(1), match.group(2)
        if name in collected:
            collected[name] = None
            return
        is_bad = (
            bool(ctx.end_marker)
            or ctx.in_body
            or bool(ctx.cwd_stack)
            or state.in_subshell
            or bool(state.prev_sep)
            or state.tokens[0].expanded
            or state.first_quoted_name
        )
        collected[name] = None if is_bad else val

    state = GuardState(cwd)
    _scan_stream(state, collect_segment, '', _CharStream(stream_text))

    if (
        not collect_unbalanced
        and not collect_forbidden
        and collected
        and not _GUARD_FN_DEF_RE.search(text)
        and not _GUARD_IFS_RE.search(text)
    ):
        for name, val in collected.items():
            if val is not None and _guard_var_valid(name, text):
                state.vars[name] = val

    state.reset(cwd)

    def run_segment(seg_state, _separator, _ctx):
        callback(seg_state)

    _scan_stream(state, run_segment, '', _CharStream(stream_text))
