#!/usr/bin/env python3
from pathlib import Path
import sys

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from native_install import install_agents  # noqa: E402


def main():
    return install_agents(
        PACKAGE_ROOT,
        'opencode',
        'Install symlinks for OpenCode agent forms into ~/.config/opencode/agents.',
        ('.config', 'opencode', 'agents'),
    )


if __name__ == '__main__':
    sys.exit(main())
