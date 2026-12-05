#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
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
TRUNCATED = '... truncated'

DECLARATION_PATTERNS = {
    '.go': (
        r'^func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)\s*\(',
        r'^(?:type|var|const)\s+(?P<name>[A-Za-z_]\w*)\b',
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

TEST_NAME_PATTERNS = (
    re.compile(r'^test_.+\.py$'),
    re.compile(r'^.+_test\.py$'),
    re.compile(r'^.+_test\.go$'),
    re.compile(r'^.+Test\.php$'),
    re.compile(r'^.+\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$'),
)
TEST_DIRECTORY_NAMES = {'test', 'tests', '__tests__', 'spec', 'specs'}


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


def related_contexts(root, analyses):
    contexts = {}
    for entry, _ in analyses:
        if not entry['supported']:
            continue
        relative = entry['path']
        unique_names = list(
            dict.fromkeys(symbol['name'] for symbol in entry['outline'])
        )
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
    for relpath, lines in repository.iter_text_lines(root):
        basename = os.path.basename(relpath)
        base_stem = Path(basename).stem
        test_named = any(item.match(basename) for item in TEST_NAME_PATTERNS)
        test_located = bool(set(Path(relpath).parts[:-1]) & TEST_DIRECTORY_NAMES)
        for relative, context in contexts.items():
            stem = context['stem']
            if (test_named or test_located) and (stem == base_stem or stem in basename):
                context['candidates'].append(relpath)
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
        content = source.read()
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
    text = '\n'.join(lines) + '\n'
    encoded = text.encode('utf-8')
    if len(encoded) > MAX_OUTPUT_BYTES:
        trailer = f'\n{TRUNCATED}: output\n'
        trailer_bytes = trailer.encode('utf-8')
        limit = max(0, MAX_OUTPUT_BYTES - len(trailer_bytes))
        return encoded[:limit].decode('utf-8', errors='ignore') + trailer
    return text


def bounded_json(result):
    payload = json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True)
    if len(payload.encode()) < MAX_OUTPUT_BYTES:
        return payload
    omitted = []
    result['omitted_files'] = []
    result['omitted_count'] = 0
    while len(payload.encode()) >= MAX_OUTPUT_BYTES and result['files']:
        dropped = result['files'].pop()
        omitted.append(dropped['path'])
        result['omitted_count'] = len(omitted)
        payload = json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True)
    for path in omitted:
        result['omitted_files'].append(path)
        candidate = json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True)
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
    parser.add_argument('files', nargs='*')
    try:
        try:
            args = parser.parse_args()
            role, model = args.role, args.model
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
            result = {
                'repository': root,
                'files': analyze_files(root, relative_paths),
            }
            output = (
                bounded_json(result) + '\n'
                if args.format == 'json'
                else render_text(result)
            )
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
