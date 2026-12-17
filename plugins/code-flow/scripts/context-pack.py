#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _metrics
import markdown_fences
import repository

MAX_OUTLINE_ENTRIES = 20
MAX_IMPORTS = 20
MAX_CALLER_NAMES = 10
MAX_HITS_PER_SYMBOL = 5
MAX_TESTS = 10
MAX_OUTPUT_BYTES = 65536
DEFAULT_MAX_STANDARD_BYTES = 16384
TRUNCATION_TRAILER_RESERVE_BYTES = 20
MIN_TRUNCATED_SECTION_BYTES = 40
SIGNAL_MATCH_WEIGHT = 10
CORE_HEADING_WEIGHT = 2
TRUNCATED = '... truncated'
STOP_CALLER_SYMBOLS = frozenset(
    {'main', 'run', 'init', 'get', 'set', 'test', 'setup', 'teardown', 'close', 'open'}
)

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

DECLARATION_PATTERNS = {
    '.go': (
        r'^func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)\s*\(',
        r'^(?:type|var|const)\s+(?P<name>[A-Za-z_]\w*)\b',
    ),
    '.java': (
        r'^\s*(?:(?:public|protected|private|abstract|final|sealed|non-sealed|static)\s+)*(?:class|interface|record|enum)\s+(?P<name>[A-Za-z_]\w*)\b',
        r'^\s+(?:@\w+(?:\([^)]*\))?\s+)*(?:public|protected|private)\s+(?:(?:static|final|synchronized|default|abstract)\s+)*(?:<[^>]+>\s+)?(?:[\w.?\[\]]+(?:<[^()=;]*>)?(?:\[\])*\s+)?(?P<name>[A-Za-z_]\w*)\s*\(',
    ),
    '.md': (r'^#{1,6}\s+(?P<name>\S(?:.*?\S)?)(?:\s+#+)?\s*$',),
    '.py': (
        r'^(?:async\s+)?def\s+(?P<name>[A-Za-z_]\w*)\s*\(',
        r'^class\s+(?P<name>[A-Za-z_]\w*)\b',
        r'^\s+(?:async\s+)?def\s+(?P<name>[A-Za-z_]\w*)\s*\(',
    ),
    '.php': (
        r'^(?:final\s+|abstract\s+)?class\s+(?P<name>[A-Za-z_]\w*)\b',
        r'^(?:interface|trait|enum)\s+(?P<name>[A-Za-z_]\w*)\b',
        r'^\s*(?:(?:public|protected|private|static|final|abstract)\s+)*function\s+(?P<name>[A-Za-z_]\w*)\s*\(',
    ),
    '.sh': (
        r'^(?P<name>[A-Za-z_]\w*)\s*\(\s*\)\s*\{',
        r'^function\s+(?P<name>[A-Za-z_]\w*)\b',
    ),
    '.toml': (
        r'^\[(?P<name>[^\][]+)\]\s*$',
        r'^(?P<name>[A-Za-z_]\w*)\s*=',
    ),
}
KOTLIN_DECLARATIONS = (
    r'^\s*(?:(?:public|internal|private|protected|abstract|open|final|sealed|data|value|inner|enum|annotation)\s+)*(?:class|interface|object)\s+(?P<name>[A-Za-z_]\w*)\b',
    r'^\s*(?:(?:public|internal|private|protected|override|open|final|abstract|suspend|inline|tailrec|operator|infix|external)\s+)*fun\s+(?:<[^>]+>\s+)?(?:[\w.]+(?:<[^()=]*>)?\??\.)?(?P<name>[A-Za-z_]\w*)\s*\(',
)
DECLARATION_PATTERNS['.kt'] = KOTLIN_DECLARATIONS
DECLARATION_PATTERNS['.kts'] = KOTLIN_DECLARATIONS
TYPESCRIPT_DECLARATIONS = (
    r'^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+(?P<name>[A-Za-z_]\w*)',
    r'^(?:export\s+)?(?:abstract\s+)?class\s+(?P<name>[A-Za-z_]\w*)\b',
    r'^(?:export\s+)?(?:interface|type|enum)\s+(?P<name>[A-Za-z_]\w*)\b',
    r'^(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_]\w*)\b',
)
TYPESCRIPT_EXTENSIONS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')
for extension in TYPESCRIPT_EXTENSIONS:
    DECLARATION_PATTERNS[extension] = TYPESCRIPT_DECLARATIONS
