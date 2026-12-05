import importlib.util
import io
import re
import shutil
import sys
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parents[1]
PLUGINS = REPOSITORY / 'plugins'
FLOW_PACKAGE = PLUGINS / 'code-flow'
FORMS_PACKAGE = PLUGINS / 'agy-agents'
ROLES = REPOSITORY / 'roles'
HARNESSES = FLOW_PACKAGE / 'harnesses'
STANDARDS = FLOW_PACKAGE / 'standards'
CANONICAL_STANDARDS = REPOSITORY / 'standards'
SYNC_AGENTS = REPOSITORY / 'tools' / 'sync-agents.py'
SYNC_STANDARDS = REPOSITORY / 'tools' / 'sync-standards.py'

try:
    import tomllib
except ModuleNotFoundError:
    sys.path.insert(0, str(FLOW_PACKAGE / 'scripts'))
    import _tomli as tomllib


def load_role(path):
    return tomllib.loads(path.read_text(encoding='utf-8'))


def load_script_module(script, name):
    spec = importlib.util.spec_from_file_location(name, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MARKDOWN_FENCES = load_script_module(
    FLOW_PACKAGE / 'scripts' / 'markdown_fences.py',
    'tests_markdown_fences',
)
INLINE_CODE_SPAN = re.compile(r'(`+)(?:(?!\1).)+?\1')
URI_SCHEME = re.compile(r'[a-z][a-z0-9+.-]*:')
MARKDOWN_HEADING = re.compile(r'^#{1,6}\s+(.+?)\s*$')


def unfenced_lines(lines_or_text, *, keepends=False):
    lines = (
        io.StringIO(lines_or_text, newline=None)
        if isinstance(lines_or_text, str)
        else lines_or_text
    )
    for number, line in _MARKDOWN_FENCES.unfenced_lines(lines):
        yield number, line if keepends else line.rstrip('\r\n')


def strip_inline_code(text):
    return INLINE_CODE_SPAN.sub('', text)


def inline_code_spans(text):
    for match in INLINE_CODE_SPAN.finditer(text):
        width = len(match.group(1))
        yield match.group(0)[width:-width]


def slug_heading(heading):
    return re.sub(r'[^\w\- ]', '', heading.lower()).replace(' ', '-')


def markdown_anchors(path):
    text = path.read_text(encoding='utf-8')
    return {
        slug_heading(match.group(1))
        for _, line in unfenced_lines(text)
        for match in (MARKDOWN_HEADING.match(line),)
        if match
    }


def split_frontmatter(path):
    text = path.read_text(encoding='utf-8')
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError(f"unterminated frontmatter: {path}")
    data = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip()
    return data, text[end + 5 :]


def copy_repository(directory, tools, packages=()):
    repository = Path(directory) / 'repository with spaces'
    ignore = shutil.ignore_patterns('__pycache__')
    shutil.copytree(ROLES, repository / 'roles', ignore=ignore)
    shutil.copytree(CANONICAL_STANDARDS, repository / 'standards', ignore=ignore)
    for entry in ('harnesses', 'standards', 'scripts'):
        shutil.copytree(
            FLOW_PACKAGE / entry,
            repository / 'plugins/code-flow' / entry,
            ignore=ignore,
        )
    shutil.copytree(
        ROLES,
        repository / 'plugins/code-flow' / 'harnesses' / 'codex',
        ignore=ignore,
        dirs_exist_ok=True,
    )
    for package in ('agy-agents', *packages):
        shutil.copytree(
            PLUGINS / package, repository / 'plugins' / package, ignore=ignore
        )
    (repository / 'tools').mkdir()
    for tool in tools:
        shutil.copy(REPOSITORY / 'tools' / tool, repository / 'tools' / tool)
    return repository
