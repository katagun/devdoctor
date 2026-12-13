"""On-demand exact duplicates. Results never enter cleanup or scan totals."""

from __future__ import annotations

import hashlib
import os
import stat
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from devdoctor.providers._walk import PROJECT_ROOTS, PRUNE_DIR_NAMES
from devdoctor.sizer import allocated_bytes
from devdoctor.types import Risk

DEFAULT_MIN_SIZE = 50_000_000
_CHUNK = 1024 * 1024
_ROOTS = ("Desktop", "Documents", "Downloads", "Movies", "Music", "Pictures", "Videos")
_SKIP_DIRS = {name.casefold() for name in PRUNE_DIR_NAMES} | {
    "node_modules",
    "cache",
    "caches",
    "target",
    "build",
    "dist",
}
_PACKAGES = (".app", ".photoslibrary", ".musiclibrary", ".tvlibrary", ".sparsebundle")


@dataclass(frozen=True)
class DuplicateGroup:
    size_bytes: int
    paths: list[str]
    repeated_bytes: int


@dataclass(frozen=True)
class DuplicateReport:
    groups: list[DuplicateGroup]
    min_size_bytes: int
    repeated_bytes: int
    files_hashed: int
    skipped: int
    risk: Risk = Risk.DANGEROUS


@dataclass(frozen=True)
class _Candidate:
    path: Path
    info: os.stat_result

    def matches(self, current: os.stat_result) -> bool:
        return (
            os.path.samestat(self.info, current)
            and self.info.st_size == current.st_size
            and self.info.st_mtime_ns == current.st_mtime_ns
            and self.info.st_ctime_ns == current.st_ctime_ns
        )


def _roots(home: Path) -> list[Path]:
    # Only direct, visible children. Documents already includes Documents/projects.
    projects = [p[2:] for p in PROJECT_ROOTS if p.startswith("~/") and "/" not in p[2:]]
    return [home / name for name in (*_ROOTS, *projects) if not name.startswith(".")]


def _candidates(home: Path, minimum: int) -> tuple[list[_Candidate], int]:
    seen: set[tuple[int, int]] = set()
    files: list[_Candidate] = []
    skipped = 0
    for root in _roots(home):
        try:
            info = root.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            skipped += 1
            continue
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) in seen:
            continue
        seen.add((info.st_dev, info.st_ino))
        skipped += _collect(root, info.st_dev, minimum, files)
    return files, skipped


@contextmanager
def _listing(directory: Path) -> Iterator[Iterator[os.DirEntry[str]]]:
    """Do not follow a directory replaced with a symlink after it was queued."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with os.scandir(fd) as listing:
            yield listing
    finally:
        os.close(fd)


def _collect(root: Path, device: int, minimum: int, files: list[_Candidate]) -> int:
    skipped = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with _listing(directory) as listing:
                for child in listing:
                    if child.name.startswith("."):
                        continue
                    try:
                        st = child.stat(follow_symlinks=False)
                    except OSError:
                        skipped += 1
                        continue
                    if st.st_dev != device:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        name = child.name.casefold()
                        if name not in _SKIP_DIRS and not name.endswith(_PACKAGES):
                            pending.append(directory / child.name)
                    elif stat.S_ISREG(st.st_mode) and st.st_size >= minimum:
                        path = directory / child.name
                        if allocated_bytes(st) and _utf8_path(str(path)):
                            files.append(_Candidate(path, st))
                        else:
                            skipped += 1
        except OSError:
            skipped += 1
    return skipped


def _utf8_path(path: str) -> bool:
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _digest(file: _Candidate) -> bytes | None:
    # A path may have been replaced since discovery. Never follow a replacement
    # symlink or block on a FIFO. Bound the read even if a writer keeps appending.
    fd = os.open(file.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not file.matches(os.fstat(fd)):
            return None
        digest = hashlib.sha256()
        remaining = file.info.st_size
        while remaining:
            chunk = stream.read(min(remaining, _CHUNK))
            if not chunk:
                return None
            digest.update(chunk)
            remaining -= len(chunk)
        return digest.digest() if file.matches(os.fstat(fd)) else None


def _unchanged(file: _Candidate) -> bool:
    try:
        return file.matches(file.path.lstat())
    except OSError:
        return False


def find_duplicates(home: Path, minimum: int = DEFAULT_MIN_SIZE) -> DuplicateReport:
    """Hash only equal-length files with distinct identities. Never select a survivor."""
    if minimum <= 0:
        raise ValueError("minimum size must be positive")
    files, skipped = _candidates(home, minimum)
    sizes: dict[int, dict[tuple[int, int], _Candidate]] = defaultdict(dict)
    for file in sorted(files, key=lambda f: f.path):
        st = file.info
        sizes[st.st_size].setdefault((st.st_dev, st.st_ino), file)

    hashed = 0
    groups: list[DuplicateGroup] = []
    for size, candidates in sizes.items():
        if len(candidates) <= 1:
            continue
        matches: dict[bytes, list[_Candidate]] = defaultdict(list)
        for candidate in candidates.values():
            try:
                digest = _digest(candidate)
            except OSError:
                digest = None
            if digest is None:
                skipped += 1
                continue
            hashed += 1
            matches[digest].append(candidate)
        for copies in matches.values():
            if len(copies) <= 1:
                continue
            paths = [str(copy.path) for copy in copies if _unchanged(copy)]
            skipped += len(copies) - len(paths)
            if len(paths) > 1:
                groups.append(DuplicateGroup(size, paths, (len(paths) - 1) * size))
    groups.sort(key=lambda group: (-group.repeated_bytes, group.paths))
    return DuplicateReport(groups, minimum, sum(g.repeated_bytes for g in groups), hashed, skipped)