DECLARATION_PATTERNS['.bash'] = DECLARATION_PATTERNS['.sh']

IMPORT_PATTERNS = {
    '.go': (
        r'^import\s+(?:\w+\s+)?"(?P<module>[^"]+)"',
        r'^\s*(?:[._\w]+\s+)?"(?P<module>[^"]+)"',
    ),
    '.java': (r'^import\s+(?:static\s+)?(?P<module>[\w.*]+)\s*;',),
    '.kt': (r'^import\s+(?P<module>[\w.*]+)',),
    '.md': (),
    '.py': (r'^import\s+(?P<module>[\w.]+)', r'^from\s+(?P<module>[\w.]+)\s+import\b'),
    '.php': (
        r'^use\s+(?P<module>[\\\w]+)\s*;',
        r'^require(?:_once)?\s+["\'](?P<module>[^"\']+)["\']',
    ),
    '.sh': (r'^(?:source|\.)\s+(?P<module>\S+)',),
    '.toml': (),
}
TYPESCRIPT_IMPORTS = (
    r'^import\s+.*?from\s+["\'](?P<module>[^"\']+)["\']',
    r'^import\s+["\'](?P<module>[^"\']+)["\']',
    r'^\s*(?:const|let|var)\s+\w+\s*=\s*require\(["\'](?P<module>[^"\']+)["\']\)',
)
for extension in TYPESCRIPT_EXTENSIONS:
    IMPORT_PATTERNS[extension] = TYPESCRIPT_IMPORTS
IMPORT_PATTERNS['.bash'] = IMPORT_PATTERNS['.sh']
IMPORT_PATTERNS['.kts'] = IMPORT_PATTERNS['.kt']


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def outline(lines, patterns):
    compiled = [re.compile(pattern) for pattern in patterns]
    entries = []
    for number, line in enumerate(lines, start=1):
        for pattern in compiled:
            match = pattern.match(line)
            if match:
                entries.append({'name': match.group('name'), 'line': number})
                break
    return entries


def imports(lines, patterns):
    compiled = [re.compile(pattern) for pattern in patterns]
    modules = []
    for line in lines:
        for pattern in compiled:
            match = pattern.match(line)
            if match:
                modules.append(match.group('module'))
                break
    return modules


def _match_test_candidates(relpath, contexts):
    if not repository.is_test_path(relpath):
        return
    basename = os.path.basename(relpath)
    base_stem = Path(basename).stem
    for context in contexts.values():
        stem = context['stem']
        if stem == base_stem or stem in basename:
            context['candidates'].append(relpath)


