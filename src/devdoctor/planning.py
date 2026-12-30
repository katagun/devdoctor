"""Data-only cleanup proposals. Execution always re-discovers the selected entries."""

from __future__ import annotations

import hashlib
import json

from devdoctor.cleanup import ConfirmRequired, preview
from devdoctor.types import CleanupOpts, DeletePathAction, Report, Risk, cleanup_action_to_dict


def plan_data(event: ConfirmRequired, *, yes_safe: bool) -> dict[str, object]:
    proposal = {
        "plan": [
            {
                "entry_id": row.entry.id,
                "provider": row.entry.provider,
                "label": row.entry.label,
                "path": None if row.entry.path is None else str(row.entry.path),
                "mtime": row.entry.mtime,
                "risk": row.entry.risk.value,
                "estimate_bytes": row.estimate_bytes,
                "actions": [cleanup_action_to_dict(action) for action in row.actions],
                "covers": list(row.entry.covers),
            }
            for row in event.plan
        ],
        "skipped": [{"entry_id": row.entry.id, "reason": row.reason} for row in event.skipped],
        "estimated_reclaimable_bytes": event.total_bytes,
        "unknown_entries": event.unknown_entries,
        "requires_approval": [
            row.entry.id for row in event.plan if not (yes_safe and row.entry.risk is Risk.SAFE)
        ],
    }
    targets = [
        a.identity for row in event.plan for a in row.actions if isinstance(a, DeletePathAction)
    ]
    fingerprint = hashlib.sha256(
        json.dumps([proposal, targets], sort_keys=True).encode()
    ).hexdigest()
    return {**proposal, "plan_id": fingerprint}


def preview_data(report: Report, *, yes_safe: bool, allow_dangerous: bool) -> dict[str, object]:
    opts = CleanupOpts(yes_safe=yes_safe, allow_dangerous=allow_dangerous)
    return plan_data(preview(report, opts), yes_safe=yes_safe)
