#!/usr/bin/env python3

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

try:
    import tomllib  # novermin
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT / 'plugins' / 'code-flow' / 'scripts'))
    import _tomli as tomllib

PLUGIN_SCHEMA = 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json'
TARGET_PATHS = {
    'claude': '.claude-plugin/plugin.json',
    'codex': '.codex-plugin/plugin.json',
    'antigravity': '.antigravity-plugin/plugin.json',
    'plugin': 'plugin.json',
    'pi': 'package.json',
}
RESERVED_TARGET_KEYS = frozenset(
    {'$schema', 'name', 'version', 'author', 'description'}
)
ROOT_KEYS = frozenset(
    {
        'name',
        'version',
        'owner',
        'description',
        'license',
        'marketplace',
        'dependencies',
        'pi',
        'pi-subagents',
    }
)
MARKETPLACE_KEYS = frozenset({'name', 'description', 'plugins'})
PACKAGE_KEYS = frozenset(
    {
        'name',
        'version',
        'description',
        'license',
        'targets',
        'dependencies',
        'peer_dependencies',
        'pi-subagents',
        *TARGET_PATHS,
    }
)
PI_ONLY_KEYS = ('dependencies', 'peer_dependencies', 'pi-subagents')


def _load_toml(path):
    if not path.is_file():
        raise FileNotFoundError(f'missing manifest: {path}')
    try:
        return tomllib.loads(path.read_text(encoding='utf-8'))
    except ValueError as error:
        raise ValueError(f'{path}: invalid TOML: {error}') from error


def _reject_unknown_keys(mapping, allowed, source):
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ValueError(f"{source}: unknown keys: {', '.join(unknown)}")


def _require_str(mapping, key, source):
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{source}: {key} must be a non-empty string')
    return value


def _require_dict(mapping, key, source):
    if key not in mapping:
        raise ValueError(f'{source}: missing [{key}] table')
    value = mapping[key]
    if not isinstance(value, dict):
        raise ValueError(f'{source}: {key} must be a table')
    return dict(value)


def _optional_dict(mapping, key, source):
    if key not in mapping:
        return {}
    return _require_dict(mapping, key, source)


def _require_str_list(mapping, key, source):
    value = mapping.get(key)
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f'{source}: {key} must be a list of non-empty strings')
    if not value:
        raise ValueError(f'{source}: {key} must not be empty')
    return list(value)


def _owner_object(value, source):
    if isinstance(value, str) and value.strip():
        return {'name': value}
    if isinstance(value, dict):
        name = value.get('name')
        if isinstance(name, str) and name.strip():
            return dict(value)
    raise ValueError(f'{source}: owner must be a non-empty string or table with name')


def _format_json(payload):
    return json.dumps(payload, ensure_ascii=False, indent=2) + '\n'


def _render_root_package(root_spec):
    source = 'manifest.toml'
    _reject_unknown_keys(root_spec, ROOT_KEYS, source)
    payload = {
        'name': _require_str(root_spec, 'name', source),
        'version': _require_str(root_spec, 'version', source),
        'description': _require_str(root_spec, 'description', source),
        'license': _require_str(root_spec, 'license', source),
    }
    for key in ('dependencies', 'pi', 'pi-subagents'):
        section = _optional_dict(root_spec, key, source)
        if section:
            payload[key] = section
    return payload


def _render_marketplace(root_spec, packages, root_owner):
    source = 'manifest.toml'
    marketplace = _require_dict(root_spec, 'marketplace', source)
    marketplace_source = 'manifest.toml [marketplace]'
    _reject_unknown_keys(marketplace, MARKETPLACE_KEYS, marketplace_source)
    marketplace_name = _require_str(marketplace, 'name', marketplace_source)
    marketplace_description = _require_str(
        marketplace, 'description', marketplace_source
    )
    marketplace_plugins = _require_str_list(marketplace, 'plugins', marketplace_source)
    if len(set(marketplace_plugins)) != len(marketplace_plugins):
        raise ValueError(f'{marketplace_source}: plugins must not repeat')

    entries = []
    for plugin_name in marketplace_plugins:
        pkg = packages.get(plugin_name)
        if pkg is None:
            raise ValueError(f'{marketplace_source}: unknown plugin {plugin_name}')
        entries.append(
            {
                'name': pkg['name'],
                'source': f'./plugins/{plugin_name}',
                'description': pkg['description'],
                'version': pkg['version'],
                'license': pkg['license'],
            }
        )
    return {
        'name': marketplace_name,
        'owner': root_owner,
        'description': marketplace_description,
        'plugins': entries,
    }