def _git_grep_callers_and_tests(root, contexts, all_names):
    """Use git grep and git ls-files for O(hits) caller and test discovery."""
    if not os.path.exists(os.path.join(root, '.git')):
        return False
    try:
        ls_proc = subprocess.run(
            [
                'git',
                '-C',
                str(root),
                'ls-files',
                '--cached',
                '--others',
                '--exclude-standard',
                '-z',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if ls_proc.returncode != 0:
        return False
    repo_files = [os.fsdecode(part) for part in ls_proc.stdout.split(b'\0') if part]
    repo_file_set = {
        relpath
        for relpath in repo_files
        if not any(
            part in repository.EXCLUDED_DIRECTORY_NAMES
            for part in relpath.split('/')[:-1]
        )
    }
    for relpath in sorted(repo_file_set):
        _match_test_candidates(relpath, contexts)

    search_names = [
        name
        for name in all_names
        if len(name) >= 2 and name.lower() not in STOP_CALLER_SYMBOLS
    ]
    if not search_names:
        return True

    batch_size = 40
    for start in range(0, len(search_names), batch_size):
        batch = search_names[start : start + batch_size]
        cmd = [
            'git',
            '-C',
            str(root),
            'grep',
            '-n',
            '-I',
            '-F',
            '-w',
            '--untracked',
            '--exclude-standard',
        ]
        for name in batch:
            cmd.extend(['-e', name])
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if proc.returncode not in (0, 1):
            return False
        if proc.returncode == 1 or not proc.stdout:
            continue
        batch_regex = re.compile(
            r'\b(?:' + '|'.join(re.escape(n) for n in batch) + r')\b'
        )
        for raw_line in os.fsdecode(proc.stdout).splitlines():
            parts = raw_line.split(':', 2)
            if len(parts) < 3:
                continue
            relpath, line_no, text = parts
            if relpath not in repo_file_set:
                continue
            for name in {m.group() for m in batch_regex.finditer(text)}:
                for relative, context in contexts.items():
                    if relpath != relative and name in context['hits']:
                        context['hits'][name].append(f'{relpath}:{line_no}')
    return True


def related_contexts(root, analyses):
    contexts = {}
    all_names = []
    seen_names = set()
    for entry, _ in analyses:
        if not entry['supported']:
            continue
        relative = entry['path']
        unique_names = list(
            dict.fromkeys(symbol['name'] for symbol in entry['outline'])
        )
        for name in unique_names:
            if name not in seen_names:
                seen_names.add(name)
                all_names.append(name)
        pattern = (
            re.compile(
                r'\b(?:' + '|'.join(re.escape(name) for name in unique_names) + r')\b'
            )
            if unique_names
            else None
        )
        contexts[relative] = {
            'stem': Path(relative).stem,
            'pattern': pattern,
            'hits': {name: [] for name in unique_names},
            'candidates': [],
        }
    if not contexts:
        return contexts
    if not _git_grep_callers_and_tests(root, contexts, all_names):
        for relpath, lines in repository.iter_text_lines(root):
            _match_test_candidates(relpath, contexts)
            for relative, context in contexts.items():
                pattern = context['pattern']
                if pattern is None or relpath == relative:
                    continue
                for number, line in enumerate(lines, start=1):
                    for name in {match.group() for match in pattern.finditer(line)}:
                        context['hits'][name].append(f'{relpath}:{number}')
    return {
        relative: (context['hits'], context['candidates'])
        for relative, context in contexts.items()
    }


def blank_fenced_lines(lines):
    visible = dict(markdown_fences.unfenced_lines(lines))
    return [visible.get(number, '') for number in range(1, len(lines) + 1)]


def _open_regular_bytes(path, relative):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(path, flags)
    try:
        source = os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise
    with source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError(f'not a regular file: {relative}')
        return source.read()


def analyze(root, relative):
    path = os.path.join(root, relative)
    extension = Path(relative).suffix
    entry = {'path': relative, 'language': extension or None}
    try:
        metadata = os.lstat(path)
    except OSError:
        entry['supported'] = False
        return entry, {}
    if stat.S_ISLNK(metadata.st_mode):
        entry['supported'] = False
        entry['symlink_target'] = os.readlink(path)
        return entry, {}
    if not stat.S_ISREG(metadata.st_mode) or extension not in DECLARATION_PATTERNS:
        entry['supported'] = False
        return entry, {}
    entry['supported'] = True
    content = _open_regular_bytes(path, relative)
    lines = [line.decode('utf-8', errors='replace') for line in content.splitlines()]
    if extension == '.md':
        lines = blank_fenced_lines(lines)
    symbols = outline(lines, DECLARATION_PATTERNS[extension])
    truncated = {}
    if len(symbols) > MAX_OUTLINE_ENTRIES:
        symbols = symbols[:MAX_OUTLINE_ENTRIES]
        truncated['outline'] = True
    modules = imports(lines, IMPORT_PATTERNS[extension])
    if len(modules) > MAX_IMPORTS:
        modules = modules[:MAX_IMPORTS]
        truncated['imports'] = True
    entry['outline'] = symbols
    entry['imports'] = modules
    return entry, truncated


def bound_related(entry, truncated, hits_by_name, candidates):
    references = {name: hits for name, hits in hits_by_name.items() if hits}
    tests = sorted(candidates)
    if len(references) > MAX_CALLER_NAMES:
        references = dict(list(references.items())[:MAX_CALLER_NAMES])
        truncated['callers'] = True
    for name, hits in references.items():
        if len(hits) > MAX_HITS_PER_SYMBOL:
            references[name] = hits[:MAX_HITS_PER_SYMBOL]
            truncated.setdefault('callers', True)
    if len(tests) > MAX_TESTS:
        tests = tests[:MAX_TESTS]
        truncated['tests'] = True
    entry['callers'] = references
    entry['tests'] = tests
    if truncated:
        entry['truncated'] = sorted(truncated)


def analyze_files(root, relative_paths):
    analyses = [analyze(root, relative) for relative in relative_paths]
    contexts = related_contexts(root, analyses)
    for entry, truncated in analyses:
        if not entry['supported']:
            continue
        hits_by_name, candidates = contexts[entry['path']]
        bound_related(entry, truncated, hits_by_name, candidates)
    return [entry for entry, _ in analyses]


def recommend_standards(relative_paths, standards_dir):
    """Return [{standard, reason}] recommendations matched to existing standards."""
    reasons = {}
    for rel in relative_paths:
        name = rel.rsplit('/', 1)[-1]
        ext = os.path.splitext(name)[1].lower()
        if ext == '.py':
            reasons.setdefault('python.md', 'Python source files in scope')
        elif ext == '.go':
            reasons.setdefault('golang.md', 'Go source files in scope')
        elif (
            ext in ('.java', '.kt', '.kts')
            or name == 'pom.xml'
            or name.startswith('build.gradle')
        ):
            reasons.setdefault(
                'jvm.md', 'Java or Kotlin source or build files in scope'
            )
        elif (
            ext in TYPESCRIPT_EXTENSIONS
            or ext in ('.vue', '.svelte')
            or name == 'package.json'
        ):
            reasons.setdefault(
                'frontend.md', 'Frontend source or package files in scope'
            )
        elif ext == '.php':
            reasons.setdefault('symfony.md', 'PHP source files in scope')
        if name in (
            'SKILL.md',
            'AGENTS.md',
            'CLAUDE.md',
            'hooks.json',
            'hooks.toml',
            'plugin.json',
        ) or (rel.startswith(('roles/', 'agents/'))):
            reasons.setdefault(
                'agent-config.md', 'Agent configuration or skill files in scope'
            )
        if repository.is_test_path(rel):
            reasons.setdefault('test-quality.md', 'Test files in scope')
        if ext in (
            '.py',
            '.go',
            '.java',
            '.kt',
            '.kts',
            '.php',
            '.sh',
            '.bash',
            '.rs',
            '.vue',
            '.svelte',
            *TYPESCRIPT_EXTENSIONS,
        ):
            reasons.setdefault('code-design.md', 'Executable code files in scope')
            reasons.setdefault('code-style.md', 'Executable code files in scope')

    std_root = Path(standards_dir)
    recommended = []
    for std_name, reason in reasons.items():
        if (std_root / std_name).is_file():
            recommended.append({'standard': std_name, 'reason': reason})
    return recommended


def _collect_file_contents(root, relative_paths):
    contents = {}
    for relative in relative_paths:
        if relative in contents:
            continue
        path = os.path.join(root, relative)
        try:
            metadata = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(metadata.st_mode):
            continue
        raw = _open_regular_bytes(path, relative)
        if b'\0' in raw:
            continue
        contents[relative] = raw.decode('utf-8', errors='replace')
    return contents


def detect_signals(contents_by_path):
    combined = '\n'.join(contents_by_path.values())
    found = [
        signal
        for signal, needles in SIGNAL_PATTERNS.items()
        if any(needle in combined for needle in needles)
    ]
    return sorted(found)


def parse_sections(markdown_text):
    lines = markdown_text.splitlines()
    visible = {number for number, _ in markdown_fences.unfenced_lines(lines)}
    sections = []
    current_heading = 'Overview'
    current_lines = []
    for number, line in enumerate(lines, start=1):
        if number in visible and line.startswith('## '):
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
    for signal in signals:
        keywords = SIGNAL_SECTION_KEYWORDS.get(signal, ())
        if any(keyword in haystack for keyword in keywords):
            score += SIGNAL_MATCH_WEIGHT
    heading_lower = heading.lower()
    if any(keyword in heading_lower for keyword in CORE_HEADING_KEYWORDS):
        score += CORE_HEADING_WEIGHT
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
    candidates = []
    base_dir = Path(standards_dir)
    rules_index = _load_rules_index(base_dir)
    for standard_index, standard_name in enumerate(selected_standards):
        standard_path = base_dir / standard_name
        if not standard_path.is_file():
            continue
        indexed_by_heading = {
            item['heading']: item.get('rule_ids') or []
            for item in rules_index.get(standard_name, [])
            if isinstance(item, dict) and 'heading' in item
        }
        text = standard_path.read_text(encoding='utf-8', errors='replace')
        for section_index, (heading, body) in enumerate(parse_sections(text)):
            score = _section_priority(heading, body, signals)
            if indexed_by_heading.get(heading):
                score += 1
            candidates.append(
                (score, standard_index, section_index, standard_name, heading, body)
            )

    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    chosen = []
    used_bytes = 0
    truncated = False
    for score, _, _, standard_name, heading, body in candidates:
        header = f'### {standard_name} :: {heading}\n'
        chunk = f'{header}{body}\n'
        chunk_bytes = len(chunk.encode('utf-8'))
        if used_bytes + chunk_bytes > max_bytes:
            remaining = (
                max_bytes
                - used_bytes
                - len(header.encode('utf-8'))
                - TRUNCATION_TRAILER_RESERVE_BYTES
            )
            if not chosen and remaining > MIN_TRUNCATED_SECTION_BYTES:
                clipped_body = body.encode('utf-8')[:remaining].decode(
                    'utf-8', errors='ignore'
                )
                chosen.append(
                    {
                        'standard': standard_name,
                        'heading': heading,
                        'priority': score,
                        'body': clipped_body.rstrip() + f'\n{TRUNCATED}',
                    }
                )
            truncated = True
            break
        chosen.append(
            {
                'standard': standard_name,
                'heading': heading,
                'priority': score,
                'body': body,
            }
        )
        used_bytes += chunk_bytes
    return chosen, truncated


def build_sliced_standards(root, relative_paths, standards_dir, max_bytes):
    selected = [
        item['standard'] for item in recommend_standards(relative_paths, standards_dir)
    ]
    contents = _collect_file_contents(root, relative_paths)
    signals = detect_signals(contents)
    sections, truncated = slice_standards(standards_dir, selected, signals, max_bytes)
    return {
        'selected_standards': selected,
        'signals': signals,
        'sections': sections,
        'truncated': truncated,
    }


def render_text(result):
    lines = [f"repository: {result['repository']}"]
    for entry in result['files']:
        lines.append(f"== {entry['path']}")
        if entry.get('symlink_target') is not None:
            lines.append(f"  symlink: {entry['symlink_target']}")
            continue
        if not entry.get('supported'):
            lines.append('  unsupported file type')
            continue
        lines.append('  outline:')
        for symbol in entry['outline']:
            lines.append(f"    {symbol['line']}: {symbol['name']}")
        lines.append('  imports:')
        for module in entry['imports']:
            lines.append(f'    {module}')
        lines.append('  callers:')
        for name, hits in entry['callers'].items():
            lines.append(f"    {name}: {', '.join(hits)}")
        lines.append('  tests:')
        for test in entry['tests']:
            lines.append(f'    {test}')
        if entry.get('truncated'):
            lines.append(f"  {TRUNCATED}: {', '.join(entry['truncated'])}")
    if 'recommended_standards' in result:
        lines.append('recommended_standards:')
        for rec in result['recommended_standards']:
            lines.append(f"  {rec['standard']}: {rec['reason']}")
    if 'sliced_standards' in result:
        sliced = result['sliced_standards']
        lines.append('sliced_standards:')
        lines.append(
            f"  selected_standards: {', '.join(sliced['selected_standards']) or 'none'}"
        )
        lines.append(f"  signals: {', '.join(sliced['signals']) or 'none'}")
        for section in sliced['sections']:
            lines.append('')
            lines.append(f"### {section['standard']} :: {section['heading']}")
            lines.append(section['body'])
        if sliced['truncated']:
            lines.append('')
            lines.append('... truncated to max-standard-bytes')
    text = '\n'.join(lines) + '\n'
    encoded = text.encode('utf-8')
    if len(encoded) > MAX_OUTPUT_BYTES:
        trailer = f'\n{TRUNCATED}: output\n'
        trailer_bytes = trailer.encode('utf-8')
        limit = max(0, MAX_OUTPUT_BYTES - len(trailer_bytes))
        return encoded[:limit].decode('utf-8', errors='ignore') + trailer
    return text


def _serialize_json(result):
    return json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True)


def bounded_json(result):
    payload = _serialize_json(result)
    if len(payload.encode()) < MAX_OUTPUT_BYTES:
        return payload
    sliced = result.get('sliced_standards')
    sections = sliced.get('sections', []) if sliced else []
    while len(payload.encode()) >= MAX_OUTPUT_BYTES and sections:
        sections.pop()
        sliced['truncated'] = True
        payload = _serialize_json(result)
    if len(payload.encode()) < MAX_OUTPUT_BYTES:
        return payload
    omitted = []
    result['omitted_files'] = []
    result['omitted_count'] = 0
    while len(payload.encode()) >= MAX_OUTPUT_BYTES and result['files']:
        dropped = result['files'].pop()
        omitted.append(dropped['path'])
        result['omitted_count'] = len(omitted)
        payload = _serialize_json(result)
    for path in omitted:
        result['omitted_files'].append(path)
        candidate = _serialize_json(result)
        if len(candidate.encode()) >= MAX_OUTPUT_BYTES:
            result['omitted_files'].pop()
            break
        payload = candidate
    return payload


def _record_run(status, started, role=None, model=None):
    _metrics.record_run(
        'context-pack', status, started, __file__, role=role, model=model
    )


def _canonical_repo_path(root, raw_path):
    if not raw_path or '\0' in raw_path or raw_path.endswith(('/', os.sep)):
        raise ValueError(f'invalid path: {raw_path}')
    candidate = Path(raw_path)
    if '..' in candidate.parts:
        raise ValueError(f'escaping path: {raw_path}')
    full = str(candidate) if candidate.is_absolute() else os.path.join(root, raw_path)
    if os.path.basename(full) in ('', '.', '..'):
        raise ValueError(f'invalid path: {raw_path}')
    parent_real = os.path.realpath(os.path.dirname(full))
    try:
        parent_inside = os.path.commonpath([parent_real, root]) == root
    except ValueError:
        parent_inside = False
    if not parent_inside:
        raise ValueError(f'path is outside --repo: {raw_path}')
    normalized = os.path.join(parent_real, os.path.basename(full))
    try:
        metadata = os.lstat(normalized)
    except OSError as error:
        raise ValueError(f'no such file: {raw_path}') from error
    if stat.S_ISLNK(metadata.st_mode):
        target_real = os.path.realpath(normalized)
        try:
            inside = os.path.commonpath([target_real, root]) == root
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(f'symlink escapes --repo: {raw_path}')
    elif not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f'not a regular file: {raw_path}')
    return Path(os.path.relpath(normalized, root)).as_posix()


