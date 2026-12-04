from __future__ import annotations

from threading import Lock

from devdoctor.storage.base import StorageBackend
from devdoctor.types import Report


class DiskDashboardCache:
    """Prevent an overlapping scan from restoring a summary after cleanup."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._generation = 0

    def generation(self) -> int:
        with self._lock:
            return self._generation

    def write(self, storage: StorageBackend, report: Report, generation: int) -> None:
        with self._lock:
            if generation == self._generation:
                storage.write_disk_dashboard_summary(report)

    def invalidate(self, storage: StorageBackend) -> None:
        with self._lock:
            self._generation += 1
            storage.clear_disk_dashboard_summary()
