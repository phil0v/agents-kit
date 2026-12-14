import re

from .rules import glob_matches, resolve_path_info

BUILTIN_SECRET_PATTERNS = (
    ('aws_access_key', re.compile(r'AKIA[0-9A-Z]{16}')),
    (
        'private_key',
        re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'),
    ),
    (
        'github_token',
        re.compile(r'(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})'),
    ),
    ('gitlab_token', re.compile(r'glpat-[A-Za-z0-9_-]{20,}')),
    (
        'anthropic_openai_key',
        re.compile(r'(?:sk-ant-[A-Za-z0-9_-]{20,}|sk-proj-[A-Za-z0-9_-]{20,})'),
    ),
    ('google_api_key', re.compile(r'AIza[0-9A-Za-z_-]{35}')),
    ('slack_token', re.compile(r'xox[baprs]-[0-9A-Za-z-]{10,}')),
)


def check_secrets(writes, cwd, cfg, git_root=None):
    if not cfg.get('enabled', True) or not writes:
        return None
    allow_paths = cfg.get('allow_paths', [])
    extra_compiled = []
    for idx, pat in enumerate(cfg.get('extra_patterns', []), start=1):
        try:
            extra_compiled.append((f'extra_pattern_{idx}', re.compile(pat)))
        except re.error as error:
            raise ValueError(
                f'invalid secrets.extra_patterns[{idx - 1}]: {error}'
            ) from error

    patterns = [*BUILTIN_SECRET_PATTERNS, *extra_compiled]
    for raw_path, content in writes:
        if not content:
            continue
        rel_path, candidates = resolve_path_info(raw_path, cwd, git_root)
        if any(glob_matches(candidates, pat) for pat in allow_paths):
            continue
        for rule_name, regex in patterns:
            if regex.search(content):
                return (
                    f'local-guards: potential secret ({rule_name}) detected in '
                    f"write to '{rel_path}'"
                )
    return None
