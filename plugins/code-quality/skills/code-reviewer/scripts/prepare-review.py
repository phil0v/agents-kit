#!/usr/bin/env python3
"""Compile scope, diffs, stack route, and sliced standards into one review packet."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
REFERENCES_DIR = SCRIPTS_DIR.parent / 'references'
_EXCLUDED_FACT_DIRS = frozenset(
    {
        '.git',
        '.hg',
        '.svn',
        '.venv',
        'venv',
        'node_modules',
        'vendor',
        'dist',
        'build',
        '__pycache__',
    }
)
_SYMBOL_DEF_PATTERNS = (
    re.compile(r'^(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\('),
    re.compile(r'^class\s+([A-Za-z_][A-Za-z0-9_]*)\b'),
    re.compile(
        r'^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\('
    ),
    re.compile(r'^(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b'),
    re.compile(
        r'^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)\s*=>|function\b)'
    ),
    re.compile(r'^func\s+(?:\([^)]+\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\('),
)


def _match_symbol_def(code_line):
    stripped = code_line.strip()
    if not stripped or stripped.startswith(('#', '//', '/*', '*')):
        return None
    for pattern in _SYMBOL_DEF_PATTERNS:
        match = pattern.match(stripped)
        if match:
            return match.group(1)
    return None


def _extract_diff_facts(diff_text, repo_root):
    if not diff_text:
        return {
            'removed_symbols': [],
            'changed_definitions': [],
            'residual_references': {},
        }
    current_file = None
    removed_defs = {}
    added_defs = {}
    for line in diff_text.splitlines():
        if line.startswith('diff --git '):
            current_file = None
            continue
        if line.startswith('+++ b/'):
            candidate = line[6:]
            if candidate != '/dev/null':
                current_file = candidate
            continue
        if line.startswith('--- a/'):
            if current_file is None and line[6:] != '/dev/null':
                current_file = line[6:]
            continue
        if line.startswith(('@@', '---', '+++')) or not current_file:
            continue
        if any(part in _EXCLUDED_FACT_DIRS for part in Path(current_file).parts):
            continue
        if line.startswith('-'):
            sym = _match_symbol_def(line[1:])
            if sym and len(sym) >= 3:
                removed_defs.setdefault(sym, set()).add(current_file)
        elif line.startswith('+'):
            sym = _match_symbol_def(line[1:])
            if sym and len(sym) >= 3:
                added_defs.setdefault(sym, set()).add(current_file)

    purely_removed = sorted(set(removed_defs) - set(added_defs))[:30]
    residual = {}
    if purely_removed and (repo_root / '.git').exists():
        cmd = ['git', '-C', str(repo_root), 'grep', '-n', '-I', '-F', '-w']
        for sym in purely_removed:
            cmd.extend(['-e', sym])
        cmd.append('--')
        try:
            res = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5
            )
            if res.returncode in (0, 1):
                pats = {
                    sym: re.compile(
                        rf'(?<![A-Za-z0-9_]){re.escape(sym)}(?![A-Za-z0-9_])'
                    )
                    for sym in purely_removed
                }
                for raw_line in res.stdout.splitlines():
                    parts = raw_line.split(':', 2)
                    if len(parts) < 3:
                        continue
                    rel_path, line_no, text = parts[0], parts[1], parts[2].strip()
                    if any(
                        part in _EXCLUDED_FACT_DIRS for part in Path(rel_path).parts
                    ):
                        continue
                    for sym, pat in pats.items():
                        items = residual.setdefault(sym, [])
                        if len(items) < 5 and pat.search(text):
                            items.append({'path': rel_path, 'line': line_no})
                residual = {k: v for k, v in residual.items() if v}
        except (OSError, subprocess.SubprocessError):
            residual = {}
    changed_defs = [
        {'symbol': sym, 'path': rel_path}
        for sym in sorted(added_defs)[:30]
        for rel_path in sorted(added_defs[sym])
    ][:30]
    removed_entries = [
        {'symbol': sym, 'files': sorted(removed_defs[sym])} for sym in purely_removed
    ]
    return {
        'removed_symbols': removed_entries,
        'changed_definitions': changed_defs,
        'residual_references': residual,
    }


def _load_sibling(module_name, filename):
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def detect_route(repo_root, reviewable_paths):
    """Deterministically select the primary review reference for the scoped change."""
    if not reviewable_paths:
        return 'code-reviewer.md'
    pkg_json = repo_root / 'package.json'
    pkg_text = (
        pkg_json.read_text(encoding='utf-8', errors='replace')
        if pkg_json.is_file()
        else ''
    )
    has_fe_dep = any(f'"{dep}"' in pkg_text for dep in ('react', 'next', 'vue', 'nuxt'))
    has_fe_ext = any(p.endswith(('.tsx', '.jsx', '.vue')) for p in reviewable_paths)
    if has_fe_dep and has_fe_ext:
        return 'frontend.md'

    comp_json = repo_root / 'composer.json'
    comp_text = (
        comp_json.read_text(encoding='utf-8', errors='replace')
        if comp_json.is_file()
        else ''
    )
    has_symfony_dep = (
        'symfony/symfony' in comp_text
        or 'symfony/flex' in comp_text
        or 'symfony/' in comp_text
    )
    has_symfony_tree = (
        (repo_root / 'symfony.lock').is_file()
        or (repo_root / 'bin' / 'console').is_file()
        or (repo_root / 'config').is_dir()
    )
    if (
        has_symfony_dep
        and has_symfony_tree
        and any(p.endswith('.php') or p == 'composer.json' for p in reviewable_paths)
    ):
        return 'symfony.md'

    slice_mod = _load_sibling('code_quality_standards_slice', 'standards-slice.py')
    if all(slice_mod._is_agent_config_path(p) for p in reviewable_paths):
        return 'agent-config.md'
    return 'code-reviewer.md'


def _collect_diff(repo_root, scope_info, bundle_files, scope_mod=None):
    if not bundle_files:
        return ''
    if scope_mod is None:
        scope_mod = _load_sibling('code_quality_review_scope', 'review-scope.py')
    mode = scope_info['mode']
    refs = scope_info['refs']
    if mode == 'range':
        base_sha, to_sha = scope_mod.merge_base(repo_root, refs['from'], refs['to'])
        diff_specs = [[base_sha, to_sha]]
    elif mode == 'commit':
        commit_sha = scope_mod.resolve_commit(repo_root, refs['commit'])
        base_sha = scope_mod.commit_parent_or_empty(repo_root, commit_sha)
        diff_specs = [[base_sha, commit_sha]]
    else:
        head_rc, _ = scope_mod.run_git(
            repo_root, 'rev-parse', '--verify', '--quiet', 'HEAD', allowed=(0, 1)
        )
        diff_specs = [['HEAD']] if head_rc == 0 else [['--cached'], []]
    common_args = [
        '--no-pager',
        'diff',
        '--no-ext-diff',
        '--no-textconv',
        '--no-color',
        '--no-relative',
        '--ignore-submodules=none',
        '--find-renames=50%',
    ]
    chunks = []
    for diff_args in diff_specs:
        for batch in scope_mod.chunk_literal_pathspecs(bundle_files):
            _, stdout = scope_mod.run_git(
                repo_root,
                *common_args,
                *diff_args,
                '--',
                *batch,
            )
            chunks.append(os.fsdecode(stdout))
    return ''.join(chunks)


def prepare_review(repo, mode_args, max_standards_bytes=12288):
    if max_standards_bytes <= 0:
        raise ValueError('--max-standards-bytes must be positive')
    scope_mod = _load_sibling('code_quality_review_scope', 'review-scope.py')
    slice_mod = _load_sibling('code_quality_standards_slice', 'standards-slice.py')

    parser = scope_mod.build_parser()
    args = parser.parse_args(['--repo', str(repo), *mode_args])
    mode = scope_mod.resolve_mode(args)
    explicit_max_files = bool(getattr(args, 'max_files_explicit', False))
    max_files, max_lines = scope_mod.resolve_budgets(args)
    secret_patterns, default_excludes = scope_mod.load_defaults()
    exclude_patterns = [
        *default_excludes,
        *(scope_mod.compile_pattern(item) for item in args.exclude),
    ]
    repo_root, head = scope_mod.repository_context(args.repo)
    entries = scope_mod.collect_scope_entries(
        args.repo, repo_root, mode, args, head, secret_patterns, exclude_patterns
    )
    manifest = scope_mod.build_manifest(
        mode,
        args,
        head,
        entries,
        max_files,
        max_lines,
        explicit_max_files=explicit_max_files,
    )

    reviewable_paths = [
        entry['path'] for entry in manifest['files'] if entry['status'] == 'reviewable'
    ]
    route = detect_route(repo_root, reviewable_paths)
    existing_reviewable = [
        p
        for p in reviewable_paths
        if (repo_root / p).is_file() and not (repo_root / p).is_symlink()
    ]
    contents = {
        p: (repo_root / p).read_text(encoding='utf-8', errors='replace')
        for p in existing_reviewable
    }
    selected = (
        slice_mod.select_standards(existing_reviewable, contents)
        if existing_reviewable
        else []
    )
    signals = slice_mod.detect_signals(contents) if contents else []
    sections, truncated = slice_mod.slice_standards(
        REFERENCES_DIR, selected, signals, max_standards_bytes
    )

    bundles = []
    diff_chunks = []
    for bundle in manifest['bundles']:
        diff_text = _collect_diff(
            repo_root, manifest['scope'], bundle['files'], scope_mod=scope_mod
        )
        bundles.append({**bundle, 'diff': diff_text})
        if diff_text:
            diff_chunks.append(diff_text)

    combined_diff = '\n'.join(diff_chunks)[:262144]
    diff_facts = _extract_diff_facts(combined_diff, repo_root)

    return {
        'repository': str(repo_root),
        'route': route,
        'scope': manifest['scope'],
        'coverage': manifest['coverage'],
        'files': manifest['files'],
        'bundles': bundles,
        'diff_facts': diff_facts,
        'selected_standards': selected,
        'signals': signals,
        'repo_rules': slice_mod.discover_repo_rules(repo_root),
        'standards_sections': sections,
        'standards_truncated': truncated,
    }


def render_markdown(packet):
    lines = [
        f"# Compiled Review Packet ({packet['route']})",
        '',
        f"- Repository: `{packet['repository']}`",
        f"- Route: `{packet['route']}`",
        f"- Coverage: reviewable={packet['coverage']['reviewable']}, excluded={packet['coverage']['excluded']}, blocked={packet['coverage']['blocked']}, bundles={packet['coverage']['bundles']}",
        f"- Selected standards: {', '.join(packet['selected_standards']) or 'none'}",
        f"- Signals: {', '.join(packet['signals']) or 'none'}",
        f"- Repo rules: {', '.join(packet['repo_rules']) or 'none'}",
    ]
    facts = packet.get('diff_facts') or {}
    removed = facts.get('removed_symbols') or []
    changed = facts.get('changed_definitions') or []
    residual = facts.get('residual_references') or {}
    if removed or changed or residual:
        lines.extend(['', '## Diff facts', ''])
        if removed:
            lines.append(
                '- Removed symbol definitions: '
                + ', '.join(f'`{item["symbol"]}`' for item in removed[:15])
            )
        if residual:
            lines.append('- Residual references to removed symbols:')
            for sym in sorted(residual)[:15]:
                locs = ', '.join(
                    f'`{ref["path"]}:{ref["line"]}`' for ref in residual[sym][:5]
                )
                lines.append(f'  - `{sym}` -> {locs}')
        if changed:
            lines.append(
                '- Added or modified definitions: '
                + ', '.join(
                    f'`{item["symbol"]}` (`{item["path"]}`)' for item in changed[:15]
                )
            )
    for sec in packet['standards_sections']:
        lines.extend(['', f"### {sec['standard']} :: {sec['heading']}", sec['body']])
    for bundle in packet['bundles']:
        lines.extend(
            [
                '',
                f"## {bundle['id']} ({bundle['file_count']} files, {bundle['line_total']} lines)",
                '',
                'Files: ' + ', '.join(f'`{f}`' for f in bundle['files']),
            ]
        )
        if bundle.get('diff'):
            lines.extend(['', '```diff', bundle['diff'].rstrip('\n'), '```'])
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Prepare a complete compiled review packet in one call.'
    )
    parser.add_argument('--repo', default='.', type=Path)
    parser.add_argument('--format', choices=('json', 'markdown'), default='json')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--max-standards-bytes', type=int, default=12288)
    args, remainder = parser.parse_known_args(argv)
    try:
        packet = prepare_review(
            args.repo, remainder, max_standards_bytes=args.max_standards_bytes
        )
        output = (
            json.dumps(packet, ensure_ascii=True, indent=2) + '\n'
            if args.format == 'json'
            else render_markdown(packet)
        )
        if args.out is not None:
            args.out.write_text(output, encoding='utf-8')
        else:
            sys.stdout.write(output)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
