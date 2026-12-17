"""Deterministic Python AST diff auditor for reviewer diff facts."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from typing import Union

from repository import (
    EXCLUDED_DIRECTORY_NAMES,
    clean_git_env,
    is_test_path,
    iter_files,
)

_DIFF_NEW_FILE_RE = re.compile(r'^\+\+\+ b/(.+)$')
_DIFF_OLD_FILE_RE = re.compile(r'^--- a/(.+)$')
_HUNK_RE = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')

_DIFF_EXCLUDED_DIRECTORY_NAMES = EXCLUDED_DIRECTORY_NAMES | {'venv'}

_MAX_AST_FINDINGS = 30
_GIT_TIMEOUT_SECONDS = 5


@dataclass(frozen=True)
class SignatureContract:
    posonly_names: tuple[str, ...]
    pos_or_kw_names: tuple[str, ...]
    kwonly_names: tuple[str, ...]
    required_pos_count: int
    max_pos_count: int | None
    required_kw_names: frozenset[str]
    has_vararg: bool
    has_kwarg: bool

    @property
    def all_pos_names(self) -> tuple[str, ...]:
        return self.posonly_names + self.pos_or_kw_names

    @property
    def accepted_kw_names(self) -> frozenset[str]:
        return frozenset(self.pos_or_kw_names) | frozenset(self.kwonly_names)


FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]
TopDefinitions = dict[str, list[tuple[FunctionNode, SignatureContract]]]
MethodDefinitions = dict[
    tuple[str, str], list[tuple[FunctionNode, SignatureContract, bool, bool]]
]


class _BaselineUnknown(Exception):
    """The baseline content of a file cannot be read: it is neither present nor absent."""


@dataclass(frozen=True)
class NarrowedCallable:
    rel_path: str
    def_line: int
    name: str
    class_name: str | None
    is_classmethod: bool
    is_staticmethod: bool
    old_sig: SignatureContract
    new_sig: SignatureContract

    @property
    def is_method(self) -> bool:
        return self.class_name is not None


@dataclass(frozen=True)
class FileImports:
    names: dict[str, tuple[str, str]]
    modules: dict[str, str]
    star_modules: tuple[str, ...]
    local_top_defs: frozenset[str]
    all_identifiers: frozenset[str]


def is_excluded_rel(rel_path: str) -> bool:
    return any(part in _DIFF_EXCLUDED_DIRECTORY_NAMES for part in Path(rel_path).parts)


def _normalize_baseline(baseline: str | None) -> str:
    if not baseline or baseline == '--cached':
        return 'HEAD'
    if '...' in baseline:
        return baseline.split('...', 1)[0] or 'HEAD'
    if '..' in baseline:
        return baseline.split('..', 1)[0] or 'HEAD'
    return baseline


def _parse_diff_python_lines(
    diff_text: str,
) -> tuple[dict[str, set[int]], dict[str, str]]:
    changed_lines: dict[str, set[int]] = {}
    old_paths: dict[str, str] = {}
    current_file: str | None = None
    pending_old: str | None = None
    new_line = 0
    old_rem = 0
    new_rem = 0

    for line in diff_text.splitlines():
        if line.startswith('diff --git '):
            current_file = None
            pending_old = None
            old_rem = 0
            new_rem = 0
            continue
        if old_rem > 0 or new_rem > 0:
            if line.startswith('+'):
                if new_rem > 0:
                    new_rem -= 1
                if (
                    current_file
                    and current_file.endswith('.py')
                    and not is_excluded_rel(current_file)
                ):
                    changed_lines.setdefault(current_file, set()).add(new_line)
                new_line += 1
                continue
            if line.startswith('-'):
                if old_rem > 0:
                    old_rem -= 1
                continue
            if line.startswith(' '):
                if old_rem > 0:
                    old_rem -= 1
                if new_rem > 0:
                    new_rem -= 1
                new_line += 1
                continue
            if line.startswith('\\'):
                continue
            old_rem = 0
            new_rem = 0
        match_old = _DIFF_OLD_FILE_RE.match(line)
        if match_old:
            pending_old = match_old.group(1)
            continue
        if line.startswith('--- '):
            pending_old = None
            continue
        match_new = _DIFF_NEW_FILE_RE.match(line)
        if match_new:
            current_file = match_new.group(1)
            if current_file and pending_old and current_file not in old_paths:
                old_paths[current_file] = pending_old
            continue
        if line.startswith('+++ '):
            current_file = None
            continue
        hunk = _HUNK_RE.match(line)
        if hunk:
            old_rem = int(hunk.group(2)) if hunk.group(2) is not None else 1
            new_line = int(hunk.group(3))
            new_rem = int(hunk.group(4)) if hunk.group(4) is not None else 1
            continue
    return changed_lines, old_paths


def _run_baseline_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess:
    """Run one git command; raise _BaselineUnknown when git cannot run or times out."""
    try:
        return subprocess.run(
            ['git', '-C', str(repo_root), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            env=clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError) as err:
        raise _BaselineUnknown(str(err)) from err


def _baseline_paths(
    repo_root: Path, baseline: str, rel_paths: list[str]
) -> frozenset[str] | None:
    """Return the given paths present at baseline, or None when the lookup fails.

    An unborn HEAD (a repository with no commit yet) holds no paths.
    """
    try:
        listing = _run_baseline_git(
            repo_root, 'ls-tree', '-r', '-z', '--name-only', baseline, '--', *rel_paths
        )
        if listing.returncode == 0:
            return frozenset(entry for entry in listing.stdout.split('\0') if entry)
        if baseline != 'HEAD':
            return None
        head = _run_baseline_git(repo_root, 'rev-parse', '--verify', '--quiet', 'HEAD')
    except _BaselineUnknown:
        return None
    return frozenset() if head.returncode == 1 else None


def _baseline_definitions(
    repo_root: Path,
    baseline: str,
    rel_path: str,
    present_paths: frozenset[str] | None,
) -> tuple[TopDefinitions, MethodDefinitions]:
    """Return the baseline definitions of rel_path, empty when the file is new there.

    Raise _BaselineUnknown when the baseline content cannot be read or parsed.
    """
    if present_paths is None:
        raise _BaselineUnknown('baseline path lookup failed')
    if rel_path not in present_paths:
        return {}, {}
    result = _run_baseline_git(repo_root, 'show', f'{baseline}:{rel_path}')
    if result.returncode != 0:
        raise _BaselineUnknown(result.stderr.strip())
    try:
        tree = ast.parse(result.stdout, filename=rel_path)
    except SyntaxError as err:
        raise _BaselineUnknown(str(err)) from err
    return _collect_definitions(tree)


def _decorator_names(node: FunctionNode) -> set[str]:
    names: set[str] = set()
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name):
            names.add(dec.id)
        elif isinstance(dec, ast.Attribute):
            names.add(dec.attr)
    return names


def _extract_signature_contract(
    node: FunctionNode, *, strip_first_arg: bool
) -> SignatureContract:
    posonly = [arg.arg for arg in node.args.posonlyargs]
    regular = [arg.arg for arg in node.args.args]
    if strip_first_arg:
        if posonly:
            posonly = posonly[1:]
        elif regular:
            regular = regular[1:]
    all_pos = posonly + regular
    effective_defaults = min(len(node.args.defaults), len(all_pos))
    required_pos_count = len(all_pos) - effective_defaults
    max_pos_count = None if node.args.vararg is not None else len(all_pos)
    kwonly = [arg.arg for arg in node.args.kwonlyargs]
    required_kw = frozenset(
        arg.arg
        for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults)
        if default is None
    )
    return SignatureContract(
        posonly_names=tuple(posonly),
        pos_or_kw_names=tuple(regular),
        kwonly_names=tuple(kwonly),
        required_pos_count=required_pos_count,
        max_pos_count=max_pos_count,
        required_kw_names=required_kw,
        has_vararg=node.args.vararg is not None,
        has_kwarg=node.args.kwarg is not None,
    )


def _iter_module_statements(
    stmts: list[ast.stmt],
) -> list[ast.stmt]:
    collected: list[ast.stmt] = []
    for stmt in stmts:
        collected.append(stmt)
        if isinstance(stmt, ast.If):
            collected.extend(_iter_module_statements(stmt.body))
            collected.extend(_iter_module_statements(stmt.orelse))
        elif isinstance(stmt, ast.Try):
            collected.extend(_iter_module_statements(stmt.body))
            for handler in stmt.handlers:
                collected.extend(_iter_module_statements(handler.body))
            collected.extend(_iter_module_statements(stmt.orelse))
            collected.extend(_iter_module_statements(stmt.finalbody))
    return collected


def _collect_definitions(
    tree: ast.Module,
) -> tuple[TopDefinitions, MethodDefinitions]:
    top_funcs: TopDefinitions = {}
    methods: MethodDefinitions = {}

    for stmt in _iter_module_statements(tree.body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decs = _decorator_names(stmt)
            if 'overload' in decs:
                continue
            sig = _extract_signature_contract(stmt, strip_first_arg=False)
            top_funcs.setdefault(stmt.name, []).append((stmt, sig))
        elif isinstance(stmt, ast.ClassDef):
            for member in stmt.body:
                if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decs = _decorator_names(member)
                if decs & {'overload', 'property', 'setter', 'deleter', 'getter'}:
                    continue
                is_static = 'staticmethod' in decs
                is_cls = 'classmethod' in decs
                sig = _extract_signature_contract(member, strip_first_arg=not is_static)
                methods.setdefault((stmt.name, member.name), []).append(
                    (member, sig, is_cls, is_static)
                )
    return top_funcs, methods


def _is_signature_narrowed(old: SignatureContract, new: SignatureContract) -> bool:
    if new.required_pos_count > old.required_pos_count:
        return True
    if new.max_pos_count is not None and (
        old.max_pos_count is None or new.max_pos_count < old.max_pos_count
    ):
        return True
    if new.required_kw_names - old.required_kw_names:
        return True
    if old.has_kwarg and not new.has_kwarg:
        return True
    if not new.has_kwarg and (old.accepted_kw_names - new.accepted_kw_names):
        return True
    old_pos_set = set(old.pos_or_kw_names)
    new_pos_set = set(new.pos_or_kw_names)
    for idx, name in enumerate(old.all_pos_names):
        if name in old_pos_set or name in new_pos_set:
            if idx >= len(new.all_pos_names) or new.all_pos_names[idx] != name:
                return True
    return False


def _format_signature(name: str, sig: SignatureContract) -> str:
    parts: list[str] = []
    posonly_count = len(sig.posonly_names)
    all_pos = sig.all_pos_names
    for idx, param in enumerate(all_pos):
        suffix = '' if idx < sig.required_pos_count else '=...'
        parts.append(f'{param}{suffix}')
        if idx + 1 == posonly_count:
            parts.append('/')
    if sig.has_vararg:
        parts.append('*args')
    elif sig.kwonly_names:
        parts.append('*')
    for param in sig.kwonly_names:
        suffix = '' if param in sig.required_kw_names else '=...'
        parts.append(f'{param}{suffix}')
    if sig.has_kwarg:
        parts.append('**kwargs')
    return f'{name}({", ".join(parts)})'


def _module_matches_path(module_str: str, rel_path: str) -> bool:
    if not module_str:
        return False
    mod_parts = [part for part in module_str.split('.') if part]
    path = Path(rel_path)
    if path.name == '__init__.py':
        path_parts = list(path.parent.parts)
    else:
        path_parts = list(path.with_suffix('').parts)
    if not mod_parts or len(mod_parts) > len(path_parts):
        return False
    return path_parts[-len(mod_parts) :] == mod_parts


def _extract_file_imports(tree: ast.Module, rel_path: str) -> FileImports:
    names: dict[str, tuple[str, str]] = {}
    modules: dict[str, str] = {}
    star_modules: list[str] = []
    local_top_defs: set[str] = set()
    all_identifiers: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            all_identifiers.add(node.id)
        elif isinstance(node, ast.Attribute):
            all_identifiers.add(node.attr)
        elif isinstance(node, ast.alias):
            all_identifiers.add(node.asname or node.name.split('.')[0])

    for stmt in _iter_module_statements(tree.body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local_top_defs.add(stmt.name)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local = alias.asname or alias.name.split('.')[0]
                modules[local] = alias.name
        elif isinstance(stmt, ast.ImportFrom):
            mod = stmt.module or ''
            if stmt.level:
                parents = Path(rel_path).parents
                if stmt.level - 1 < len(parents):
                    base_parts = parents[stmt.level - 1].parts
                    mod_parts = mod.split('.') if mod else []
                    mod = '.'.join([*base_parts, *mod_parts])
            for alias in stmt.names:
                if alias.name == '*':
                    star_modules.append(mod)
                else:
                    local = alias.asname or alias.name
                    names[local] = (mod, alias.name)
    return FileImports(
        names=names,
        modules=modules,
        star_modules=tuple(star_modules),
        local_top_defs=frozenset(local_top_defs),
        all_identifiers=frozenset(all_identifiers),
    )


def _attribute_chain(expr: ast.expr) -> list[str] | None:
    parts: list[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


def _check_call_compatibility(
    call: ast.Call, sig: SignatureContract, *, unbound_instance_method: bool = False
) -> str | None:
    fixed_pos = sum(1 for arg in call.args if not isinstance(arg, ast.Starred))
    if unbound_instance_method and fixed_pos >= 1:
        fixed_pos -= 1
    has_star_pos = any(isinstance(arg, ast.Starred) for arg in call.args)
    kw_names = [kw.arg for kw in call.keywords if kw.arg is not None]
    has_star_kw = any(kw.arg is None for kw in call.keywords)
    kw_set = set(kw_names)

    if sig.max_pos_count is not None and fixed_pos > sig.max_pos_count:
        return (
            f'takes at most {sig.max_pos_count} positional arguments, '
            f'call passes {fixed_pos}'
        )

    if not sig.has_kwarg:
        for kw in kw_names:
            if kw in sig.posonly_names:
                return f'positional-only parameter `{kw}` passed as keyword'
            if kw not in sig.accepted_kw_names:
                return f'unexpected keyword argument `{kw}`'

    if not has_star_pos:
        filled_pos = set(sig.all_pos_names[:fixed_pos])
        for kw in kw_names:
            if kw in filled_pos and kw in sig.pos_or_kw_names:
                return f'multiple values for argument `{kw}`'

    if not has_star_pos and not has_star_kw:
        for idx in range(fixed_pos, sig.required_pos_count):
            param = sig.all_pos_names[idx]
            if param not in sig.pos_or_kw_names or param not in kw_set:
                return f'missing required argument `{param}`'

    if not has_star_kw:
        missing_kw = sorted(sig.required_kw_names - kw_set)
        if missing_kw:
            return f'missing required keyword-only argument `{missing_kw[0]}`'

    return None


def _imports_target_module(imports: FileImports, rel_path: str) -> bool:
    if any(_module_matches_path(mod, rel_path) for mod in imports.modules.values()):
        return True
    if any(_module_matches_path(mod, rel_path) for mod in imports.star_modules):
        return True
    for mod_str, orig_name in imports.names.values():
        if _module_matches_path(mod_str, rel_path):
            return True
        full_mod = f'{mod_str}.{orig_name}' if mod_str else orig_name
        if _module_matches_path(full_mod, rel_path):
            return True
    return False


def _call_matches_target(
    call: ast.Call,
    target: NarrowedCallable,
    cand_path: str,
    imports: FileImports,
    enclosing_class: str | None,
    enclosing_locals: frozenset[str],
) -> tuple[bool, bool]:
    """Return (matches, is_unbound_instance_method)."""
    func = call.func
    if not target.is_method:
        if isinstance(func, ast.Name):
            call_name = func.id
            if cand_path == target.rel_path:
                if call_name != target.name:
                    return False, False
                if call_name in enclosing_locals:
                    return False, False
                return True, False
            imported = imports.names.get(call_name)
            if imported is not None:
                mod_str, orig_name = imported
                return (
                    orig_name == target.name
                    and (not mod_str or _module_matches_path(mod_str, target.rel_path)),
                    False,
                )
            if call_name != target.name or call_name in imports.local_top_defs:
                return False, False
            return (
                any(
                    _module_matches_path(mod, target.rel_path)
                    for mod in imports.star_modules
                ),
                False,
            )

        if isinstance(func, ast.Attribute) and func.attr == target.name:
            chain = _attribute_chain(func.value)
            if not chain:
                return False, False
            root_mod = imports.modules.get(chain[0])
            if root_mod is not None:
                dotted = '.'.join([root_mod, *chain[1:]])
                return _module_matches_path(dotted, target.rel_path), False
            imported = imports.names.get(chain[0])
            if imported is not None and len(chain) == 1:
                mod_str, orig_name = imported
                full_mod = f'{mod_str}.{orig_name}' if mod_str else orig_name
                return _module_matches_path(full_mod, target.rel_path), False
        return False, False

    if not isinstance(func, ast.Attribute) or func.attr != target.name:
        return False, False
    receiver = func.value
    if isinstance(receiver, (ast.Constant, ast.List, ast.Dict, ast.Set, ast.Tuple)):
        return False, False
    if isinstance(receiver, ast.Name):
        recv_id = receiver.id
        if recv_id in ('self', 'cls'):
            if enclosing_class is None or enclosing_class != target.class_name:
                return False, False
            return True, False
        if recv_id in imports.modules and not _module_matches_path(
            imports.modules[recv_id], target.rel_path
        ):
            return False, False
        if recv_id in imports.names:
            mod_str, orig_name = imports.names[recv_id]
            if orig_name != target.class_name and not _module_matches_path(
                mod_str, target.rel_path
            ):
                return False, False
        if (
            recv_id == target.class_name
            and not target.is_classmethod
            and not target.is_staticmethod
        ):
            return True, True
    if (
        cand_path != target.rel_path
        and target.class_name not in imports.all_identifiers
        and not _imports_target_module(imports, target.rel_path)
    ):
        return False, False
    return True, False


def _git_grep_python_files(repo_root: Path, names: set[str]) -> list[str]:
    if not names:
        return []
    cmd = ['git', '-C', str(repo_root), 'grep', '-l', '-I', '-F', '-w']
    for name in sorted(names):
        cmd.extend(['-e', name])
    cmd.extend(['--', '*.py'])
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            env=clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode not in (0, 1):
        return []
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and not is_excluded_rel(line.strip())
    ]


def _scan_calls_in_node(
    node: ast.AST,
    targets_by_name: dict[str, list[NarrowedCallable]],
    cand_path: str,
    imports: FileImports,
    enclosing_class: str | None,
    enclosing_locals: frozenset[str],
    findings: list[dict[str, object]],
) -> None:
    if isinstance(node, ast.ClassDef):
        for child in node.body:
            _scan_calls_in_node(
                child,
                targets_by_name,
                cand_path,
                imports,
                node.name,
                enclosing_locals,
                findings,
            )
        return

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        inner_locals = set(enclosing_locals)
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
        ):
            inner_locals.add(arg.arg)
        if node.args.vararg:
            inner_locals.add(node.args.vararg.arg)
        if node.args.kwarg:
            inner_locals.add(node.args.kwarg.arg)
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner_locals.add(stmt.name)
        frozen_locals = frozenset(inner_locals)
        for child in node.body:
            _scan_calls_in_node(
                child,
                targets_by_name,
                cand_path,
                imports,
                enclosing_class,
                frozen_locals,
                findings,
            )
        return

    if isinstance(node, ast.Call):
        call_name = None
        if isinstance(node.func, ast.Name):
            raw_name = node.func.id
            call_name = (
                imports.names[raw_name][1] if raw_name in imports.names else raw_name
            )
        elif isinstance(node.func, ast.Attribute):
            call_name = node.func.attr
        if call_name and call_name in targets_by_name:
            for target in targets_by_name[call_name]:
                matched, unbound = _call_matches_target(
                    node, target, cand_path, imports, enclosing_class, enclosing_locals
                )
                if not matched:
                    continue
                reason = _check_call_compatibility(
                    node, target.new_sig, unbound_instance_method=unbound
                )
                if reason:
                    qual = (
                        f'{target.class_name}.{target.name}'
                        if target.class_name
                        else target.name
                    )
                    sig_text = _format_signature(target.name, target.new_sig)
                    findings.append(
                        {
                            'kind': 'signature_mismatch',
                            'file': cand_path,
                            'line': node.lineno,
                            'symbol': qual,
                            'definition': f'{target.rel_path}:{target.def_line}',
                            'summary': (
                                f'Call to `{qual}` at `{cand_path}:{node.lineno}` '
                                f'{reason} (new signature `{sig_text}` at '
                                f'`{target.rel_path}:{target.def_line}`)'
                            ),
                        }
                    )

    for child in ast.iter_child_nodes(node):
        _scan_calls_in_node(
            child,
            targets_by_name,
            cand_path,
            imports,
            enclosing_class,
            enclosing_locals,
            findings,
        )


def _check_narrowed_call_sites(
    repo_root: Path,
    narrowed: list[NarrowedCallable],
    changed_py_files: set[str],
    parsed_cache: dict[str, ast.Module],
) -> list[dict[str, object]]:
    if not narrowed:
        return []
    targets_by_name: dict[str, list[NarrowedCallable]] = {}
    for item in narrowed:
        targets_by_name.setdefault(item.name, []).append(item)

    candidate_paths = set(_git_grep_python_files(repo_root, set(targets_by_name)))
    candidate_paths.update(changed_py_files)

    findings: list[dict[str, object]] = []
    for cand_path in sorted(candidate_paths):
        tree = parsed_cache.get(cand_path)
        if tree is None:
            full_path = repo_root / cand_path
            if not full_path.is_file():
                continue
            try:
                source = full_path.read_text(encoding='utf-8')
                tree = ast.parse(source, filename=cand_path)
            except (OSError, UnicodeDecodeError, SyntaxError):
                continue
        imports = _extract_file_imports(tree, cand_path)
        _scan_calls_in_node(
            tree,
            targets_by_name,
            cand_path,
            imports,
            None,
            frozenset(),
            findings,
        )
    return findings


def _is_broad_exception_type(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name):
        return exc_type.id in ('Exception', 'BaseException')
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_type(elt) for elt in exc_type.elts)
    return False


def _is_noop_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    )


def _range_hits_lines(
    lineno: int, end_lineno: int | None, changed_lines: set[int]
) -> bool:
    last = end_lineno if end_lineno is not None else lineno
    return any(line in changed_lines for line in range(lineno, last + 1))


def _check_swallowed_exceptions(
    tree: ast.Module, rel_path: str, changed_lines: set[int]
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if not _range_hits_lines(node.lineno, node.end_lineno, changed_lines):
            continue
        if not _is_broad_exception_type(node.type):
            continue
        if node.body and all(_is_noop_stmt(stmt) for stmt in node.body):
            label = 'bare `except:`' if node.type is None else 'broad `except`'
            findings.append(
                {
                    'kind': 'swallowed_exception',
                    'file': rel_path,
                    'line': node.lineno,
                    'symbol': 'except',
                    'summary': f'{label} swallows error with no-op body at `{rel_path}:{node.lineno}`',
                }
            )
    return findings


def _is_open_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'open'
    )


def _walk_open_calls(
    node: ast.AST,
    rel_path: str,
    changed_lines: set[int],
    *,
    in_with_header: bool,
    findings: list[dict[str, object]],
) -> None:
    if isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            _walk_open_calls(
                item,
                rel_path,
                changed_lines,
                in_with_header=True,
                findings=findings,
            )
        for child in node.body:
            _walk_open_calls(
                child,
                rel_path,
                changed_lines,
                in_with_header=False,
                findings=findings,
            )
        return

    if isinstance(node, ast.Return) and node.value is not None:
        if _is_open_call(node.value):
            return

    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == 'enter_context'
        and len(node.args) == 1
        and _is_open_call(node.args[0])
    ):
        return

    if (
        _is_open_call(node)
        and not in_with_header
        and _range_hits_lines(node.lineno, node.end_lineno, changed_lines)
    ):
        findings.append(
            {
                'kind': 'unclosed_open',
                'file': rel_path,
                'line': node.lineno,
                'symbol': 'open',
                'summary': (
                    f'`open(...)` at `{rel_path}:{node.lineno}` is outside `with` '
                    'and not returned directly'
                ),
            }
        )

    for child in ast.iter_child_nodes(node):
        _walk_open_calls(
            child,
            rel_path,
            changed_lines,
            in_with_header=in_with_header,
            findings=findings,
        )


def _check_unclosed_opens(
    tree: ast.Module, rel_path: str, changed_lines: set[int]
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    _walk_open_calls(
        tree, rel_path, changed_lines, in_with_header=False, findings=findings
    )
    return findings


def _list_repo_test_files(repo_root: Path) -> list[str]:
    paths: list[str] | None = None
    if (repo_root / '.git').exists():
        try:
            result = subprocess.run(
                [
                    'git',
                    '-C',
                    str(repo_root),
                    'ls-files',
                    '-z',
                    '--cached',
                    '--others',
                    '--exclude-standard',
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_GIT_TIMEOUT_SECONDS,
                env=clean_git_env(),
            )
            if result.returncode == 0:
                paths = [
                    entry.decode('utf-8', errors='replace')
                    for entry in result.stdout.split(b'\0')
                    if entry
                ]
        except (OSError, subprocess.SubprocessError):
            paths = None
    if paths is None:
        paths = [
            Path(p).relative_to(repo_root).as_posix()
            for p in iter_files(str(repo_root))
        ]
    return sorted(
        rel
        for rel in paths
        if not is_excluded_rel(rel)
        and is_test_path(rel)
        and (repo_root / rel).is_file()
    )


def _check_untested_public_functions(
    repo_root: Path, candidates: list[tuple[str, int, str]]
) -> list[dict[str, object]]:
    if not candidates:
        return []
    names = sorted({name for _, _, name in candidates})
    pattern = re.compile(
        r'(?<![A-Za-z0-9_])(?:'
        + '|'.join(re.escape(name) for name in names)
        + r')(?![A-Za-z0-9_])'
    )
    referenced: set[str] = set()
    remaining = set(names)
    for rel in _list_repo_test_files(repo_root):
        if not remaining:
            break
        try:
            raw = (repo_root / rel).read_bytes()
        except OSError:
            continue
        if b'\0' in raw:
            continue
        text = raw.decode('utf-8', errors='replace')
        for match in pattern.finditer(text):
            token = match.group(0)
            if token in remaining:
                referenced.add(token)
                remaining.discard(token)

    findings: list[dict[str, object]] = []
    for rel_path, lineno, name in candidates:
        if name not in referenced:
            findings.append(
                {
                    'kind': 'untested_public_function',
                    'file': rel_path,
                    'line': lineno,
                    'symbol': name,
                    'summary': (
                        f'Added or modified public function `{name}` at '
                        f'`{rel_path}:{lineno}` has no references in test files'
                    ),
                }
            )
    return findings


def _func_span_hits(node: FunctionNode, changed_lines: set[int]) -> bool:
    start = min(
        [node.lineno, *(dec.lineno for dec in node.decorator_list)],
        default=node.lineno,
    )
    return _range_hits_lines(start, node.end_lineno, changed_lines)


def python_ast_equal(old_source: str, new_source: str) -> bool:
    """Return True when both sources parse to the same AST, positions ignored."""
    try:
        old_tree = ast.parse(old_source)
        new_tree = ast.parse(new_source)
    except (SyntaxError, ValueError):
        return False
    return ast.dump(old_tree) == ast.dump(new_tree)


def audit_python_diff(
    diff_text: str,
    repo_root: str | Path | None,
    baseline: str | None = 'HEAD',
    max_findings: int = _MAX_AST_FINDINGS,
) -> list[dict[str, object]]:
    """Run deterministic Python AST checks across changed .py files in diff_text."""
    if not diff_text or not repo_root:
        return []
    root = Path(repo_root)
    if not (root / '.git').exists():
        return []

    changed_lines_by_file, old_paths = _parse_diff_python_lines(diff_text)
    if not changed_lines_by_file:
        return []

    effective_baseline = _normalize_baseline(baseline)
    present_paths = _baseline_paths(
        root,
        effective_baseline,
        sorted({old_paths.get(path, path) for path in changed_lines_by_file}),
    )
    parsed_cache: dict[str, ast.Module] = {}
    narrowed: list[NarrowedCallable] = []
    public_func_candidates: list[tuple[str, int, str]] = []
    findings: list[dict[str, object]] = []

    for rel_path in sorted(changed_lines_by_file):
        target = root / rel_path
        if not target.is_file():
            continue
        try:
            current_source = target.read_text(encoding='utf-8')
            current_tree = ast.parse(current_source, filename=rel_path)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue

        parsed_cache[rel_path] = current_tree
        file_changed_lines = changed_lines_by_file[rel_path]

        findings.extend(
            _check_swallowed_exceptions(current_tree, rel_path, file_changed_lines)
        )
        findings.extend(
            _check_unclosed_opens(current_tree, rel_path, file_changed_lines)
        )

        cur_top, cur_methods = _collect_definitions(current_tree)

        base_rel = old_paths.get(rel_path, rel_path)
        base_known = True
        try:
            base_top, base_methods = _baseline_definitions(
                root, effective_baseline, base_rel, present_paths
            )
        except _BaselineUnknown:
            base_known = False
            base_top, base_methods = {}, {}

        for name, entries in cur_top.items():
            if len(entries) == 1 and len(base_top.get(name, ())) == 1:
                cur_node, cur_sig = entries[0]
                _, base_sig = base_top[name][0]
                if _is_signature_narrowed(base_sig, cur_sig):
                    narrowed.append(
                        NarrowedCallable(
                            rel_path=rel_path,
                            def_line=cur_node.lineno,
                            name=name,
                            class_name=None,
                            is_classmethod=False,
                            is_staticmethod=False,
                            old_sig=base_sig,
                            new_sig=cur_sig,
                        )
                    )

        for (cls_name, meth_name), entries in cur_methods.items():
            if (
                len(entries) == 1
                and len(base_methods.get((cls_name, meth_name), ())) == 1
            ):
                cur_node, cur_sig, is_cls, is_static = entries[0]
                _, base_sig, _, _ = base_methods[(cls_name, meth_name)][0]
                if _is_signature_narrowed(base_sig, cur_sig):
                    narrowed.append(
                        NarrowedCallable(
                            rel_path=rel_path,
                            def_line=cur_node.lineno,
                            name=meth_name,
                            class_name=cls_name,
                            is_classmethod=is_cls,
                            is_staticmethod=is_static,
                            old_sig=base_sig,
                            new_sig=cur_sig,
                        )
                    )

        if not is_test_path(rel_path):
            for name, entries in cur_top.items():
                if name.startswith('_'):
                    continue
                for cur_node, _ in entries:
                    if (base_known and name not in base_top) or _func_span_hits(
                        cur_node, file_changed_lines
                    ):
                        public_func_candidates.append((rel_path, cur_node.lineno, name))
                        break

    findings.extend(
        _check_narrowed_call_sites(
            root, narrowed, set(changed_lines_by_file), parsed_cache
        )
    )
    findings.extend(_check_untested_public_functions(root, public_func_candidates))

    findings.sort(
        key=lambda item: (
            str(item['file']),
            int(item['line']),
            str(item['kind']),
            str(item['symbol']),
        )
    )
    return findings[:max_findings]