def _file_or_link_digest(path):
    target = Path(path)
    if os.path.islink(target):
        return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _pack_cache_path(cache_dir, root, relative_paths, args):
    if not (Path(root) / '.git').exists():
        return None
    try:
        head_proc = subprocess.run(
            ['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )
        head_sha = (
            head_proc.stdout.decode('utf-8', errors='replace').strip()
            if head_proc.returncode == 0
            else 'UNBORN'
        )
        status_proc = subprocess.run(
            ['git', '-C', str(root), 'status', '--porcelain=v1', '-z', '-uall'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if status_proc.returncode != 0:
        return None
    index_path = args.standards_dir / 'rules-index.json'
    rules_index_sha = (
        _file_or_link_digest(index_path) if index_path.is_file() else 'NONE'
    )
    standards_dir_resolved = None
    standards_digests = []
    if args.include_standards or args.slice_standards:
        std_dir = Path(os.path.realpath(args.standards_dir))
        standards_dir_resolved = str(std_dir)
        if std_dir.is_dir():
            for md_path in sorted(std_dir.glob('*.md'), key=lambda item: item.name):
                if md_path.is_file():
                    try:
                        standards_digests.append(
                            [
                                md_path.name,
                                hashlib.sha256(md_path.read_bytes()).hexdigest(),
                            ]
                        )
                    except OSError:
                        return None
    dirty_tokens = status_proc.stdout.split(b'\0')
    dirty_hashes = {}
    for entry in dirty_tokens:
        if len(entry) >= 4:
            rel = os.fsdecode(entry[3:])
            candidate = Path(root) / rel
            if os.path.lexists(candidate):
                try:
                    dirty_hashes[rel] = _file_or_link_digest(candidate)
                except OSError:
                    dirty_hashes[rel] = 'UNREADABLE'
    scope_hashes = {}
    for rel in sorted(set(relative_paths)):
        candidate = Path(root) / rel
        if os.path.lexists(candidate):
            try:
                scope_hashes[rel] = _file_or_link_digest(candidate)
            except OSError:
                return None
    payload = {
        'root': str(root),
        'head': head_sha,
        'status_sha': hashlib.sha256(status_proc.stdout).hexdigest(),
        'dirty_hashes': dirty_hashes,
        'scope_hashes': scope_hashes,
        'rules_index_sha': rules_index_sha,
        'standards_dir': standards_dir_resolved,
        'standards_digests': standards_digests,
        'format': args.format,
        'include_standards': bool(args.include_standards),
        'slice_standards': bool(args.slice_standards),
        'max_standard_bytes': args.max_standard_bytes,
    }
    key = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, sort_keys=True).encode('utf-8')
    ).hexdigest()
    return cache_dir / f'{key}.out'


def _write_pack_cache(cache_path, content):
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix='.tmp-', suffix='.out', dir=str(cache_path.parent)
        )
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
        os.replace(tmp_name, cache_path)
    except OSError:
        pass


def main():
    started = time.monotonic()
    status = 'fail'
    role = model = None
    parser = Parser(
        description='Emit a bounded context map for a set of repository files.'
    )
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--files-from', type=Path)
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    parser.add_argument('--role')
    parser.add_argument('--model')
    parser.add_argument(
        '--include-standards',
        action='store_true',
        help='include recommended_standards matched to the scoped files',
    )
    parser.add_argument(
        '--slice-standards',
        action='store_true',
        help='include signal-ranked sliced_standards matched to the scoped files',
    )
    parser.add_argument(
        '--max-standard-bytes',
        type=int,
        default=DEFAULT_MAX_STANDARD_BYTES,
        help='maximum UTF-8 bytes for sliced_standards sections',
    )
    parser.add_argument(
        '--standards-dir',
        type=Path,
        default=Path(__file__).resolve().parents[1] / 'standards',
    )
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('files', nargs='*')
    try:
        try:
            args = parser.parse_args()
            role, model = args.role, args.model
            if args.max_standard_bytes <= 0:
                raise ValueError('--max-standard-bytes must be positive')
            root = os.path.realpath(args.repo)
            if not os.path.isdir(root):
                raise ValueError(f'not a directory: {args.repo}')
            raw_paths = list(args.files)
            if args.files_from is not None:
                with open(args.files_from, encoding='utf-8') as source:
                    listed = json.load(source)
                if not isinstance(listed, list) or not all(
                    isinstance(item, str) for item in listed
                ):
                    raise ValueError(
                        'invalid --files-from: expected a JSON list of paths'
                    )
                raw_paths.extend(listed)
            if not raw_paths:
                raise ValueError('no files given')
            relative_paths = [_canonical_repo_path(root, path) for path in raw_paths]

            cache_path = None
            if not args.no_cache:
                raw_cache = args.cache_dir or os.environ.get(
                    'AGENTS_CONTEXT_PACK_CACHE_DIR'
                )
                if raw_cache:
                    cache_path = _pack_cache_path(
                        Path(raw_cache), root, relative_paths, args
                    )
            if cache_path is not None and cache_path.is_file():
                try:
                    sys.stdout.write(cache_path.read_text(encoding='utf-8'))
                    status = 'ok'
                    return 0
                except OSError:
                    pass

            result = {
                'repository': root,
                'files': analyze_files(root, relative_paths),
            }
            if args.include_standards:
                result['recommended_standards'] = recommend_standards(
                    relative_paths, args.standards_dir
                )
            if args.slice_standards:
                result['sliced_standards'] = build_sliced_standards(
                    root,
                    relative_paths,
                    args.standards_dir,
                    args.max_standard_bytes,
                )
            output = (
                bounded_json(result) + '\n'
                if args.format == 'json'
                else render_text(result)
            )
            if cache_path is not None:
                _write_pack_cache(cache_path, output)
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (OSError, ValueError) as error:
            print(json.dumps({'error': str(error)}, ensure_ascii=True, sort_keys=True))
            return 2
        sys.stdout.write(output)
        status = 'ok'
        return 0
    finally:
        _record_run(status, started, role, model)


if __name__ == '__main__':
    sys.exit(main())
