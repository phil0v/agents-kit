#!/usr/bin/env python3

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

try:
    import tomllib  # novermin
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT / 'plugins' / 'code-flow' / 'scripts'))
    import _tomli as tomllib

REQUIRED_TOOLS = ('git', 'bash')
OPTIONAL_TOOLS = ('ruff', 'shellcheck', 'node')
HARNESS_CLIS = ('claude', 'codex', 'pi', 'agy')
MARKETPLACE_PACKAGES = ('code-quality', 'code-flow', 'local-guards', 'usage-metrics')
AGY_PACKAGES = (
    'code-quality',
    'code-flow',
    'agy-agents',
    'local-guards',
    'usage-metrics',
)
SYNC_SCRIPTS = (
    'sync-agents.py',
    'sync-standards.py',
    'sync-hooks.py',
    'sync-manifests.py',
)


def _load_manifest_target_paths():
    sync_manifests_path = ROOT / 'tools' / 'sync-manifests.py'
    spec = importlib.util.spec_from_file_location('sync_manifests', sync_manifests_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules['sync_manifests'] = module
    spec.loader.exec_module(module)
    return module.TARGET_PATHS


SEMVER_RE = re.compile(
    r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)'
    r'(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)'
    r'(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?'
    r'(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?\Z',
    re.ASCII,
)
VERSION_LINE_RE = re.compile(
    r'^([ \t]*version[ \t]*=[ \t]*)(["\'])([^\n"\']*)\2([ \t]*(?:#.*)?)$'
)


def _default_home():
    return Path(os.path.expanduser(os.environ.get('AGENTS_HOME') or '~/.agents'))


def _standalone_skills():
    skills_dir = ROOT / 'skills'
    if not skills_dir.is_dir():
        return []
    return sorted(p.parent for p in skills_dir.glob('*/SKILL.md') if p.is_file())


def _gigacode_skills():
    package_skills = [
        p.parent
        for pkg in MARKETPLACE_PACKAGES
        for p in (ROOT / 'plugins' / pkg / 'skills').glob('*/SKILL.md')
        if p.is_file()
    ]
    return sorted([*package_skills, *_standalone_skills()], key=lambda p: p.name)


def _check_python():
    ver = sys.version_info
    ok = (ver.major, ver.minor) >= (3, 9)
    return {
        'name': 'python3',
        'version': f'{ver.major}.{ver.minor}.{ver.micro}',
        'path': sys.executable,
        'ok': ok,
    }


def _inspect_skills_dir(skills_dir):
    linked = []
    broken = []
    try:
        exists = skills_dir.exists()
    except OSError as error:
        return {
            'dir': str(skills_dir),
            'exists': None,
            'accessible': False,
            'error': str(error),
            'linked': linked,
            'broken': broken,
        }
    if not exists:
        return {
            'dir': str(skills_dir),
            'exists': False,
            'accessible': True,
            'linked': linked,
            'broken': broken,
        }
    try:
        entries = sorted(skills_dir.iterdir(), key=lambda p: p.name)
    except OSError as error:
        return {
            'dir': str(skills_dir),
            'exists': True,
            'accessible': False,
            'error': str(error),
            'linked': linked,
            'broken': broken,
        }
    for entry in entries:
        if entry.is_symlink():
            target = os.readlink(entry)
            if not entry.exists():
                broken.append({'name': entry.name, 'target': target})
            else:
                try:
                    resolved = entry.resolve()
                    from_clone = resolved.is_relative_to(ROOT.resolve())
                except OSError:
                    from_clone = False
                linked.append(
                    {'name': entry.name, 'target': target, 'from_clone': from_clone}
                )
    return {
        'dir': str(skills_dir),
        'exists': True,
        'accessible': True,
        'linked': linked,
        'broken': broken,
    }


