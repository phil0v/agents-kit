#!/usr/bin/env python3
"""Sync canonical review scope defaults to code-flow and code-quality."""

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CANON_PATH = REPO_ROOT / 'standards' / 'scope-defaults.json'
FLOW_TARGET = (
    REPO_ROOT / 'plugins' / 'code-flow' / 'scripts' / '_flow' / 'scope-defaults.json'
)
QUALITY_TARGET = (
    REPO_ROOT
    / 'plugins'
    / 'code-quality'
    / 'skills'
    / 'code-reviewer'
    / 'scripts'
    / 'review-scope-defaults.json'
)


def _render_flow(canon):
    return json.dumps(canon, indent=2, ensure_ascii=True) + '\n'


def _render_quality(canon):
    payload = {
        'exclude': canon['exclude'],
        'secret_paths': canon['secret_paths'],
        'grouping': canon['grouping'],
    }
    return json.dumps(payload, indent=2, ensure_ascii=True) + '\n'


def sync(check=False):
    canon = json.loads(CANON_PATH.read_text(encoding='utf-8'))
    targets = {
        FLOW_TARGET: _render_flow(canon),
        QUALITY_TARGET: _render_quality(canon),
    }
    stale = []
    for path, content in targets.items():
        current = path.read_text(encoding='utf-8') if path.is_file() else None
        if current != content:
            stale.append(path)
            if not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding='utf-8')
    if check and stale:
        for path in stale:
            print(
                f'stale review-core file: {path.relative_to(REPO_ROOT)}',
                file=sys.stderr,
            )
        return 1
    if not check:
        print(f'review-core: synced {len(targets)} files')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    return sync(check=args.check)


if __name__ == '__main__':
    sys.exit(main())
