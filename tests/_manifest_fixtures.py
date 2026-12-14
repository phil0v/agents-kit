import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import REPOSITORY, load_script_module

SYNC_MANIFESTS_SCRIPT = REPOSITORY / 'tools' / 'sync-manifests.py'
_SYNC_MANIFESTS = load_script_module(SYNC_MANIFESTS_SCRIPT, 'tests_sync_manifests')
PACKAGE_MANIFEST_PATHS = tuple(_SYNC_MANIFESTS.TARGET_PATHS.values())


def copy_manifest_tree(dst_root):
    shutil.copy2(REPOSITORY / 'manifest.toml', dst_root / 'manifest.toml')
    shutil.copy2(REPOSITORY / 'package.json', dst_root / 'package.json')
    (dst_root / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPOSITORY / '.claude-plugin' / 'marketplace.json',
        dst_root / '.claude-plugin' / 'marketplace.json',
    )
    plugins_dst = dst_root / 'plugins'
    plugins_dst.mkdir(parents=True, exist_ok=True)
    for src_pkg in sorted((REPOSITORY / 'plugins').iterdir()):
        if not src_pkg.is_dir() or src_pkg.name.startswith('.'):
            continue
        dst_pkg = plugins_dst / src_pkg.name
        dst_pkg.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_pkg / 'manifest.toml', dst_pkg / 'manifest.toml')
        for rel in PACKAGE_MANIFEST_PATHS:
            src_file = src_pkg / rel
            if src_file.is_file():
                dst_file = dst_pkg / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)


def snapshot_tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob('*'))
        if path.is_file()
    }


def collect_json_versions(root):
    versions = {
        'package.json': json.loads((root / 'package.json').read_text(encoding='utf-8'))[
            'version'
        ],
    }
    marketplace = json.loads(
        (root / '.claude-plugin' / 'marketplace.json').read_text(encoding='utf-8')
    )
    for entry in marketplace['plugins']:
        versions[f".claude-plugin/marketplace.json#{entry['name']}"] = entry['version']
    for pkg_dir in sorted((root / 'plugins').iterdir()):
        if not pkg_dir.is_dir():
            continue
        for rel in PACKAGE_MANIFEST_PATHS:
            manifest = pkg_dir / rel
            if manifest.is_file():
                versions[f'plugins/{pkg_dir.name}/{rel}'] = json.loads(
                    manifest.read_text(encoding='utf-8')
                )['version']
    return versions
