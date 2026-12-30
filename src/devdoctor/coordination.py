"""POSIX coordination shared by CLI and HTTP processes in the same XDG home."""

from __future__ import annotations

import contextlib
import fcntl
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from devdoctor._storage import default_data_dir

# Only cleanup commands inherit the lease. Closing the last copy releases it,
# including when a command outlives a killed CLI or server.
command_fds: ContextVar[tuple[int, ...]] = ContextVar("command_fds", default=())


class Busy(BlockingIOError):
    """A cleanup owns the slot or a snapshot is committing."""


@contextmanager
def _lock(name: str, mode: int) -> Iterator[int]:
    root = default_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    # Never replace or unlink a lock inode. Independent opens must contend even
    # between two app instances in the same interpreter.
    fd = os.open(root / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, mode)
        except BlockingIOError as exc:
            raise Busy("A cleanup or snapshot write is already active") from exc
        yield fd
    finally:
        os.close(fd)


def exclusive() -> contextlib.AbstractContextManager[int]:
    return _lock("cleanup.lock", fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def command(fd: int) -> Iterator[None]:
    token = command_fds.set((fd,))
    try:
        yield
    finally:
        command_fds.reset(token)


def advance(fd: int) -> str:
    """Change the epoch before a cleanup, even if it later dies without unwinding."""
    job = uuid.uuid4()
    if os.pwrite(fd, job.bytes, 0) != len(job.bytes):
        raise OSError("Could not record cleanup generation")
    return job.hex


def generation() -> bytes | None:
    """None means a live scan may proceed but cannot publish its result."""
    try:
        with _lock("cleanup.lock", fcntl.LOCK_SH | fcntl.LOCK_NB) as fd:
            return os.pread(fd, 16, 0)
    except OSError:
        return None


@contextmanager
def publishing(epoch: bytes | None) -> Iterator[bool]:
    """Serialize cadence check, snapshot, retention and dashboard replacement."""
    if epoch is None:
        yield False
        return
    with (
        _lock("snapshot.lock", fcntl.LOCK_EX),
        _lock("cleanup.lock", fcntl.LOCK_SH | fcntl.LOCK_NB) as fd,
    ):
        yield os.pread(fd, 16, 0) == epoch
