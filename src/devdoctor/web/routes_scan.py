from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

from devdoctor import cleanup as cleanup_mod
from devdoctor import coordination, coverage, discovery, duplicates, history, registry
from devdoctor.contracts import ProviderInfo
from devdoctor.operations import provider_info, sort_by_age
from devdoctor.storage.base import StorageBackend
from devdoctor.types import Report, Risk, ScanFilters, SnapshotKind
from devdoctor.units import parse_duration
from devdoctor.web import models
from devdoctor.web.disk_dashboard_cache import DiskDashboardCache
from devdoctor.web.models import DiskCoverageInfo, RecipeRequest, RecipeResponse
from devdoctor.web.scan_coalescer import ScanCoalescer
from devdoctor.web.scan_progress import ScanProgressHub, ScanProgressSnapshot

router = APIRouter(prefix="/api")

logger = logging.getLogger(__name__)


_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGT]?)$", re.IGNORECASE)
_SIZE_MULT = {"": 1, "K": 1_000, "M": 1_000_000, "G": 1_000_000_000, "T": 1_000_000_000_000}
_PROGRESS_POLL_S = 0.2


def _parse_size(s: str) -> int:
    m = _SIZE_RE.match(s)
    if not m:
        raise HTTPException(status_code=422, detail=f"invalid size {s!r}")
    return int(float(m.group(1)) * _SIZE_MULT[m.group(2).upper()])


