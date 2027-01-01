from __future__ import annotations

from fastapi import APIRouter, Query, Request

from devdoctor.contracts import (
    MemoryActionExecuteRequest,
    MemoryActionExecuteResultInfo,
    MemoryHistoryInfo,
    MemoryPlanInfo,
    MemoryPlanRequest,
    MemoryProviderInfo,
    MemoryReportInfo,
    MemorySnapshotCreate,
    MemorySnapshotDiffInfo,
    MemorySnapshotInfo,
    MemorySnapshotMetaInfo,
    MemorySourceInfo,
    MemoryWorkloadInfo,
)
from devdoctor.memory import service
from devdoctor.web.models import DetailError

router = APIRouter(prefix="/api")


def _context(request: Request) -> service.MemoryContext:
    return service.MemoryContext(request.app.state.shell, request.app.state.storage)


@router.get("/memory", response_model=MemoryReportInfo)
def memory(
    request: Request,
    record: bool = Query(default=True),
    record_min_interval_ms: int | None = Query(default=10_000, ge=0),
    provider: str | None = Query(default=None),
) -> MemoryReportInfo:
    return service.memory(_context(request), record, record_min_interval_ms, provider)


@router.get("/memory/history", response_model=MemoryHistoryInfo)
def memory_history(
    request: Request,
    limit: int = Query(default=200, ge=1, le=2_000),
) -> MemoryHistoryInfo:
    return service.memory_history(_context(request), limit)


@router.get("/memory/snapshots", response_model=list[MemorySnapshotMetaInfo])
def list_memory_snapshots(
    request: Request,
    limit: int | None = Query(default=None, ge=1, le=1_000),
) -> list[MemorySnapshotMetaInfo]:
    return service.list_memory_snapshots(_context(request), limit)


@router.post("/memory/snapshots", response_model=MemorySnapshotMetaInfo)
def create_memory_snapshot(
    body: MemorySnapshotCreate,
    request: Request,
    provider: str | None = Query(default=None),
) -> MemorySnapshotMetaInfo:
    return service.create_memory_snapshot(body, _context(request), provider)


@router.get("/memory/snapshots/diff", response_model=MemorySnapshotDiffInfo)
def diff_memory_snapshots(from_: str, to_: str, request: Request) -> MemorySnapshotDiffInfo:
    return service.diff_memory_snapshots(from_, to_, _context(request))


@router.get("/memory/snapshots/{name}", response_model=MemorySnapshotInfo)
def get_memory_snapshot(name: str, request: Request) -> MemorySnapshotInfo:
    return service.get_memory_snapshot(name, _context(request))


@router.get("/memory/sources", response_model=list[MemorySourceInfo])
def memory_sources(request: Request) -> list[MemorySourceInfo]:
    return service.memory_sources(_context(request))


@router.get("/memory/providers", response_model=list[MemoryProviderInfo])
def memory_providers(request: Request) -> list[MemoryProviderInfo]:
    return service.memory_providers(_context(request))


@router.get("/memory/workloads", response_model=list[MemoryWorkloadInfo])
def memory_workloads() -> list[MemoryWorkloadInfo]:
    return service.memory_workloads()


@router.post("/memory/plan", response_model=MemoryPlanInfo, responses={503: {"model": DetailError}})
def memory_plan(body: MemoryPlanRequest, request: Request) -> MemoryPlanInfo:
    return service.memory_plan(body, _context(request))


@router.post("/memory/actions", response_model=MemoryActionExecuteResultInfo)
def memory_action(
    body: MemoryActionExecuteRequest,
    request: Request,
) -> MemoryActionExecuteResultInfo:
    return service.memory_action(body, _context(request))