def _render_target_payload(target, pkg, author, pkg_spec, source):
    if target != 'pi':
        payload = {}
        if target == 'plugin':
            payload['$schema'] = PLUGIN_SCHEMA
        payload['name'] = pkg['name']
        payload['version'] = pkg['version']
        if target in ('claude', 'antigravity'):
            payload['author'] = author
        payload['description'] = pkg['description']
        overrides = _optional_dict(pkg_spec, target, source)
        reserved = sorted(RESERVED_TARGET_KEYS.intersection(overrides))
        if reserved:
            raise ValueError(
                f"{source}: [{target}] must not override canonical keys: {', '.join(reserved)}"
            )
        payload.update(overrides)
        return payload

    payload = {
        'name': f"@{author['name']}/{pkg['name']}",
        'version': pkg['version'],
        'description': pkg['description'],
    }
    if pkg['dependencies']:
        payload['dependencies'] = pkg['dependencies']
    if pkg['peer_dependencies']:
        payload['peerDependencies'] = pkg['peer_dependencies']
    for key in ('pi', 'pi-subagents'):
        section = _optional_dict(pkg_spec, key, source)
        if section:
            payload[key] = section
    return payload


def _parse_package(toml_path, root_owner):
    source = str(toml_path)
    pkg_spec = _load_toml(toml_path)
    _reject_unknown_keys(pkg_spec, PACKAGE_KEYS, source)
    name = _require_str(pkg_spec, 'name', source)
    if name != toml_path.parent.name:
        raise ValueError(
            f'{source}: name {name!r} does not match directory {toml_path.parent.name!r}'
        )
    targets = _require_str_list(pkg_spec, 'targets', source)
    unknown = [target for target in targets if target not in TARGET_PATHS]
    if unknown:
        raise ValueError(f"{source}: unsupported targets: {', '.join(unknown)}")
    if len(set(targets)) != len(targets):
        raise ValueError(f'{source}: targets must not repeat')

    target_set = set(targets)
    for unlisted in sorted(set(TARGET_PATHS) - target_set):
        if _optional_dict(pkg_spec, unlisted, source):
            raise ValueError(f'{source}: [{unlisted}] table is not listed in targets')
    if 'pi' not in target_set:
        for pi_key in PI_ONLY_KEYS:
            if _optional_dict(pkg_spec, pi_key, source):
                raise ValueError(f'{source}: [{pi_key}] table requires "pi" in targets')

    pkg = {
        'name': name,
        'version': _require_str(pkg_spec, 'version', source),
        'description': _require_str(pkg_spec, 'description', source),
        'license': _require_str(pkg_spec, 'license', source),
        'dependencies': _optional_dict(pkg_spec, 'dependencies', source),
        'peer_dependencies': _optional_dict(pkg_spec, 'peer_dependencies', source),
    }
    targets_rendered = {
        TARGET_PATHS[target]: _format_json(
            _render_target_payload(target, pkg, root_owner, pkg_spec, source)
        )
        for target in targets
    }
    return pkg, targets_rendered


def collect_rendered_manifests(root=None):
    base = Path(root) if root is not None else ROOT
    root_spec = _load_toml(base / 'manifest.toml')
    root_owner = _owner_object(root_spec.get('owner'), 'manifest.toml')
    root_package = _render_root_package(root_spec)

    plugins_dir = base / 'plugins'
    if not plugins_dir.is_dir():
        raise FileNotFoundError(f'missing plugins directory: {plugins_dir}')
    package_dirs = sorted(
        path
        for path in plugins_dir.iterdir()
        if path.is_dir() and not path.name.startswith('.')
    )
    if not package_dirs:
        raise ValueError(f'no package manifests found under {plugins_dir}')

    packages = {}
    rendered = {}
    managed_targets = []
    for pkg_dir in package_dirs:
        toml_path = pkg_dir / 'manifest.toml'
        pkg, target_outputs = _parse_package(toml_path, root_owner)
        packages[pkg['name']] = pkg
        for rel_path in TARGET_PATHS.values():
            managed_targets.append(pkg_dir / rel_path)
        for rel_path, content in target_outputs.items():
            rendered[pkg_dir / rel_path] = content

    marketplace = _render_marketplace(root_spec, packages, root_owner)
    rendered[base / 'package.json'] = _format_json(root_package)
    rendered[base / '.claude-plugin' / 'marketplace.json'] = _format_json(marketplace)
    return rendered, managed_targets


def sync_manifests(root=None, check=False):
    rendered, managed_targets = collect_rendered_manifests(root=root)
    stale = []
    for target, expected in rendered.items():
        expected_bytes = expected.encode('utf-8')
        current = target.read_bytes() if target.is_file() else None
        if current != expected_bytes:
            if check:
                stale.append(str(target))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(expected_bytes)
    for target in managed_targets:
        if target not in rendered and target.is_file():
            if check:
                stale.append(str(target))
            else:
                target.unlink()
    return stale


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Generate package and marketplace JSON manifests from manifest.toml.'
    )
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--root', type=Path)
    args = parser.parse_args(argv)
    try:
        stale = sync_manifests(root=args.root, check=args.check)
    except (ValueError, OSError) as error:
        print(f'manifest sync error: {error}', file=sys.stderr)
        return 2
    if stale:
        for path in stale:
            print(f'stale manifest: {path}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
