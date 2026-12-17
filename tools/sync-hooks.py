#!/usr/bin/env python3
"""Render Claude, Codex, and Antigravity hook manifests from plugins/*/hooks.toml."""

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


def _render_command(hook, harness):
    interpreter = hook['interpreter']
    script = hook['script']
    if harness == 'claude':
        return f'{interpreter} "${{CLAUDE_PLUGIN_ROOT}}/{script}"'
    if harness == 'codex':
        return f'{interpreter} "${{PLUGIN_ROOT}}/{script}"'
    if harness == 'antigravity':
        return f'{interpreter} ./{script} --antigravity'
    raise ValueError(f'unknown harness: {harness}')


def render_plugin_hooks(spec):
    """Return {output_rel_path: formatted_json_str} for one parsed hooks.toml."""
    plugin_name = spec.get('plugin')
    if not isinstance(plugin_name, str) or not plugin_name:
        raise ValueError('hooks.toml requires a non-empty plugin name')
    groups = spec.get('groups')
    if not isinstance(groups, list) or not groups:
        raise ValueError(f'{plugin_name}: hooks.toml requires at least one [[groups]]')

    per_harness = {'claude': {}, 'codex': {}, 'antigravity': {}}
    for group in groups:
        event = group.get('event')
        matchers = group.get('matchers') or {}
        hooks = group.get('hooks') or []
        if not event or not hooks:
            raise ValueError(f'{plugin_name}: group requires event and hooks')
        for harness in ('claude', 'codex', 'antigravity'):
            matcher = matchers.get(harness)
            if not matcher:
                raise ValueError(f'{plugin_name}: group missing matcher for {harness}')
            rendered_hooks = []
            for hook in hooks:
                entry = {
                    'type': 'command',
                    'command': _render_command(hook, harness),
                }
                if 'timeout' in hook:
                    entry['timeout'] = hook['timeout']
                if harness in ('claude', 'codex') and 'statusMessage' in hook:
                    entry['statusMessage'] = hook['statusMessage']
                rendered_hooks.append(entry)
            per_harness[harness].setdefault(event, []).append(
                {'matcher': matcher, 'hooks': rendered_hooks}
            )

    return {
        'hooks.json': json.dumps({plugin_name: per_harness['antigravity']}, indent=2)
        + '\n',
        'hooks/claude.json': json.dumps({'hooks': per_harness['claude']}, indent=2)
        + '\n',
        'hooks/codex.json': json.dumps({'hooks': per_harness['codex']}, indent=2)
        + '\n',
    }


def sync_hooks(plugins_dir=None, check=False):
    base = Path(plugins_dir) if plugins_dir else ROOT / 'plugins'
    stale = []
    for toml_path in sorted(base.glob('*/hooks.toml')):
        spec = tomllib.loads(toml_path.read_text(encoding='utf-8'))
        rendered = render_plugin_hooks(spec)
        plugin_dir = toml_path.parent
        for rel_path, expected in rendered.items():
            target = plugin_dir / rel_path
            current = target.read_text(encoding='utf-8') if target.is_file() else None
            if current != expected:
                if check:
                    stale.append(str(target))
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(expected, encoding='utf-8')
    return stale


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Generate hook manifests from plugins/*/hooks.toml.'
    )
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--plugins-dir', type=Path)
    args = parser.parse_args(argv)
    stale = sync_hooks(plugins_dir=args.plugins_dir, check=args.check)
    if stale:
        for path in stale:
            print(f'stale hook manifest: {path}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
