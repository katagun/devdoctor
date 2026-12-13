"""Filesystem locations shared by OpenClaw storage providers."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Iterator
from pathlib import Path

from devdoctor.providers.base import _stat_kwargs
from devdoctor.sizer import allocated_bytes
from devdoctor.types import AdviceAction, DiskUsage, Entry, HardlinkRecord, Risk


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


def agent_directories() -> Iterator[Path]:
    """Use each profile once. Never follow a link inside the agents tree."""
    seen: set[str] = set()
    for state in state_directories():
        agents = state / "agents"
        if agents.is_symlink() or not agents.is_dir():
            continue
        real = os.path.realpath(agents)
        if real in seen:
            continue
        seen.add(real)
        for agent in sorted(agents.glob("*")):
            if not agent.is_symlink() and agent.is_dir():
                yield agent


def history_entry(
    provider: str,
    path: Path,
    files: dict[Path, os.stat_result],
    *,
    label: str,
    advice: str,
    bucket: str | None = None,
    newest: float | None = None,
) -> Entry:
    """Only claim the regular files measured, including hard-linked names."""
    allocations = {(st.st_dev, st.st_ino): allocated_bytes(st) for st in files.values()}
    hardlinks = tuple(
        HardlinkRecord(
            st.st_dev, st.st_ino, allocations[st.st_dev, st.st_ino], st.st_nlink, (str(file),)
        )
        for file, st in files.items()
        if st.st_nlink > 1
    )
    size = sum(allocations.values())
    return Entry(
        provider=provider,
        id=str(path) if bucket is None else f"{path}:{bucket}",
        path=path,
        label=label,
        size_bytes=size,
        mtime=newest if newest is not None else max(st.st_mtime for st in files.values()),
        risk=Risk.DANGEROUS,
        recipe=[],
        usage=DiskUsage(size, None),
        actions=(AdviceAction(advice),),
        hardlinks=hardlinks,
        coverage_paths=tuple(files),
        **_stat_kwargs(path),
    )