def _parse_risks(csv: str | None) -> frozenset[Risk] | None:
    if not csv:
        return None
    try:
        return frozenset(Risk(v.strip()) for v in csv.split(",") if v.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


Generation = tuple[int, bytes | None]


@dataclasses.dataclass
class _SharedScan:
    report: Report
    dashboard_saved: bool = False
    snapshot_saved: bool = False


def _scan_providers(request: Request, filters: ScanFilters, generation: Generation) -> Report:
    """Share discovery between scan and coverage requests on the same side of cleanup."""
    coalescer: ScanCoalescer[Report] = request.app.state.scan_coalescer

    def discover() -> Report:
        return discovery.scan(
            registry.load_providers(request.app.state.shell),
            filters,
            datetime.now(UTC),
            on_progress=request.app.state.scan_progress.observer(),
        )

    return coalescer.run(("providers", filters, generation), discover)


@router.get("/scan", response_model=models.ReportInfo)
@router.get("/disk/scan", response_model=models.ReportInfo)
def scan(
    request: Request,
    min_size: str | None = Query(default=None),
    risk: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    older_than: str | None = None,
    sort: Literal["size", "age"] = "size",
    snapshot: bool = Query(default=False),
    snapshot_min_interval_ms: int | None = Query(default=None, ge=0),
) -> JSONResponse:
    try:
        cutoff = (
            None
            if older_than is None
            else datetime.now(UTC).timestamp() - parse_duration(older_than)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    filters = ScanFilters(
        modified_before=cutoff,
        min_size_bytes=_parse_size(min_size) if min_size else 0,
        risks=_parse_risks(risk),
        providers=frozenset(provider.split(",")) if provider else None,
    )
    storage: StorageBackend = request.app.state.storage
    dashboard_cache: DiskDashboardCache = request.app.state.disk_dashboard_cache
    coalescer: ScanCoalescer[_SharedScan] = request.app.state.scan_coalescer
    generation = (dashboard_cache.generation(), coordination.generation())
    # Share discovery, never the first caller's snapshot preference. The flags
    # belong to this one flight and are updated under the publication lock.
    shared = coalescer.run(
        ("scan", filters, generation, id(storage)),
        lambda: _SharedScan(_scan_providers(request, filters, generation)),
    )
    report = shared.report
    if filters.is_unfiltered:
        _publish(shared, storage, dashboard_cache, generation, snapshot, snapshot_min_interval_ms)
    if sort == "age":
        # A coalesced report can still be in use by a size-sorted client.
        report = dataclasses.replace(report, entries=sort_by_age(report))
    return JSONResponse(content=_report_to_dict(report))


@router.get("/disk/duplicates")
def disk_duplicates(request: Request, min_size: str | None = None) -> duplicates.DuplicateReport:
    """Read-only, explicitly requested search. Keep paths out of scan history."""
    coalescer: ScanCoalescer[duplicates.DuplicateReport] = request.app.state.scan_coalescer
    if min_size is None:
        return coalescer.run("disk-duplicates", lambda: duplicates.find_duplicates(Path.home()))
    minimum = _parse_size(min_size)
    if minimum < 1:
        raise HTTPException(status_code=422, detail="use a positive size")
    return coalescer.run(
        ("disk-duplicates", minimum), lambda: duplicates.find_duplicates(Path.home(), minimum)
    )


@router.get("/disk/coverage")
def disk_coverage(request: Request) -> DiskCoverageInfo | None:
    """Measure home directories outside provider coverage without saving scan state."""
    coalescer: ScanCoalescer[DiskCoverageInfo | None] = request.app.state.scan_coalescer

    generation = (request.app.state.disk_dashboard_cache.generation(), coordination.generation())

    def measure() -> DiskCoverageInfo | None:
        report = _scan_providers(request, ScanFilters(), generation)
        if report.coverage is None:
            return None
        detailed = coverage.detail(report.coverage, report.entries, Path.home())
        return DiskCoverageInfo.model_validate(detailed.to_dict())

    return coalescer.run(("disk-coverage", generation), measure)


@router.get(
    "/scan/progress",
    response_class=Response,
    response_model=ScanProgressSnapshot,
    responses={
        200: {
            "description": "Server-sent events. Schema describes decoded events.",
            "content": {
                "text/event-stream": {
                    "schema": {"$ref": "#/components/schemas/ScanProgressSnapshot"}
                }
            },
        }
    },
)
async def scan_progress(request: Request) -> EventSourceResponse:
    """Stream the running scan's progress as `progress` events (spec §5).

    Sends the current snapshot at once, then a new one whenever the hub's
    version changes. Ends only after a transition into `done` it observed
    itself: an initial `done` or `idle` snapshot keeps the stream open because
    the client's own scan may not have reached the server yet.
    """
    hub: ScanProgressHub = request.app.state.scan_progress

    async def _stream() -> AsyncIterator[dict[str, str]]:
        version, snapshot = hub.current()
        yield {"event": "progress", "data": json.dumps(snapshot.to_json())}
        while True:
            await asyncio.sleep(_PROGRESS_POLL_S)
            new_version, new_snapshot = hub.current()
            if new_version == version:
                continue
            version, previous, snapshot = new_version, snapshot, new_snapshot
            yield {"event": "progress", "data": json.dumps(snapshot.to_json())}
            if previous.status != "done" and snapshot.status == "done":
                return

    return EventSourceResponse(_stream(), ping=10)


def _publish(
    shared: _SharedScan,
    storage: StorageBackend,
    cache: DiskDashboardCache,
    generation: Generation,
    snapshot: bool,
    interval: int | None,
) -> None:
    local, epoch = generation
    try:
        with cache.writing(local) as current, coordination.publishing(epoch) as valid:
            if not current or not valid:
                return
            if not shared.dashboard_saved:
                try:
                    storage.write_disk_dashboard_summary(shared.report)
                    shared.dashboard_saved = True
                except (OSError, sqlite3.Error) as exc:
                    logger.warning("scan: failed to write dashboard summary: %s", exc)
            if (
                snapshot
                and not shared.snapshot_saved
                and _should_write_auto_snapshot(storage, interval)
            ):
                storage.write_disk_snapshot(
                    dataclasses.replace(shared.report, kind=SnapshotKind.AUTO)
                )
                shared.snapshot_saved = True
                storage.prune_auto_disk_snapshots(keep=history.AUTO_SNAPSHOT_RETENTION)
    except (OSError, sqlite3.Error) as exc:
        # Optional persistence must never cost the caller the live report.
        logger.warning("scan: could not store scan: %s", exc)


def _should_write_auto_snapshot(
    storage: StorageBackend,
    min_interval_ms: int | None,
) -> bool:
    """Honour the client's cadence by skipping auto-snapshot writes that
    fall inside `min_interval_ms` of the most recent auto-snapshot.

    Without this, every filter-chip change on the Scan page writes a fresh
    auto-snapshot — the cadence's TanStack staleTime only blocks time-based
    refetches, not new query keys. Returns True when the directory has no
    prior auto-snapshot, when no rate-limit was requested (None or 0), or
    when the most recent auto-snapshot is older than the requested window.
    """
    if min_interval_ms is None or min_interval_ms <= 0:
        return True
    autos = storage.list_disk_snapshots(limit=1, kind=SnapshotKind.AUTO)
    if not autos:
        return True
    try:
        last_seen = datetime.fromisoformat(autos[0].scanned_at).timestamp()
    except ValueError:
        return True
    age_ms = (datetime.now(UTC).timestamp() - last_seen) * 1000
    return age_ms >= min_interval_ms


@router.get("/providers")
def providers(request: Request) -> list[ProviderInfo]:
    providers_list = registry.load_providers(request.app.state.shell)
    return provider_info(providers_list)


@router.post("/recipe", response_model=RecipeResponse)
def recipe(request: Request, body: RecipeRequest) -> RecipeResponse:
    filters = ScanFilters(providers=frozenset(body.providers) if body.providers else None)
    providers_list = registry.load_providers(request.app.state.shell)
    report = discovery.scan(providers_list, filters, datetime.now(UTC))
    return RecipeResponse(script=cleanup_mod.build_script(report))


def _report_to_dict(report: Report) -> dict[str, object]:
    data: dict[str, object] = json.loads(report.to_json())
    return data
