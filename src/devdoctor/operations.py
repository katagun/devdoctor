"""Local disk operations shared by Click and FastAPI."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from typing import Literal

from devdoctor import discovery, registry
from devdoctor.contracts import ProviderInfo
from devdoctor.ports import Shell
from devdoctor.providers.base import PathProvider, Provider
from devdoctor.storage.base import StorageBackend
from devdoctor.types import Entry, Report, ScanFilters


class UnknownEntries(ValueError):
    def __init__(self, ids: list[str]) -> None:
        super().__init__("Unknown or missing entries: " + ", ".join(ids))
        self.ids = ids


def sort_by_age(report: Report) -> list[Entry]:
    return sorted(report.entries, key=lambda e: (e.mtime is None, e.mtime or 0.0))


def disk_usage() -> dict[str, int | str]:
    usage = shutil.disk_usage("/")
    return {
        "mount": "/",
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def provider_info(providers_list: list[Provider]) -> list[ProviderInfo]:
    out: list[ProviderInfo] = []
    for p in providers_list:
        if isinstance(p, PathProvider):
            kind: Literal["class", "yaml"] = "yaml"
            details = None
            raw_paths = list(p.raw_paths)
            resolved_paths = [str(rp) for rp in p.resolve_paths()]
            recipe_template = list(p.recipe_template)
        else:
            kind = "class"
            details = p.details
            raw_paths = None
            resolved_paths = None
            recipe_template = None
        info = ProviderInfo(
            id=p.provider_id,
            name=p.name,
            family=p.family,
            description=p.description,
            risk=p.risk.value,
            platforms=list(p.platforms),
            available=p.available(),
            required_binary=p.required_binary,
            kind=kind,
            origin="manifest" if kind == "yaml" else "builtin",
            details=details,
            raw_paths=raw_paths,
            resolved_paths=resolved_paths,
            recipe_template=recipe_template,
        )
        out.append(info)
    return out


def _owning_providers(entry_ids: list[str], providers: list[Provider]) -> frozenset[str] | None:
    """The providers named by the ``"{provider}:{id}"`` prefix of every selected id.

    ``None`` when any id has no such prefix. That only affects whether
    ``coverage.summarise`` runs on the scan (a filtered scan skips it); every provider
    still gets only its share of ``entry_ids``, and an unattributable id has no share
    anywhere, so it is reported unknown without any provider running.
    """
    names = {provider.name for provider in providers}
    owners: set[str] = set()
    for entry_id in entry_ids:
        owner = next((name for name in names if entry_id.startswith(f"{name}:")), None)
        if owner is None:
            return None
        owners.add(owner)
    return frozenset(owners) if owners else None


def scan_selection(shell: Shell, entry_ids: list[str]) -> Report:
    """The current state of the selected entries.

    Each owning provider finds its candidates fresh and measures only the selected
    ones (``discover_selected``). Still blocking, so the route runs it on a worker
    thread.
    """
    providers_list = registry.load_providers(shell)
    # Uncontained: this scan establishes current state for the selection, so every id
    # a filtered view could have shown still exists (spec §6.4).
    #
    # Only the providers that own a selected id are re-run (#92). Coverers and the
    # entries they cover share a provider, and execute-time worktree containment
    # only ever looks at selected entries, so nothing outside those providers can
    # affect the job.
    filters = ScanFilters(providers=_owning_providers(entry_ids, providers_list))
    report = discovery.scan(
        providers_list,
        filters,
        datetime.now(UTC),
        contain=False,
        selection=frozenset(entry_ids),
    )
    selected = set(entry_ids)
    report.entries = [entry for entry in report.entries if entry.id in selected]
    known = {entry.id for entry in report.entries}
    unknown = [eid for eid in entry_ids if eid not in known]
    if unknown:
        raise UnknownEntries(unknown)
    return report


def timeline(storage: StorageBackend, limit: int) -> dict[str, list[dict[str, object]]]:
    events: list[dict[str, object]] = []
    for ev in storage.read_audit_events(limit=limit):
        events.append(ev)

    for meta in storage.list_disk_snapshots(limit=None, kind=None):
        events.append(
            {
                "type": "snapshot",
                "at": meta.scanned_at,
                "name": meta.name,
                "total_bytes": meta.total_bytes,
                "entry_count": meta.entry_count or 0,
                "note": meta.note,
            }
        )

    # Sort newest-first; events without `at` sink to the bottom.
    events.sort(key=lambda e: str(e.get("at", "")), reverse=True)
    return {"events": events[:limit]}