def run_doctor(home, skills_dir):
    errors = []
    warnings = []
    tools = {'python3': _check_python()}
    if not tools['python3']['ok']:
        errors.append(f"python3 >= 3.9 required (found {tools['python3']['version']})")

    for names, target, label in (
        (REQUIRED_TOOLS, errors, 'required'),
        (OPTIONAL_TOOLS, warnings, 'optional'),
    ):
        for name in names:
            found = shutil.which(name)
            tools[name] = {'ok': found is not None, 'path': found}
            if found is None:
                target.append(f'{label} tool missing: {name}')

    harnesses = {cli: shutil.which(cli) for cli in HARNESS_CLIS}

    sync = {}
    for script in SYNC_SCRIPTS:
        script_path = ROOT / 'tools' / script
        proc = subprocess.run(
            [sys.executable, str(script_path), '--check'],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        ok = proc.returncode == 0
        sync[script] = {'ok': ok, 'detail': (proc.stderr or proc.stdout).strip()}
        if not ok:
            errors.append(f'stale generated artifacts reported by {script}')

    skills_info = _inspect_skills_dir(skills_dir)
    if not skills_info.get('accessible', True):
        warnings.append(
            f"cannot inspect skills directory {skills_info['dir']}: {skills_info.get('error', 'inaccessible')}"
        )
    for item in skills_info['broken']:
        errors.append(f"broken skill symlink: {item['name']} -> {item['target']}")

    guards_path = home / 'guards.toml'
    guards_info = {'path': str(guards_path), 'exists': False, 'ok': True}
    try:
        guards_exists = guards_path.is_file()
    except OSError as error:
        guards_exists = False
        warnings.append(f'cannot inspect guards config {guards_path}: {error}')
    guards_info['exists'] = guards_exists
    if guards_exists:
        try:
            data = tomllib.loads(guards_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError('expected a TOML table')
        except (OSError, ValueError) as error:
            guards_info['ok'] = False
            guards_info['error'] = str(error)
            errors.append(f'invalid guards config {guards_path}: {error}')

    return {
        'ok': len(errors) == 0,
        'repo': str(ROOT),
        'tools': tools,
        'harnesses': harnesses,
        'sync': sync,
        'skills': skills_info,
        'guards_toml': guards_info,
        'errors': errors,
        'warnings': warnings,
    }


def _plan_client_steps(clients, skills_dir, link_gigacode_skills=True):
    plan = []
    for client in clients:
        if client == 'claude':
            plan.append(
                {
                    'client': 'claude',
                    'type': 'command',
                    'argv': [
                        'claude',
                        'plugin',
                        'marketplace',
                        'add',
                        'phil0v/agents-kit',
                    ],
                }
            )
            for pkg in MARKETPLACE_PACKAGES:
                plan.append(
                    {
                        'client': 'claude',
                        'type': 'command',
                        'argv': ['claude', 'plugin', 'install', f'{pkg}@phil0v'],
                    }
                )
        elif client == 'codex':
            plan.append(
                {
                    'client': 'codex',
                    'type': 'command',
                    'argv': [
                        'codex',
                        'plugin',
                        'marketplace',
                        'add',
                        'phil0v/agents-kit',
                    ],
                }
            )
            for pkg in MARKETPLACE_PACKAGES:
                plan.append(
                    {
                        'client': 'codex',
                        'type': 'command',
                        'argv': ['codex', 'plugin', 'add', f'{pkg}@phil0v'],
                    }
                )
        elif client == 'pi':
            plan.append(
                {
                    'client': 'pi',
                    'type': 'command',
                    'argv': ['pi', 'install', 'npm:pi-subagents'],
                }
            )
            plan.append(
                {
                    'client': 'pi',
                    'type': 'command',
                    'argv': ['pi', 'install', 'git:github.com/phil0v/agents-kit'],
                }
            )
        elif client == 'agy':
            for pkg in AGY_PACKAGES:
                plan.append(
                    {
                        'client': 'agy',
                        'type': 'command',
                        'argv': ['agy', 'plugin', 'install', f'./plugins/{pkg}'],
                    }
                )
        elif client == 'gigacode':
            plan.append(
                {
                    'client': 'gigacode',
                    'type': 'command',
                    'argv': [
                        sys.executable,
                        str(
                            ROOT
                            / 'plugins'
                            / 'code-flow'
                            / 'scripts'
                            / 'install-gigacode-agents.py'
                        ),
                    ],
                }
            )
            for skill_dir in _gigacode_skills() if link_gigacode_skills else ():
                plan.append(
                    {
                        'client': 'gigacode',
                        'type': 'symlink',
                        'source': str(skill_dir),
                        'target': str(skills_dir / skill_dir.name),
                    }
                )
        elif client == 'skills':
            for skill_dir in _standalone_skills():
                plan.append(
                    {
                        'client': 'skills',
                        'type': 'symlink',
                        'source': str(skill_dir),
                        'target': str(skills_dir / skill_dir.name),
                    }
                )
    return plan


def _apply_symlink_step(step):
    src = Path(step['source'])
    dst = Path(step['target'])
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and not dst.is_symlink():
            return (
                {**step, 'status': 'fail'},
                f'refusing to overwrite non-symlink path: {dst}',
            )
        if dst.is_symlink():
            dst.unlink()
        os.symlink(src, dst)
    except OSError as error:
        return (
            {**step, 'status': 'fail'},
            f'symlink failed ({dst} -> {src}): {error}',
        )
    return {**step, 'status': 'ok'}, None


def _run_command_step(step):
    try:
        proc = subprocess.run(
            step['argv'],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return (
            {**step, 'status': 'fail'},
            f"command failed: {' '.join(step['argv'])}: {error}",
        )
    entry = {
        **step,
        'status': 'ok' if proc.returncode == 0 else 'fail',
        'returncode': proc.returncode,
    }
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        return (
            entry,
            f"command failed ({proc.returncode}): {' '.join(step['argv'])}: {detail}",
        )
    return entry, None


def _pi_reads(skills_dir):
    if shutil.which('pi') is None:
        return False
    pi_skills = Path.home() / '.agents' / 'skills'
    return skills_dir.expanduser().resolve() == pi_skills.resolve()


def run_install(client, skills_dir, dry_run):
    if client == 'auto':
        selected = [cli for cli in HARNESS_CLIS if shutil.which(cli) is not None]
        selected.append('skills')
    else:
        selected = [client]

    warnings = []
    link_gigacode_skills = True
    if 'gigacode' in selected and _pi_reads(skills_dir):
        # Pi scans ~/.agents/skills and its root package already carries these
        # skills, so linking them there would load duplicate skills in Pi.
        link_gigacode_skills = False
        warnings.append(
            f'pi is on PATH and reads {skills_dir}: skipped gigacode skill links '
            'to avoid duplicate skills in Pi; pass --skills-dir <dir> with a '
            'directory that Pi does not read to link them'
        )

    steps = _plan_client_steps(selected, skills_dir, link_gigacode_skills)
    if dry_run:
        return {
            'ok': True,
            'dry_run': True,
            'clients': selected,
            'steps': steps,
            'errors': [],
            'warnings': warnings,
        }

    executed = []
    errors = []
    for step in steps:
        runner = _apply_symlink_step if step['type'] == 'symlink' else _run_command_step
        entry, error = runner(step)
        executed.append(entry)
        if error is not None:
            errors.append(error)
            break

    return {
        'ok': len(errors) == 0,
        'dry_run': False,
        'clients': selected,
        'steps': executed,
        'errors': errors,
        'warnings': warnings,
    }


def _parse_semver(value):
    if not isinstance(value, str):
        return None
    match = SEMVER_RE.match(value)
    if match is None:
        return None
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        match.group(4),
        match.group(5),
    )


def _compute_next_version(current_version, kind, explicit_version):
    if explicit_version is not None:
        if kind is not None:
            return None, None, 'cannot specify both a bump kind and --version'
        if _parse_semver(explicit_version) is None:
            return None, None, f'invalid semver version: {explicit_version!r}'
        return explicit_version, 'explicit', None

    bump_kind = kind or 'patch'
    parsed = _parse_semver(current_version)
    if parsed is None:
        return None, bump_kind, f'invalid current semver version: {current_version!r}'
    major, minor, patch, prerelease, build = parsed
    if prerelease is not None or build is not None:
        return (
            None,
            bump_kind,
            f'cannot bump {bump_kind} from non-core semver {current_version!r}; use --version',
        )
    if bump_kind == 'patch':
        return f'{major}.{minor}.{patch + 1}', bump_kind, None
    if bump_kind == 'minor':
        return f'{major}.{minor + 1}.0', bump_kind, None
    return f'{major + 1}.0.0', bump_kind, None


def _line_bracket_delta(line):
    delta = 0
    in_quote = None
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
            continue
        if in_quote == '"' and ch == '\\':
            escaped = True
            continue
        if in_quote is not None:
            in_quote = None if ch == in_quote else in_quote
            continue
        if ch == '#':
            break
        if ch in ('"', "'"):
            in_quote = ch
        elif ch in ('[', ']'):
            delta += 1 if ch == '[' else -1
    return delta


def _top_level_version_indices(lines):
    matches = []
    bracket_depth = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if bracket_depth == 0 and stripped.startswith('['):
            break
        if bracket_depth == 0 and VERSION_LINE_RE.match(line.rstrip('\r\n')):
            matches.append(idx)
        bracket_depth = max(0, bracket_depth + _line_bracket_delta(line))
    return matches


def _replace_toml_version(text, new_version, parsed_before, rel_path):
    lines = text.splitlines(keepends=True)
    matches = _top_level_version_indices(lines)
    if len(matches) != 1:
        return None, f'{rel_path}: expected one top-level version line'
    idx = matches[0]
    raw_line = lines[idx]
    body = raw_line.rstrip('\r\n')
    ending = raw_line[len(body) :]
    match = VERSION_LINE_RE.match(body)
    lines[idx] = (
        f'{match.group(1)}{match.group(2)}{new_version}{match.group(2)}{match.group(4)}{ending}'
    )
    updated = ''.join(lines)
    try:
        parsed_after = tomllib.loads(updated)
    except ValueError as error:
        return None, f'{rel_path}: updated TOML failed to parse: {error}'
    if parsed_after != {**parsed_before, 'version': new_version}:
        return None, f'{rel_path}: version replacement modified unexpected fields'
    return updated, None


def _load_bump_manifests(repo_root):
    if not repo_root.is_dir():
        return None, [], None, [f'root directory not found: {repo_root}']

    root_toml = repo_root / 'manifest.toml'
    if not root_toml.is_file():
        return None, [], None, [f'missing manifest: {root_toml}']

    plugins_dir = repo_root / 'plugins'
    if not plugins_dir.is_dir():
        return None, [], None, [f'missing plugins directory: {plugins_dir}']

    plugin_dirs = sorted(
        p for p in plugins_dir.iterdir() if p.is_dir() and not p.name.startswith('.')
    )
    if not plugin_dirs:
        return None, [], None, [f'no package directories found under {plugins_dir}']

    toml_paths = [root_toml]
    for pkg_dir in plugin_dirs:
        pkg_toml = pkg_dir / 'manifest.toml'
        if not pkg_toml.is_file():
            return None, [], None, [f'missing manifest: {pkg_toml}']
        toml_paths.append(pkg_toml)

    target_paths = _load_manifest_target_paths()
    entries = []
    json_rel_paths = ['package.json', '.claude-plugin/marketplace.json']
    versions = {}
    for path in toml_paths:
        rel_path = path.relative_to(repo_root).as_posix()
        try:
            text = path.read_text(encoding='utf-8')
            data = tomllib.loads(text)
        except (OSError, ValueError) as error:
            return None, [], None, [f'{rel_path}: failed to read TOML: {error}']
        if not isinstance(data, dict):
            return None, [], None, [f'{rel_path}: expected a TOML table']
        version = data.get('version')
        if not isinstance(version, str) or not version.strip():
            return None, [], None, [f'{rel_path}: version must be a non-empty string']
        if _parse_semver(version) is None:
            return None, [], None, [f'{rel_path}: invalid semver version {version!r}']
        versions[rel_path] = version
        entries.append((path, rel_path, text, data))
        if path == root_toml:
            continue
        targets = data.get('targets')
        if not isinstance(targets, list) or not targets:
            return None, [], None, [f'{rel_path}: targets must be a non-empty list']
        unknown = [
            target
            for target in targets
            if not isinstance(target, str) or target not in target_paths
        ]
        if unknown:
            return None, [], None, [f'{rel_path}: unknown target {unknown[0]!r}']
        if len(set(targets)) != len(targets):
            return None, [], None, [f'{rel_path}: targets must not repeat']
        pkg_rel = path.parent.relative_to(repo_root)
        json_rel_paths.extend(
            (pkg_rel / target_paths[target]).as_posix() for target in targets
        )

    if len(set(versions.values())) != 1:
        details = ', '.join(f'{path}={version}' for path, version in versions.items())
        return None, [], None, [f'manifest versions are not in lockstep: {details}']

    current_version = next(iter(versions.values()))
    return entries, sorted(json_rel_paths), current_version, []


def _bump_report(
    resolved_root,
    dry_run,
    kind,
    old_version=None,
    new_version=None,
    toml_files=(),
    json_files=(),
    files=(),
    errors=(),
):
    error_list = list(errors)
    return {
        'ok': not error_list,
        'dry_run': dry_run,
        'root': str(resolved_root),
        'kind': kind,
        'old_version': old_version,
        'new_version': new_version,
        'toml_files': list(toml_files),
        'json_files': list(json_files),
        'files': list(files),
        'errors': error_list,
    }


def _write_updates_and_sync(resolved_root, updates, json_files):
    json_snapshots = []
    for rel_path in json_files:
        path = resolved_root / rel_path
        try:
            content = path.read_bytes() if path.is_file() else None
        except OSError as error:
            return f'failed to read {path}: {error}'
        json_snapshots.append((path, content))

    toml_snapshots = []
    failure = None
    for path, original, updated in updates:
        toml_snapshots.append((path, original.encode('utf-8')))
        try:
            path.write_text(updated, encoding='utf-8')
        except OSError as error:
            failure = f'failed to write {path}: {error}'
            break

    if failure is None:
        sync_script = ROOT / 'tools' / 'sync-manifests.py'
        try:
            proc = subprocess.run(
                [sys.executable, str(sync_script), '--root', str(resolved_root)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            failure = f'manifest sync failed: {error}'
        else:
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                failure = f'manifest sync failed ({proc.returncode}): {detail}'

    if failure is not None:
        restore_errors = []
        for path, original in reversed(toml_snapshots + json_snapshots):
            try:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(original)
            except OSError as restore_error:
                restore_errors.append(f'failed to restore {path}: {restore_error}')
        if restore_errors:
            failure = '; '.join([failure, *restore_errors])
    return failure


def run_bump(repo_root, kind, version, dry_run):
    resolved_root = repo_root.resolve()
    entries, json_files, current_version, errors = _load_bump_manifests(resolved_root)
    if errors:
        fallback_kind = kind or ('explicit' if version is not None else 'patch')
        return _bump_report(resolved_root, dry_run, fallback_kind, errors=errors)

    toml_files = [entry[1] for entry in entries]
    all_files = sorted(toml_files + json_files)
    new_version, bump_kind, error = _compute_next_version(
        current_version, kind, version
    )
    base = _bump_report(
        resolved_root,
        dry_run,
        bump_kind,
        current_version,
        new_version,
        toml_files,
        json_files,
        all_files,
    )
    if error is not None:
        return {**base, 'ok': False, 'new_version': None, 'errors': [error]}

    updates = []
    for path, rel_path, text, data in entries:
        updated, replace_error = _replace_toml_version(
            text, new_version, data, rel_path
        )
        if replace_error is not None:
            return {**base, 'ok': False, 'errors': [replace_error]}
        updates.append((path, text, updated))

    if dry_run:
        return base

    failure = _write_updates_and_sync(resolved_root, updates, json_files)
    if failure is not None:
        return {**base, 'ok': False, 'errors': [failure]}
    return base


def _render_doctor_text(report):
    lines = [
        f"agents-kit doctor ({report['repo']})",
        'harnesses: '
        + ', '.join(
            f"{k}={'found' if v else 'absent'}" for k, v in report['harnesses'].items()
        ),
        'sync: '
        + ', '.join(
            f"{k}={'ok' if v['ok'] else 'stale'}" for k, v in report['sync'].items()
        ),
        f"skills ({report['skills']['dir']}): {len(report['skills']['linked'])} linked, {len(report['skills']['broken'])} broken",
    ]
    if report['warnings']:
        lines.append('warnings:')
        lines.extend(f'  - {w}' for w in report['warnings'])
    if report['errors']:
        lines.append('errors:')
        lines.extend(f'  - {e}' for e in report['errors'])
    lines.append('status: ok' if report['ok'] else 'status: fail')
    return '\n'.join(lines)


def _render_install_text(report):
    header = f"agents-kit install (clients={','.join(report['clients'])}, dry_run={report['dry_run']})"
    lines = [header]
    for step in report['steps']:
        if step['type'] == 'symlink':
            lines.append(f"  [symlink] {step['target']} -> {step['source']}")
        else:
            lines.append(f"  [cmd] {' '.join(step['argv'])}")
    if report['warnings']:
        lines.append('warnings:')
        lines.extend(f'  - {w}' for w in report['warnings'])
    if report['errors']:
        lines.append('errors:')
        lines.extend(f'  - {e}' for e in report['errors'])
    return '\n'.join(lines)


def _render_bump_text(report):
    lines = [f"agents-kit bump ({report['root']}, dry_run={report['dry_run']})"]
    if report['old_version'] and report['new_version']:
        lines.append(f"version: {report['old_version']} -> {report['new_version']}")
    if report['files']:
        lines.append('files:')
        lines.extend(f'  - {path}' for path in report['files'])
    if report['errors']:
        lines.append('errors:')
        lines.extend(f'  - {error}' for error in report['errors'])
    lines.append('status: ok' if report['ok'] else 'status: fail')
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(
        description='Unified doctor, installer, and version bump CLI for agents-kit.'
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p_doc = sub.add_parser('doctor')
    p_doc.add_argument('--home', type=Path, default=_default_home())
    p_doc.add_argument('--skills-dir', type=Path)
    p_doc.add_argument('--json', action='store_true')

    p_ins = sub.add_parser('install')
    p_ins.add_argument(
        '--client',
        choices=('auto', 'claude', 'codex', 'pi', 'agy', 'gigacode', 'skills'),
        default='auto',
    )
    p_ins.add_argument('--home', type=Path, default=_default_home())
    p_ins.add_argument('--skills-dir', type=Path)
    p_ins.add_argument('--dry-run', action='store_true')
    p_ins.add_argument('--json', action='store_true')

    p_bump = sub.add_parser('bump')
    p_bump.add_argument('kind', nargs='?', choices=('patch', 'minor', 'major'))
    p_bump.add_argument('--version')
    p_bump.add_argument('--root', type=Path, default=ROOT)
    p_bump.add_argument('--dry-run', action='store_true')
    p_bump.add_argument('--json', action='store_true')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == 'bump':
        report = run_bump(args.root.expanduser(), args.kind, args.version, args.dry_run)
        if args.json:
            print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
        else:
            print(_render_bump_text(report))
        return 0 if report['ok'] else 1

    home = args.home.expanduser()
    skills_dir = (args.skills_dir or (home / 'skills')).expanduser()
    if args.command == 'doctor':
        report = run_doctor(home, skills_dir)
        if args.json:
            print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
        else:
            print(_render_doctor_text(report))
        return 0 if report['ok'] else 1

    report = run_install(args.client, skills_dir, args.dry_run)
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        print(_render_install_text(report))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
