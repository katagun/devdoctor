"""Find what ``git worktree remove`` would delete that is not the worktree's own work.

git refuses to remove a worktree holding a nested repository only when that
repository is not ignored. Ignored nested repositories and worktrees are deleted
with it, uncommitted work included, and ``git status`` cannot see them.

Spec: docs/superpowers/specs/2026-09-12-git-worktree-provider-design.md §5.1, state 9.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from pathlib import Path

from devdoctor.providers._worktree_states import NestedCheck

GIT_ENTRY = ".git"
# git's own repository test: what a bare repository, or a .git directory, holds.
REPOSITORY_FILE = "HEAD"
REPOSITORY_DIRS = frozenset({"objects", "refs"})


def check_nesting(worktree: Path, registered: Iterable[str]) -> NestedCheck:
    """Look for a registered worktree, a repository or an unreadable directory inside.

    A directory below the root is a repository when it holds a ``.git`` entry, or a
    regular ``HEAD`` file with ``objects`` and ``refs`` directories, as a bare
    repository does. ``registered`` holds the resolved paths of every worktree the
    scan listed. The walk does not follow symlinks, skips the worktree's own ``.git``
    and stops at the first finding.
    """
    root = os.path.realpath(worktree)
    inside = sorted(path for path in registered if _strictly_inside(path, root))
    if inside:
        return NestedCheck(nested=os.path.relpath(inside[0], root))
    return _walk(root)


def check_deletion_root(path: Path) -> NestedCheck:
    """Check a recursive deletion, including its root. rm unlinks symlinks in place."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return NestedCheck()
    except OSError:
        return NestedCheck(unreadable=".")
    if not stat.S_ISDIR(mode):
        return NestedCheck()
    return _walk(os.fspath(path), include_root=True)


def _walk(root: str, *, include_root: bool = False) -> NestedCheck:
    unreadable: list[str] = []

    def record(error: OSError) -> None:
        unreadable.append(str(error.filename))

    for directory, dirnames, filenames in os.walk(root, onerror=record):
        if unreadable:
            break
        dirnames.sort()
        if directory == root and not include_root:
            if GIT_ENTRY in dirnames:
                dirnames.remove(GIT_ENTRY)
            continue
        if GIT_ENTRY in dirnames or GIT_ENTRY in filenames:
            return NestedCheck(nested=os.path.relpath(directory, root))
        if _looks_like_repository(directory, dirnames, filenames):
            return NestedCheck(nested=os.path.relpath(directory, root))
    if unreadable:
        return NestedCheck(unreadable=os.path.relpath(unreadable[0], root))
    return NestedCheck()


def _looks_like_repository(directory: str, dirnames: list[str], filenames: list[str]) -> bool:
    if REPOSITORY_FILE not in filenames or not REPOSITORY_DIRS.issubset(dirnames):
        return False
    try:
        head = os.lstat(os.path.join(directory, REPOSITORY_FILE))
        parts = [os.lstat(os.path.join(directory, name)) for name in REPOSITORY_DIRS]
    except OSError:
        return True  # cannot rule it out
    return stat.S_ISREG(head.st_mode) and all(stat.S_ISDIR(part.st_mode) for part in parts)


def _strictly_inside(path: str, root: str) -> bool:
    return path != root and path.startswith(root.rstrip(os.sep) + os.sep)
