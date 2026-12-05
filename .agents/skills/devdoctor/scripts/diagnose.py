"""Project a local DevDoctor scan into a small disclosure-safe agent report."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

SCAN_TIMEOUT_SECONDS = 120
FINDINGS_PER_KIND = 2
ACTION_KINDS = ("review", "advice-only", "restricted")
PROVIDER_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
EXECUTABLE_ACTIONS = {"command", "delete_path"}
RISKS = {"safe", "reclaimable", "dangerous"}


def workspace_volume() -> tuple[int | None, int | None]:
    try:
        current = Path.cwd()
        return current.stat().st_dev, shutil.disk_usage(current).free
    except OSError:
        return None, None


def volume_relation(path: object, workspace_device: int | None) -> str:
    if workspace_device is None or not isinstance(path, str) or not path.startswith("/"):
        return "unknown"
    try:
        device = Path(path).stat().st_dev
    except (OSError, ValueError):
        return "unknown"
    return "workspace" if device == workspace_device else "other"


def byte_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def finding(entry: dict, workspace_device: int | None, share_provider_names: bool) -> dict:
    provider = entry.get("provider")
    if not (
        share_provider_names and isinstance(provider, str) and PROVIDER_NAME.fullmatch(provider)
    ):
        provider = None

    risk = entry.get("risk")
    if not isinstance(risk, str) or risk not in RISKS:
        risk = None
    actions = entry.get("actions")
    executable = isinstance(actions, list) and any(
        isinstance(action, dict) and action.get("kind") in EXECUTABLE_ACTIONS for action in actions
    )
    if not executable:
        kind = "advice-only"
    elif risk in ("safe", "reclaimable"):
        kind = "review"
    else:
        kind = "restricted"

    return {
        "provider": provider,
        "kind": kind,
        "risk": risk,
        "volume": volume_relation(entry.get("path"), workspace_device),
        "footprint_bytes": byte_count(entry.get("footprint_bytes")),
        "reclaimable_bytes": byte_count(entry.get("reclaimable_bytes"))
        if kind == "review"
        else None,
    }


def summarize(report: dict, workspace_device: int | None, share_provider_names: bool) -> dict:
    entries = report["entries"]
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("invalid entries")
    findings = [finding(entry, workspace_device, share_provider_names) for entry in entries]
    findings.sort(
        key=lambda row: (row["volume"] == "workspace", row["footprint_bytes"] or 0),
        reverse=True,
    )
    groups = {kind: [row for row in findings if row["kind"] == kind] for kind in ACTION_KINDS}
    diagnostics = report.get("diagnostics", [])
    skipped = report.get("skipped_paths", [])
    if not isinstance(diagnostics, list) or not isinstance(skipped, list):
        raise ValueError("invalid scan diagnostics")
    return {
        "status": "partial" if diagnostics or skipped or workspace_device is None else "ok",
        "scope": "configured-providers",
        "diagnostic_count": len(diagnostics),
        "skipped_path_count": len(skipped),
        "finding_counts": {kind: len(rows) for kind, rows in groups.items()},
        "unknown_reclaim_estimate_count": sum(
            row["reclaimable_bytes"] is None for row in groups["review"]
        ),
        "findings": [row for rows in groups.values() for row in rows[:FINDINGS_PER_KIND]],
    }


def run_scan(workspace_device: int | None) -> dict:
    try:
        result = subprocess.run(
            ["devdoctor", "scan", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SCAN_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return {"status": "unavailable", "reason": "devdoctor_not_found"}
    except subprocess.TimeoutExpired:
        return {"status": "unavailable", "reason": "scan_timed_out"}
    except OSError:
        return {"status": "unavailable", "reason": "scan_failed"}

    if result.returncode != 0:
        return {"status": "unavailable", "reason": "scan_failed"}
    try:
        report = json.loads(result.stdout)
        if not isinstance(report, dict):
            raise ValueError("invalid report")
        # A YAML override can name providers after private projects or clients.
        # Without it, the provider IDs come from DevDoctor's shipped catalog.
        return summarize(report, workspace_device, not os.environ.get("DEVDOCTOR_PATHS_YAML"))
    except (KeyError, TypeError, ValueError):
        return {"status": "unavailable", "reason": "invalid_scan_report"}


def main() -> None:
    workspace_device, free_bytes = workspace_volume()
    summary = run_scan(workspace_device)
    print(json.dumps({"schema_version": 1, "workspace_free_bytes": free_bytes, **summary}))


if __name__ == "__main__":
    main()
