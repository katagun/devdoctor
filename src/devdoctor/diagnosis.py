"""A bounded disk report shared by the CLI and read-only agent tools."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from devdoctor import discovery, registry
from devdoctor.ports import Shell
from devdoctor.types import (
    CommandAction,
    DeletePathAction,
    Entry,
    Risk,
    ScanFilters,
    cleanup_action_to_dict,
)

Kind = Literal["review", "advice-only", "restricted"]
KINDS: tuple[Kind, ...] = ("review", "advice-only", "restricted")
PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PER_KIND = 2


@dataclass(frozen=True)
class Finding:
    provider: str | None
    kind: Kind
    risk: str
    volume: str
    footprint_bytes: int | None
    reclaimable_bytes: int | None
    review_id: str | None


def review_id(entry: Entry) -> str:
    """An opaque selector for a fresh local scan, never an approval."""
    state = [
        entry.provider,
        entry.id,
        str(entry.path),
        entry.risk,
        entry.mtime,
        entry.footprint_bytes,
        entry.reclaimable_bytes,
        entry.covers,
        [cleanup_action_to_dict(a) for a in entry.cleanup_actions()],
        [a.identity for a in entry.actions if isinstance(a, DeletePathAction)],
    ]
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _volume(path: Path | None, device: int | None) -> str:
    if device is None or path is None or not path.is_absolute():
        return "unknown"
    try:
        return "workspace" if path.stat().st_dev == device else "other"
    except (OSError, ValueError):
        return "unknown"


def _finding(entry: Entry, device: int | None, share_names: bool) -> Finding:
    kind: Kind = "advice-only"
    if any(isinstance(a, (CommandAction, DeletePathAction)) for a in entry.actions):
        kind = "review" if entry.risk in (Risk.SAFE, Risk.RECLAIMABLE) else "restricted"
    return Finding(
        entry.provider if share_names and PROVIDER_ID.fullmatch(entry.provider) else None,
        kind,
        entry.risk.value,
        _volume(entry.path, device),
        entry.footprint_bytes,
        entry.reclaimable_bytes if kind == "review" else None,
        review_id(entry)
        if kind == "review" and share_names and PROVIDER_ID.fullmatch(entry.provider)
        else None,
    )


def diagnose(shell: Shell, *, kind: Kind | None = None, limit: int = PER_KIND) -> dict[str, object]:
    """Never return local paths, labels, actions, or diagnostic text to an agent."""
    try:
        current = Path.cwd()
        device, free = current.stat().st_dev, shutil.disk_usage(current).free
    except OSError:
        device, free = None, None
    base = {"schema_version": 1, "workspace_free_bytes": free}
    # Discovery logs can contain paths even on a successful scan.
    logger = logging.getLogger("devdoctor")
    level = logger.level
    try:
        logger.setLevel(logging.CRITICAL + 1)
        report = discovery.scan(registry.load_providers(shell), ScanFilters(), datetime.now(UTC))
    except Exception:
        # Keep arbitrary provider/configuration failures behind the disclosure boundary.
        return {**base, "status": "unavailable", "reason": "scan_failed"}
    finally:
        logger.setLevel(level)
    share_names = not os.environ.get("DEVDOCTOR_PATHS_YAML")
    rows = [_finding(entry, device, share_names) for entry in report.entries]
    rows.sort(key=lambda r: (r.volume == "workspace", r.footprint_bytes or 0), reverse=True)
    groups = {k: [r for r in rows if r.kind == k] for k in KINDS}
    partial = report.diagnostics or report.skipped_paths or device is None
    return {
        **base,
        "status": "partial" if partial else "ok",
        "scope": "configured-providers",
        "diagnostic_count": len(report.diagnostics),
        "skipped_path_count": len(report.skipped_paths),
        "finding_counts": {k: len(group) for k, group in groups.items()},
        "unknown_reclaim_estimate_count": sum(
            row.reclaimable_bytes is None for row in groups["review"]
        ),
        "findings": [
            asdict(row)
            for k, group in groups.items()
            if kind is None or k == kind
            for row in group[:limit]
        ],
    }
