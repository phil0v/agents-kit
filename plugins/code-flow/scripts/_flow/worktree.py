"""Manage detached temporary git worktrees for isolated close-out review."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterable, Optional, Union

import repository

WORKTREE_DIR_PREFIX = 'code-flow-review-wt-'


def _validate_rel_path(raw_path: str) -> str:
    if not isinstance(raw_path, str) or not raw_path or '\0' in raw_path:
        raise ValueError(f'invalid repository path: {raw_path!r}')
    cleaned = raw_path.strip()
    while cleaned.startswith('./'):
        cleaned = cleaned[2:]
    parts = cleaned.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'invalid repository path: {raw_path!r}')
    return '/'.join(parts)


def _remove_existing_target(target: Path) -> None:
    if not os.path.lexists(target):
        return
    if os.path.islink(target) or not target.is_dir():
        target.unlink()
    else:
        shutil.rmtree(target)


def materialize_scope(
    repo_root: Union[str, Path],
    worktree_dir: Union[str, Path],
    scoped_paths: Iterable[str],
) -> None:
    """Copy scoped working-tree files into worktree_dir and remove scoped deletions."""
    repo_path = Path(repo_root).resolve()
    wt_path = Path(worktree_dir).resolve()
    repo_real = str(repo_path)

    for raw_path in scoped_paths:
        rel_path = _validate_rel_path(raw_path)
        src = repo_path / rel_path
        dst = wt_path / rel_path
        if not os.path.lexists(src):
            if os.path.lexists(dst) and (os.path.islink(dst) or not dst.is_dir()):
                dst.unlink()
            continue
        if os.path.islink(src):
            dst.parent.mkdir(parents=True, exist_ok=True)
            _remove_existing_target(dst)
            os.symlink(os.readlink(src), dst)
            continue
        src_real = str(src.resolve())
        if os.path.commonpath([src_real, repo_real]) != repo_real:
            raise ValueError(f'scoped path escapes repository: {rel_path}')
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            _remove_existing_target(dst)
            shutil.copy2(src, dst)


def remove_worktree(
    repo_root: Union[str, Path],
    worktree_path: Union[str, Path],
    root_dir: Optional[Union[str, Path]] = None,
) -> bool:
    """Unregister a git worktree and delete its directory and temporary parent."""
    wt_target = Path(worktree_path)
    root_target = Path(root_dir) if root_dir else None
    existed = os.path.lexists(wt_target) or (
        root_target is not None and os.path.lexists(root_target)
    )
    removed_git = False
    try:
        repository.run_git(
            str(repo_root), 'worktree', 'remove', '--force', str(wt_target)
        )
        removed_git = True
    except ValueError:
        shutil.rmtree(wt_target, ignore_errors=True)
        try:
            repository.run_git(str(repo_root), 'worktree', 'prune')
        except ValueError:
            pass
    if os.path.lexists(wt_target):
        shutil.rmtree(wt_target, ignore_errors=True)
    if root_target is not None and os.path.lexists(root_target):
        shutil.rmtree(root_target, ignore_errors=True)
    return bool(existed or removed_git)


def create_review_worktree(
    repo_root: Union[str, Path],
    baseline: str,
    baseline_commit: Optional[str],
    scoped_paths: Iterable[str],
) -> dict[str, Any]:
    """Create a detached temporary git worktree populated with scoped working-tree files."""
    if not baseline_commit or not isinstance(baseline_commit, str):
        raise ValueError('isolated_worktree requires a valid baseline commit')
    repo_resolved = Path(repo_root).resolve()
    tmp_dir = Path(tempfile.mkdtemp(prefix=WORKTREE_DIR_PREFIX)).resolve()
    worktree_dir = tmp_dir / 'worktree'
    created = False
    try:
        repository.run_git(
            str(repo_resolved),
            'worktree',
            'add',
            '--detach',
            str(worktree_dir),
            baseline_commit,
        )
        created = True
        materialize_scope(repo_resolved, worktree_dir, scoped_paths)
    except Exception:
        if created:
            remove_worktree(repo_resolved, worktree_dir, root_dir=tmp_dir)
        else:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return {
        'active': True,
        'path': str(worktree_dir),
        'root_dir': str(tmp_dir),
        'baseline': baseline,
        'baseline_commit': baseline_commit,
    }


def active_worktree_path(state: dict[str, Any]) -> Optional[str]:
    """Return the active isolated worktree path from flow state if it exists on disk."""
    wt = state.get('review_worktree')
    if not isinstance(wt, dict) or not wt.get('active'):
        return None
    path = wt.get('path')
    if isinstance(path, str) and path and Path(path).is_dir():
        return path
    return None


def cleanup_review_worktree(state: dict[str, Any]) -> dict[str, Any]:
    """Remove any registered review worktree in state and mark it inactive."""
    wt = state.get('review_worktree')
    if not isinstance(wt, dict) or not wt.get('path'):
        return {'cleaned': False, 'worktree_path': None}
    worktree_path = wt['path']
    was_active = bool(wt.get('active'))
    removed = remove_worktree(state['repo'], worktree_path, root_dir=wt.get('root_dir'))
    wt['active'] = False
    wt['cleaned'] = True
    return {
        'cleaned': bool(was_active and removed),
        'worktree_path': worktree_path,
    }
