"""Filesystem locations shared by OpenClaw storage providers."""

from __future__ import annotations

import os
import stat
from pathlib import Path


def state_directories() -> list[Path]:
    configured = os.environ.get("OPENCLAW_STATE_DIR")
    if configured:
        return [Path(configured).expanduser().absolute()]
    home = Path(os.environ.get("OPENCLAW_HOME") or Path.home()).expanduser().absolute()
    return [home / ".openclaw", *sorted(home.glob(".openclaw-*"))]


def npm_plugin_stores() -> tuple[Path, ...]:
    stores: dict[Path, None] = {}
    for state in state_directories():
        store = state / "npm"
        try:
            mode = store.lstat().st_mode
        except OSError:
            continue
        if stat.S_ISDIR(mode):
            stores[Path(os.path.realpath(store))] = None
    # Profile aliases can resolve to the same store or a store we already walk.
    return tuple(store for store in stores if not any(parent in stores for parent in store.parents))
