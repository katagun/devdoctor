from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock

from devdoctor.storage.base import StorageBackend


class DiskDashboardCache:
    """Protect dashboard summaries and automatic snapshots from stale scans."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._generation = 0

    def generation(self) -> int:
        with self._lock:
            return self._generation

    @contextmanager
    def writing(self, generation: int) -> Iterator[bool]:
        """Serialize the generation check and both writes with cleanup invalidation."""
        with self._lock:
            yield generation == self._generation

    def invalidate(self, storage: StorageBackend) -> None:
        with self._lock:
            self._generation += 1
            storage.clear_disk_dashboard_summary()
