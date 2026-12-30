"""One pending cleanup per data directory. Recovery never executes a plan."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from devdoctor import coordination
from devdoctor.cleanup import PlannedEntry
from devdoctor.cleanup_audit import build_event
from devdoctor.storage.base import StorageBackend
from devdoctor.types import CleanResult

logger = logging.getLogger(__name__)
PENDING = "pending-cleanup.jsonl"


class InterruptedCleanup(ValueError):
    """The first new execution found an earlier job without a terminal audit."""


def _recover(path: Path, storage: StorageBackend) -> bool:
    try:
        return _reconcile(path, storage)
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid pending cleanup record") from exc


def _reconcile(path: Path, storage: StorageBackend) -> bool:
    """Called under the exclusive lease. A committed terminal audit always wins."""
    with path.open() as stream:
        event = json.loads(stream.readline())
        if (
            not isinstance(event, dict)
            or event.get("type") != "cleanup"
            or event.get("outcome") != "interrupted"
            or not event.get("job_id")
            or not isinstance(event.get("plan"), list)
        ):
            raise ValueError("Invalid pending cleanup record")
        plan = {row["entry_id"]: row for row in event["plan"]}
        # A process killed mid-append can leave one torn final line. Never
        # attribute success to an action for which there is no complete record.
        results = []
        for line in stream:
            if not line.endswith("\n"):
                break
            result = json.loads(line)
            row = plan[result["entry_id"]]
            results.append(
                {**result, "provider": row["provider"], "path": row["path"], "label": row["label"]}
            )
    storage.clear_disk_dashboard_summary()
    missing = not any(row.get("job_id") == event["job_id"] for row in storage.read_audit_events())
    if missing:
        known = sum(row["freed_bytes"] for row in results)
        event.update(
            results=results, total_freed_bytes=known, total_estimated_reclaimed_bytes=known
        )
        storage.append_audit_event(event)
    path.unlink()
    return missing


def recover(directory: Path, storage: StorageBackend) -> str | None:
    """Reconcile a dead owner or return the ID of a still-locked job."""
    path = directory / PENDING
    if not path.exists():
        return None
    try:
        with coordination.exclusive():
            if path.exists():
                _recover(path, storage)
    except coordination.Busy:
        # An atomic replace can change the plan but never the job ID. The
        # owner may also finish and unlink the record before we open it.
        try:
            with path.open() as stream:
                return str(json.loads(stream.readline())["job_id"])
        except FileNotFoundError:
            return None
    return None


@dataclass(frozen=True)
class Job:
    id: str
    path: Path
    source: Literal["cli", "web"]

    @classmethod
    def start(
        cls,
        fd: int,
        directory: Path,
        source: Literal["cli", "web"],
        storage: Callable[[], StorageBackend],
    ) -> Job:
        path = directory / PENDING
        if path.exists() and _recover(path, storage()):
            raise InterruptedCleanup("Recovered an interrupted cleanup. Check history and rescan.")
        job = cls(coordination.advance(fd), path, source)
        job.checkpoint(())
        return job

    def checkpoint(self, plan: Sequence[PlannedEntry]) -> None:
        """Write before admission and again after approval, before any command."""
        event = build_event(
            [],
            "interrupted",
            source=self.source,
            plan=plan,
            entries=[],
            job_id=self.id,
            error=(
                "Cleanup process exited without an audit. Outcome unknown for unrecorded "
                "actions. Check state and rescan before retrying."
            ),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as tmp:
            try:
                json.dump(event, tmp)
                tmp.write("\n")
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def record(self, result: CleanResult) -> None:
        """Append resolved commands only. The final audit remains authoritative."""
        if result.status in {"ok", "error"}:
            try:
                with self.path.open("a") as stream:
                    stream.write(json.dumps(asdict(result)) + "\n")
            except OSError:
                logger.warning("Could not checkpoint cleanup result", exc_info=True)

    def finish(self) -> None:
        # A known terminal result (even a reported persistence failure) is not
        # a crash. A failed unlink after a successful audit is deduped on recovery.
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not retire cleanup checkpoint", exc_info=True)
