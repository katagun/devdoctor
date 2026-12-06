"""Filesystem locations shared by OpenClaw storage providers."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from pathlib import Path


def state_directories() -> list[Path]:
    configured = os.environ.get("OPENCLAW_STATE_DIR")
    if configured:
        return [Path(configured).expanduser().absolute()]
    home = Path(os.environ.get("OPENCLAW_HOME") or Path.home()).expanduser().absolute()
    return [home / ".openclaw", *sorted(home.glob(".openclaw-*"))]


def npm_plugin_stores() -> tuple[Path, ...]:
    return _distinct_directories(state / "npm" for state in state_directories())


def node_compile_cache_directories() -> tuple[Path, ...]:
    state_caches = [state / "tmp/node-compile-cache" for state in state_directories()]
    configured = os.environ.get("NODE_COMPILE_CACHE")
    if configured:
        base = Path(configured).expanduser().absolute()
        real_base = Path(os.path.realpath(base))
        # A shared base can also be a legacy cache directory or lie inside one.
        state_caches = [
            path for path in state_caches if not real_base.is_relative_to(os.path.realpath(path))
        ]
    else:
        temp = os.environ.get("TMPDIR") or os.environ.get("TMP") or os.environ.get("TEMP") or "/tmp"
        base = Path(temp).absolute() / "node-compile-cache"
    return _distinct_directories([*state_caches, base / "openclaw"])


def _distinct_directories(paths: Iterable[Path]) -> tuple[Path, ...]:
    """Return physical, non-overlapping roots, skipping symlinked roots."""
    roots: dict[Path, None] = {}
    for path in paths:
        try:
            mode = path.lstat().st_mode
        except OSError:
            continue
        if stat.S_ISDIR(mode):
            roots[Path(os.path.realpath(path))] = None
    return tuple(root for root in roots if not any(parent in roots for parent in root.parents))
