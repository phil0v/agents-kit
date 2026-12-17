#!/usr/bin/env python3
"""Select and slice review standard sections relevant to a scoped diff."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

CODE_EXTENSIONS = {
    '.py',
    '.go',
    '.java',
    '.kt',
    '.kts',
    '.ts',
    '.tsx',
    '.js',
    '.jsx',
    '.vue',
    '.svelte',
    '.php',
    '.sh',
    '.bash',
    '.rs',
}
FRONTEND_EXTENSIONS = {'.ts', '.tsx', '.js', '.jsx', '.vue', '.svelte'}
TEST_NAME_PATTERNS = (
    re.compile(r'^test_.+\.py$'),
    re.compile(r'^.+_test\.py$'),
    re.compile(r'^.+_test\.go$'),
    re.compile(r'^.+Test\.php$'),
    re.compile(r'^.+(?:Test|Tests|IT|Spec)\.(?:java|kt)$'),
    re.compile(r'^.+\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$'),
)
TEST_DIR_NAMES = {'test', 'tests', '__tests__', 'spec', 'specs'}

SIGNAL_PATTERNS = {
    'async': (
        'async ',
        'await ',
        'goroutine',
        'go func',
        'threading',
        'Promise',
        'suspend ',
        'Dispatchers.',
        'GlobalScope',
        'CompletableFuture',
        'StructuredTaskScope',
    ),
    'sql': (
        'SELECT ',
        'INSERT ',
        'UPDATE ',
        'sqlalchemy',
        'Doctrine',
        'database/sql',
        '@Query',
        '@Entity',
        'JdbcTemplate',
        'createNativeQuery',
        'PreparedStatement',
    ),
    'http': (
        'fetch(',
        'http.',
        'Request',
        'Response',
        'Route',
        'FastAPI',
        'Flask',
        'express',
        '@RestController',
        '@RequestMapping',
        'RestTemplate',
        'WebClient',
    ),
    'security': (
        'subprocess',
        'eval(',
        'exec(',
        'os.system',
        'innerHTML',
        'dangerouslySetInnerHTML',
        'pickle',
        'yaml.load',
        'ObjectInputStream',
        'XMLDecoder',
        'ProcessBuilder',
        'enableDefaultTyping',
        'activateDefaultTyping',
    ),
    'errors': (
        'except',
        'try:',
        'catch',
        'if err != nil',
        'panic(',
        'InterruptedException',
        'CancellationException',
    ),
    'state': ('useState', 'useEffect', 'ref(', 'reactive('),
}

SIGNAL_SECTION_KEYWORDS = {
    'async': (
        'async',
        'await',
        'concurren',
        'goroutine',
        'race',
        'promise',
        'context',
        'coroutine',
        'dispatcher',
    ),
    'sql': (
        'sql',
        'query',
        'n+1',
        'transaction',
        'doctrine',
        'database',
        'migration',
        'jpa',
        'entity',
        'spring',
    ),
    'http': (
        'http',
        'api',
        'route',
        'controller',
        'request',
        'response',
        'endpoint',
        'spring',
    ),
    'security': (
        'security',
        'inject',
        'xss',
        'csrf',
        'subprocess',
        'command',
        'secret',
        'input',
        'deserializ',
        'xxe',
    ),
    'errors': (
        'error',
        'except',
        'panic',
        'failure',
        'retry',
        'cleanup',
        'resource',
        'exception',
        'interrupted',
        'cancellation',
    ),
    'state': ('state', 'hook', 'effect', 'render', 'memo', 'reactive', 'component'),
}

CORE_HEADING_KEYWORDS = (
    'core',
    'overview',
    'principle',
    'structure',
    'naming',
    'import',
    'function',
    'boundar',
    'simplicity',
    'correctness',
    'typing',
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _is_test_path(rel_path):
    parts = rel_path.split('/')
    if any(part in TEST_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1]
    return any(pat.match(name) for pat in TEST_NAME_PATTERNS)


def _is_agent_config_path(rel_path):
    parts = rel_path.split('/')
    name = parts[-1]
    if name in (
        'SKILL.md',
        'AGENTS.md',
        'CLAUDE.md',
        'hooks.json',
        'hooks.toml',
        'plugin.json',
    ):
        return True
    if len(parts) >= 2 and parts[0] == 'roles' and name.endswith('.toml'):
        return True
    if len(parts) >= 2 and parts[0] == 'agents' and name.endswith('.md'):
        return True
    return False


def select_standards(rel_paths, contents_by_path):
    """Return ordered list of standard filenames relevant to the scoped paths."""
    selected = []

    def add(name):
        if name not in selected:
            selected.append(name)

    has_code = False
    has_test = False
    for rel_path in rel_paths:
        name = rel_path.rsplit('/', 1)[-1]
        ext = os.path.splitext(name)[1].lower()
        if ext == '.py':
            add('python.md')
        elif ext == '.go':
            add('golang.md')
        elif (
            ext in ('.java', '.kt', '.kts')
            or name == 'pom.xml'
            or name.startswith('build.gradle')
        ):
            add('jvm.md')
        elif (
            ext in FRONTEND_EXTENSIONS
            or name == 'package.json'
            or name.startswith(('next.config.', 'nuxt.config.'))
        ):
            add('frontend.md')
        elif ext == '.php' or (
            name == 'composer.json' and 'symfony/' in contents_by_path.get(rel_path, '')
        ):
            add('symfony.md')
        if _is_agent_config_path(rel_path):
            add('agent-config.md')
        if _is_test_path(rel_path):
            has_test = True
        if ext in CODE_EXTENSIONS:
            has_code = True

    if has_test:
        add('test-quality.md')
    if has_code:
        add('code-design.md')
        add('code-style.md')
    return selected


def detect_signals(contents_by_path):
    """Return sorted list of detected code/framework signals."""
    combined = '\n'.join(contents_by_path.values())
    found = [
        signal
        for signal, needles in SIGNAL_PATTERNS.items()
        if any(needle in combined for needle in needles)
    ]
    return sorted(found)


def discover_repo_rules(repo):
    """Find repository-local agent rule files relative to repo."""
    repo_path = Path(repo)
    rules = []
    for name in ('AGENTS.md', 'CLAUDE.md'):
        if (repo_path / name).is_file():
            rules.append(name)
    rules_dir = repo_path / '.agents' / 'rules'
    if rules_dir.is_dir():
        for md in sorted(rules_dir.glob('*.md')):
            if md.is_file():
                rules.append(md.relative_to(repo_path).as_posix())
    return rules


def parse_sections(markdown_text):
    """Split markdown on level-2 headings (## ), ignoring fenced code blocks."""
    sections = []
    current_heading = 'Overview'
    current_lines = []
    fence = None
    for line in markdown_text.splitlines():
        stripped = line.lstrip()
        fence_match = re.match(r'^(`{3,}|~{3,})', stripped)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
            elif (
                marker[0] == fence[0]
                and len(marker) >= fence[1]
                and stripped[len(marker) :].strip() == ''
            ):
                fence = None
        if fence is None and line.startswith('## '):
            body = '\n'.join(current_lines).strip()
            if body:
                sections.append((current_heading, body))
            current_heading = line[3:].strip()
            current_lines = []
        else:
            current_lines.append(line)
    tail = '\n'.join(current_lines).strip()
    if tail:
        sections.append((current_heading, tail))
    return sections


def _section_priority(heading, body, signals):
    haystack = (heading + '\n' + body).lower()
    score = 0
    for sig in signals:
        keywords = SIGNAL_SECTION_KEYWORDS.get(sig, ())
        if any(kw in haystack for kw in keywords):
            score += 10
    heading_lower = heading.lower()
    if any(kw in heading_lower for kw in CORE_HEADING_KEYWORDS):
        score += 2
    return score


def _load_rules_index(base_dir):
    index_path = base_dir / 'rules-index.json'
    if not index_path.is_file():
        return {}
    try:
        data = json.loads(index_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def slice_standards(standards_dir, selected_standards, signals, max_bytes):
    """Select and budget sections from selected_standards within max_bytes."""
    candidates = []
    base_dir = Path(standards_dir)
    rules_index = _load_rules_index(base_dir)
    for std_idx, std_name in enumerate(selected_standards):
        std_path = base_dir / std_name
        if not std_path.is_file():
            continue
        indexed_by_heading = {
            item['heading']: item.get('rule_ids') or []
            for item in rules_index.get(std_name, [])
            if isinstance(item, dict) and 'heading' in item
        }
        text = std_path.read_text(encoding='utf-8', errors='replace')
        for sec_idx, (heading, body) in enumerate(parse_sections(text)):
            score = _section_priority(heading, body, signals)
            if indexed_by_heading.get(heading):
                score += 1
            candidates.append((score, std_idx, sec_idx, std_name, heading, body))

    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    chosen = []
    used_bytes = 0
    truncated = False
    for score, _, _, std_name, heading, body in candidates:
        header = f'### {std_name} :: {heading}\n'
        chunk = f'{header}{body}\n'
        chunk_bytes = len(chunk.encode('utf-8'))
        if used_bytes + chunk_bytes > max_bytes:
            remaining = max_bytes - used_bytes - len(header.encode('utf-8')) - 20
            if not chosen and remaining > 40:
                encoded = body.encode('utf-8')[:remaining].decode(
                    'utf-8', errors='ignore'
                )
                chosen.append(
                    {
                        'standard': std_name,
                        'heading': heading,
                        'priority': score,
                        'body': encoded.rstrip() + '\n... truncated',
                    }
                )
            truncated = True
            break
        chosen.append(
            {
                'standard': std_name,
                'heading': heading,
                'priority': score,
                'body': body,
            }
        )
        used_bytes += chunk_bytes
    return chosen, truncated


def _resolve_repo_files(repo, raw_paths):
    repo_root = Path(repo).resolve(strict=True)
    if not repo_root.is_dir():
        raise ValueError(f'--repo is not a directory: {repo}')
    resolved = []
    for raw in raw_paths:
        if not raw or '\0' in raw:
            raise ValueError(f'invalid path: {raw!r}')
        cand = Path(raw)
        if '..' in cand.parts:
            raise ValueError(f'escaping path: {raw}')
        full = cand if cand.is_absolute() else repo_root / cand
        real = full.resolve()
        if not real.is_relative_to(repo_root):
            raise ValueError(f'path is outside --repo: {raw}')
        if not real.is_file():
            raise ValueError(f'not a regular file: {raw}')
        resolved.append((real.relative_to(repo_root).as_posix(), real))
    return str(repo_root), resolved


def render_text(result):
    lines = [
        f"repository: {result['repository']}",
        f"selected_standards: {', '.join(result['selected_standards']) or 'none'}",
        f"signals: {', '.join(result['signals']) or 'none'}",
        f"repo_rules: {', '.join(result['repo_rules']) or 'none'}",
    ]
    for sec in result['sections']:
        lines.append('')
        lines.append(f"### {sec['standard']} :: {sec['heading']}")
        lines.append(sec['body'])
    if result['truncated']:
        lines.append('')
        lines.append('... truncated to max-bytes')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    default_std_dir = Path(__file__).resolve().parent.parent / 'references'
    parser = Parser(
        description='Slice review standards relevant to a scoped set of files.'
    )
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--files-from', type=Path)
    parser.add_argument('--standards-dir', type=Path, default=default_std_dir)
    parser.add_argument('--max-bytes', type=int, default=8192)
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    parser.add_argument('files', nargs='*')
    try:
        args = parser.parse_args(argv)
        if args.max_bytes <= 0:
            raise ValueError('--max-bytes must be positive')
        raw_files = list(args.files)
        if args.files_from is not None:
            listed = json.loads(args.files_from.read_text(encoding='utf-8'))
            if not isinstance(listed, list) or not all(
                isinstance(i, str) for i in listed
            ):
                raise ValueError('--files-from must be a JSON list of paths')
            raw_files.extend(listed)
        if not raw_files:
            raise ValueError('at least one file or --files-from is required')
        repo_root, file_pairs = _resolve_repo_files(args.repo, raw_files)
        contents = {
            rel: real.read_text(encoding='utf-8', errors='replace')
            for rel, real in file_pairs
        }
        rel_paths = [rel for rel, _ in file_pairs]
        selected = select_standards(rel_paths, contents)
        signals = detect_signals(contents)
        sections, truncated = slice_standards(
            args.standards_dir, selected, signals, args.max_bytes
        )
        result = {
            'repository': repo_root,
            'files': rel_paths,
            'selected_standards': selected,
            'signals': signals,
            'repo_rules': discover_repo_rules(repo_root),
            'sections': sections,
            'truncated': truncated,
        }
        if args.format == 'json':
            sys.stdout.write(
                json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True) + '\n'
            )
        else:
            sys.stdout.write(render_text(result))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
