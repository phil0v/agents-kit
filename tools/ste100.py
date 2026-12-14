#!/usr/bin/env python3

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]

try:
    import tomllib  # novermin
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT / 'plugins' / 'code-flow' / 'scripts'))
    import _tomli as tomllib

DEFAULT_SCAN_PATHS = (
    'standards/',
    'roles/',
    'plugins/code-flow/references/',
    'plugins/code-flow/skills/',
    'plugins/local-guards/skills/',
    'plugins/usage-metrics/skills/',
    'skills/',
    'docs/',
    'README.md',
    'AGENTS.md',
    'plans/backlog/',
)
GENERATED_TREES = (
    'plugins/code-flow/standards/',
    'plugins/code-flow/roles/',
    'plugins/code-flow/harnesses/',
    'plugins/agy-agents/',
    'plugins/code-quality/skills/code-reviewer/',
)
SCANNED_SUFFIXES = ('.md', '.toml')
TOML_SCANNED_KEYS = ('description', 'instructions')
EXCERPT_LIMIT = 120
SPAN_PLACEHOLDER = '\u00a7'

RULE_MODAL = 'modal_token'
RULE_FILLER = 'filler_token'
RULE_SPELLING = 'spelling'
RULE_SLASH_PAIR = 'slash_pair'
RULE_PASSIVE = 'passive_voice'
RULE_ORDER = (
    RULE_MODAL,
    RULE_FILLER,
    RULE_SPELLING,
    RULE_SLASH_PAIR,
    RULE_PASSIVE,
)

TOKEN_HINTS = {
    RULE_MODAL: {
        "don't": 'write "do not"',
        'may': 'write "can" for a possibility or "is permitted" for a permission',
        'might': 'write "can" or "is possible"',
        'should': 'write "must" or "will"',
        'via': 'write "through"',
        'per': 'write "for each" or "according to"',
        'vs': 'write "compared with"',
        'versus': 'write "compared with"',
    },
    RULE_FILLER: {
        'require': 'write "need" or "must"',
        'required': 'write "necessary" or name the condition',
        'provide': 'name the thing that is given',
        'perform': 'use the direct verb',
        'obtain': 'write "get" or "read"',
        'determine': 'write "find" or "decide"',
        'prefer': 'state the rule',
        'avoid': 'state what to do',
        'whether': 'write an "if" clause',
        'multiple': 'write "many" or give the number',
        'additional': 'write "more" or "extra"',
        'currently': 'delete it',
        'automatically': 'delete it or write "with no operator action"',
        'existing': 'delete it',
        'remaining': 'write "left"',
        'otherwise': 'write "if not"',
        'thus': 'write "so"',
        'therefore': 'write "so"',
    },
}
US_SPELLINGS = {
    'licence': 'license',
    'synchronise': 'synchronize',
    'minimise': 'minimize',
    'hypothesise': 'hypothesize',
    'neighbouring': 'neighboring',
}

IMPERATIVE_VERBS = frozenset(
    '''
    accept add allow append apply archive ask assert assign attach audit avoid back
    batch bind block break bring build bump call cancel capture carry change check
    choose clean clear clone close collect combine commit compare compile compute
    configure confirm connect construct consume convert copy correct count cover create
    cut debug decide declare deduplicate defer define delegate delete deliver deny
    deploy derive describe design detect determine diff disable discard discover
    dispatch divide do document download drain drop edit emit enable enforce ensure
    enter erase escape estimate evaluate examine exclude execute exit expand explain
    export extend extract fail feed fetch filter find finish fix flag flush follow
    force fork format freeze gather generate get give go grant group grow guard handle
    hand hash help hide highlight hold honor identify ignore implement import include
    index infer inherit init initialize inject inline insert inspect install invoke
    isolate join keep label land launch leave let limit link lint list load locate lock
    log look make map mark match mean measure merge migrate minimize modify monitor
    mount move name narrow need normalize note obtain offer omit open order override
    own pack pair parse pass patch perform pick pin pipe plan point poll populate
    prefix prepare preserve prevent print probe process produce prohibit promote prompt
    propagate propose protect prove prune publish pull purge push put query quote raise
    reach read rebase rebuild recheck reconcile record recreate redact redirect
    redispatch reduce refer reference refresh refuse regenerate register reject rekey
    release reload rely remediate remove rename render repeat repin replace reply
    report reproduce request require rerun reset resolve respond restore resume retain
    restate restrict retry return reuse reverify revert review rewrite route run
    sanitize save scan schedule scope seal search seed see select send separate
    serialize serve set share shift show sign simplify skip slice snapshot sort source
    spawn specify split stage start stash state stay stop store strip submit substitute
    summarize supply support suppress swap switch sync synchronize tag take target tell
    terminate test throw tick toggle trace track transfer transform translate treat
    trim truncate try turn unlink unstage unset untrack unwrap update upgrade upload
    use validate verify view wait walk warn watch wrap write yield
    '''.split()
)

