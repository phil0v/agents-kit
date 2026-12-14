#!/usr/bin/env python3
import argparse
import os
import runpy
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
RoleProfiles = runpy.run_path(str(PACKAGE_ROOT / 'scripts/role-profile.py'))[
    'RoleProfiles'
]
NATIVE_FORMS = runpy.run_path(str(PACKAGE_ROOT / 'scripts/native_agent_forms.py'))
plan_install = runpy.run_path(str(PACKAGE_ROOT / 'scripts/native_install.py'))[
    'plan_install'
]


def main():
    parser = argparse.ArgumentParser(
        description='Install symlinks for Empryo agent forms into ~/.empryo/agents.',
        allow_abbrev=False,
    )
    parser.parse_args()
    try:
        profiles = RoleProfiles(PACKAGE_ROOT)
        sources = NATIVE_FORMS['expected_forms'](PACKAGE_ROOT, 'empryo', profiles.roles)
    except (ValueError, OSError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
    empryo_dir = Path.home() / '.empryo'
    agents_dir = empryo_dir / 'agents'
    to_create, unchanged, errors = plan_install(
        sources, (empryo_dir, agents_dir), agents_dir
    )
    if errors:
        for error in errors:
            print(f'error: {error}', file=sys.stderr)
        return 1
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        for source, dest in to_create:
            os.symlink(str(source), str(dest))
    except OSError as error:
        print(f'error: failed to install link: {error}', file=sys.stderr)
        return 1
    print(
        f'empryo: linked {len(to_create)} agents ({unchanged} unchanged) in {agents_dir}'
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