FENCE_LINE = re.compile(r' {0,3}(`{3,}|~{3,})([^\r\n]*)')
HEADING = re.compile(r'^ {0,3}#{1,6}(?:\s|$)')
HORIZONTAL_RULE = re.compile(r'^ {0,3}(?:[-*_]\s*){3,}$')
LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d{1,3}[.)])(?:\s|$)')
TABLE_ROW = re.compile(r'^\s*\|.*\|\s*$')
TABLE_SEPARATOR = re.compile(r'^\s*\|[\s:|-]+\|\s*$')
TEST_LINE = re.compile(r'^\s*(?:(?:[-*+]|\d{1,3}[.)])\s+)?test:\s')
REF_LINK_DEF = re.compile(r'^ {0,3}\[[^\]]+\]:\s+\S+.*$')
ANCHOR_QUOTE = re.compile(r'(`[^`\s]+:\d+(?:-\d+)?`)\s*(?:"([^"\n]*)"|\'([^\'\n]*)\')')
INLINE_CODE = re.compile(r'(?<!`)(`+)(?!`)(?:(?!(?<!`)\1(?!`)).)+?(?<!`)\1(?!`)')
LINK_TARGET = re.compile(r'(\[[^\]]*\])\([^)]*\)')
BARE_LINK = re.compile(r'<(?:https?://|mailto:)[^>]+>|(?:https?://|mailto:)[^\s>]+')
TOML_QUOTED_SPAN = re.compile(r'"[^"\n]*"')
LEADING_MARKUP = re.compile(
    r'^\s*(?:>\s*)?(?:[-*+]|\d{1,3}[.)]|#{1,6})?\s*(?:\[[ xX]\]\s*)?'
)
LEADING_QUOTE = re.compile(r'^\s*>\s*')
LEADING_WORD_DECOR = re.compile(r'^[*_(\["\']+')
SENTENCE_END = re.compile(r'(?<=[.?!])["\')\]]*(?=\s|$)')
BE_VERB = re.compile(r'\b(is|are|was|were|be|been|being|am)\s+([A-Za-z]{2,}ed)\b', re.I)
SLASH_PAIR = re.compile(
    r'(?<![A-Za-z0-9_/-])([A-Za-z]+/[A-Za-z]+)(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])'
)
TOML_KEY_LINE = re.compile(r'^\s*([A-Za-z_]+)\s*=')
TOML_TABLE_LINE = re.compile(r'^\s*\[')


def _token_pattern(token: str, suffixes: str = '') -> re.Pattern[str]:
    body = re.escape(token).replace("'", "['\u2019]") + suffixes
    return re.compile(rf'(?<![A-Za-z0-9_]){body}(?![A-Za-z0-9_])', re.IGNORECASE)


TOKEN_PATTERNS = {
    rule: {token: _token_pattern(token) for token in hints}
    for rule, hints in TOKEN_HINTS.items()
}
SPELLING_PATTERNS = {token: _token_pattern(token, '(?:s|d)?') for token in US_SPELLINGS}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str
    excerpt: str

    def render(self) -> str:
        excerpt = (
            self.excerpt
            if len(self.excerpt) <= EXCERPT_LIMIT
            else self.excerpt[: EXCERPT_LIMIT - 1] + '\u2026'
        )
        return f'{self.path}:{self.line} {self.rule}: {self.message} | {excerpt}'


@dataclass(frozen=True)
class Unit:
    kind: str
    lines: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Sentence:
    text: str
    line: int
    procedural: bool
    bounds: tuple[tuple[int, int], ...] = ()
    base_offset: int = 0


def _mask_comment(text: str, in_comment: bool) -> tuple[str, bool]:
    parts: list[str] = []
    while True:
        if in_comment:
            end = text.find('-->')
            if end < 0:
                parts.append(' ' * len(text))
                return ''.join(parts), True
            parts.append(' ' * (end + 3))
            text = text[end + 3 :]
            in_comment = False
        else:
            start = text.find('<!--')
            if start < 0:
                parts.append(text)
                return ''.join(parts), False
            parts.append(text[:start])
            parts.append(' ' * 4)
            text = text[start + 4 :]
            in_comment = True


def _is_frontmatter_end(line: str) -> bool:
    return line.rstrip() in ('---', '...')


def _strip_frontmatter(numbered: list[tuple[int, str]]) -> list[tuple[int, str]]:
    in_comment = False
    for index, (_, raw) in enumerate(numbered):
        line = raw.rstrip('\r\n')
        if in_comment or '<!--' in line:
            line, in_comment = _mask_comment(line, in_comment)
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == '---' and not in_comment:
            end_index = next(
                (
                    i
                    for i in range(index + 1, len(numbered))
                    if _is_frontmatter_end(numbered[i][1])
                ),
                None,
            )
            if end_index is not None:
                return numbered[:index] + numbered[end_index + 1 :]
            return numbered[:index]
        break
    return numbered


def mask_prose_lines(
    raw_lines: list[str], *, strip_frontmatter: bool = True
) -> list[tuple[int, str]]:
    numbered = list(enumerate(raw_lines, 1))
    if strip_frontmatter and numbered:
        numbered = _strip_frontmatter(numbered)
    masked: list[tuple[int, str]] = []
    fence: str | None = None
    in_comment = False
    for number, raw in numbered:
        line = raw.rstrip('\r\n')
        if fence is not None:
            candidate = FENCE_LINE.fullmatch(line)
            if candidate:
                run, tail = candidate.groups()
                if (
                    run[0] == fence[0]
                    and len(run) >= len(fence)
                    and not tail.strip(' \t')
                ):
                    fence = None
            masked.append((number, ''))
            continue
        if in_comment:
            line, in_comment = _mask_comment(line, True)
            if in_comment:
                masked.append((number, ''))
                continue
        candidate = FENCE_LINE.fullmatch(line)
        if candidate:
            run, info = candidate.groups()
            if run[0] == '~' or '`' not in info:
                fence = run
                masked.append((number, ''))
                continue
        if '<!--' in line:
            line, in_comment = _mask_comment(line, False)
        masked.append((number, _mask_inline(line)))
    return masked


def _strip_bare_link(match: re.Match[str]) -> str:
    token = match.group(0)
    if token.startswith('<'):
        return ''
    trailing = ''
    while token and token[-1] in '.,;:!?)]':
        trailing = token[-1] + trailing
        token = token[:-1]
    return trailing


def _mask_inline(line: str) -> str:
    if REF_LINK_DEF.match(line):
        return ''
    line = ANCHOR_QUOTE.sub(SPAN_PLACEHOLDER, line)
    line = INLINE_CODE.sub(SPAN_PLACEHOLDER, line)
    line = LINK_TARGET.sub(r'\1', line)
    return BARE_LINK.sub(_strip_bare_link, line)


def _classify(line: str) -> str:
    if TABLE_ROW.match(line):
        return 'table'
    if HEADING.match(line):
        return 'heading'
    if LIST_ITEM.match(line):
        return 'list'
    return 'text'


def build_units(masked: list[tuple[int, str]]) -> list[Unit]:
    units: list[Unit] = []
    open_unit: list[tuple[int, str]] | None = None
    open_kind = ''
    for number, line in masked:
        if not line.strip() or TEST_LINE.match(line) or HORIZONTAL_RULE.match(line):
            open_unit = None
            continue
        kind = _classify(line)
        if kind in ('table', 'heading'):
            open_unit = None
            units.append(Unit(kind, ((number, line),)))
            continue
        if kind == 'list' or open_unit is None:
            open_unit = [(number, line)]
            open_kind = kind
            units.append(Unit(kind, tuple(open_unit)))
            continue
        open_unit.append((number, line))
        units[-1] = Unit(open_kind, tuple(open_unit))
    return units


def _unit_text(unit: Unit) -> tuple[str, list[tuple[int, int]]]:
    parts: list[str] = []
    offsets: list[tuple[int, int]] = []
    position = 0
    for index, (number, line) in enumerate(unit.lines):
        text = (
            LEADING_MARKUP.sub('', line, count=1)
            if index == 0
            else LEADING_QUOTE.sub('', line).strip()
        )
        offsets.append((position, number))
        parts.append(text)
        position += len(text) + 1
    return ' '.join(parts), offsets


def _line_at(offsets: list[tuple[int, int]], offset: int) -> int:
    return max(number for start, number in offsets if start <= offset)


def _is_procedural(sentence: str) -> bool:
    cleaned = LEADING_WORD_DECOR.sub('', sentence.lstrip())
    match = re.match(r"[A-Za-z][A-Za-z'-]*", cleaned)
    if not match:
        return False
    word = match.group(0).lower()
    return word in IMPERATIVE_VERBS or word.removeprefix('re-') in IMPERATIVE_VERBS


def _split_text_sentences(text: str) -> list[tuple[int, str]]:
    starts = [0, *(match.end() for match in SENTENCE_END.finditer(text))]
    result: list[tuple[int, str]] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        raw_segment = text[start:end]
        lead_ws = len(raw_segment) - len(raw_segment.lstrip())
        segment = raw_segment.strip()
        if segment:
            result.append((start + lead_ws, segment))
    return result


def split_sentences(unit: Unit) -> list[Sentence]:
    if unit.kind == 'table':
        number, line = unit.lines[0]
        if TABLE_SEPARATOR.match(line):
            return []
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        return [
            Sentence(segment, number, _is_procedural(segment))
            for cell in cells
            for _, segment in _split_text_sentences(cell)
        ]
    text, bounds = _unit_text(unit)
    frozen_bounds = tuple(bounds)
    return [
        Sentence(
            segment,
            _line_at(bounds, start),
            _is_procedural(segment),
            bounds=frozen_bounds,
            base_offset=start,
        )
        for start, segment in _split_text_sentences(text)
    ]


def _scan_units(
    masked: list[tuple[int, str]],
    raw_lines: list[str],
    findings: list[Finding],
    path: str,
) -> None:
    for unit in build_units(masked):
        for sentence in split_sentences(unit):
            if sentence.procedural:
                for match in BE_VERB.finditer(sentence.text):
                    match_line = (
                        _line_at(
                            list(sentence.bounds), sentence.base_offset + match.start()
                        )
                        if sentence.bounds
                        else sentence.line
                    )
                    excerpt = (
                        raw_lines[match_line - 1].strip()
                        if 0 < match_line <= len(raw_lines)
                        else sentence.text
                    )
                    findings.append(
                        Finding(
                            path,
                            match_line,
                            RULE_PASSIVE,
                            f'"{match.group(0)}": use the active voice on an imperative line',
                            excerpt,
                        )
                    )
        for number, line in unit.lines:
            excerpt = (
                raw_lines[number - 1].strip()
                if 0 < number <= len(raw_lines)
                else line.strip()
            )
            for rule in (RULE_MODAL, RULE_FILLER):
                for token, pattern in TOKEN_PATTERNS[rule].items():
                    if pattern.search(line):
                        findings.append(
                            Finding(
                                path,
                                number,
                                rule,
                                f'"{token}": {TOKEN_HINTS[rule][token]}',
                                excerpt,
                            )
                        )
            for token, pattern in SPELLING_PATTERNS.items():
                if pattern.search(line):
                    findings.append(
                        Finding(
                            path,
                            number,
                            RULE_SPELLING,
                            f'"{token}": write the US form "{US_SPELLINGS[token]}"',
                            excerpt,
                        )
                    )
            for match in SLASH_PAIR.finditer(line):
                findings.append(
                    Finding(
                        path,
                        number,
                        RULE_SLASH_PAIR,
                        f'"{match.group(1)}": write one word or a conjunction',
                        excerpt,
                    )
                )


def scan_prose(raw_lines: list[str], findings: list[Finding], path: str) -> None:
    _scan_units(mask_prose_lines(raw_lines), raw_lines, findings, path)


def toml_value_lines(
    raw_lines: list[str], key: str, value: str
) -> list[tuple[int, str]]:
    key_index = 0
    for index, line in enumerate(raw_lines):
        if TOML_TABLE_LINE.match(line):
            break
        match = TOML_KEY_LINE.match(line)
        if match and match.group(1) == key:
            key_index = index
            break
    first = key_index + 1
    if key_index < len(raw_lines) and raw_lines[key_index].rstrip().endswith(
        ('"""', "'''")
    ):
        first += 1
    return [(first + offset, text) for offset, text in enumerate(value.splitlines())]


def scan_toml(
    raw_lines: list[str], text: str, findings: list[Finding], path: str
) -> None:
    data = tomllib.loads(text)
    for key in TOML_SCANNED_KEYS:
        value = data.get(key)
        if not isinstance(value, str):
            continue
        numbered = toml_value_lines(raw_lines, key, value)
        masked_raw = mask_prose_lines(
            [line for _, line in numbered], strip_frontmatter=False
        )
        masked = [
            (
                orig_num,
                TOML_QUOTED_SPAN.sub(SPAN_PLACEHOLDER, line),
            )
            for (orig_num, _), (_, line) in zip(numbered, masked_raw)
        ]
        _scan_units(masked, raw_lines, findings, path)


def scan_text(path: Path, display: str) -> list[Finding]:
    text = path.read_text(encoding='utf-8')
    raw_lines = text.splitlines()
    findings: list[Finding] = []
    if path.suffix == '.toml':
        scan_toml(raw_lines, text, findings, display)
    else:
        scan_prose(raw_lines, findings, display)
    return findings


def default_scan_paths() -> tuple[str, ...]:
    return DEFAULT_SCAN_PATHS


def is_generated(relative: str) -> bool:
    return any(relative.startswith(tree) for tree in GENERATED_TREES)


def _files_under(directory: Path) -> list[Path]:
    return sorted(
        candidate
        for candidate in directory.rglob('*')
        if candidate.is_file()
        and candidate.suffix in SCANNED_SUFFIXES
        and not any(
            part.startswith('.') for part in candidate.relative_to(directory).parts
        )
    )


def _relative_to_root(path: Path, root: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def collect_default_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for entry in default_scan_paths():
        target = root / entry
        if target.is_dir():
            files.extend(
                candidate
                for candidate in _files_under(target)
                if not is_generated(candidate.relative_to(root).as_posix())
            )
        elif target.is_file() and not is_generated(entry):
            files.append(target)
    return files


def collect_explicit_files(paths: list[str], root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for given in paths:
        target = Path(given)
        if not target.exists():
            raise FileNotFoundError(f'path not found: {given}')
        if target.is_dir():
            for candidate in _files_under(target):
                rel = _relative_to_root(candidate, root)
                if rel is None or not is_generated(rel):
                    files.append(candidate)
        elif target.is_file():
            rel = _relative_to_root(target, root)
            if rel is None or not is_generated(rel):
                files.append(target)
    return files


def display_path(path: Path, root: Path = ROOT) -> str:
    for base in (root, Path.cwd()):
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            continue
    return str(path)


def scan(paths: list[str] | None = None, root: Path = ROOT) -> list[Finding]:
    files = (
        collect_explicit_files(paths, root=root)
        if paths
        else collect_default_files(root=root)
    )
    findings: list[Finding] = []
    for path in files:
        display = display_path(path, root=root)
        findings.extend(scan_text(path, display))
    rank = {rule: index for index, rule in enumerate(RULE_ORDER)}
    return sorted(findings, key=lambda f: (f.path, f.line, rank[f.rule], f.message))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Check ASD-STE100 prose rules in skills, docs and role instructions.'
    )
    parser.add_argument(
        'paths',
        nargs='*',
        help='files or directories to scan; omit to scan the repository default set',
    )
    args = parser.parse_args(argv)
    try:
        findings = scan(args.paths or None)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f'ste100: {error}', file=sys.stderr)
        return 2
    for finding in findings:
        print(finding.render())
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main())
