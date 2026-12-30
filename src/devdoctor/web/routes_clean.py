from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

from devdoctor import coordination, discovery, recovery, registry
from devdoctor.operations import UnknownEntries, scan_selection
from devdoctor.planning import preview_data
from devdoctor.ports import Shell
from devdoctor.providers.git_worktrees import GitWorktreeProvider
from devdoctor.storage.base import StorageBackend
from devdoctor.subprocess_stream import OnChunk, run_argv_streaming
from devdoctor.types import CleanupOpts, Report, ScanFilters, ShellResult
from devdoctor.web import models
from devdoctor.web.cleanup_reviews import CleanupReviews
from devdoctor.web.cleanup_runner import CleanupRunner, journal_io
from devdoctor.web.disk_dashboard_cache import DiskDashboardCache
from devdoctor.web.models import (
    CleanJobCreate,
    CleanupReviewCreate,
    ConfirmAnswer,
    PlanRequest,
    PromptAnswer,
)
from devdoctor.web.runner_registry import JobInProgressError

router = APIRouter(prefix="/api/clean")

# Long enough for `rm -rf` of a large tree or a full `docker system prune`; a
# command still running after this is hung and would hold the job slot for ever.
STEP_TIMEOUT_S = 30 * 60.0
# How long a new job waits for its page to open the event stream before it is
# cancelled: a tab reloaded during the re-scan never comes back for it.
SUBSCRIBE_GRACE_S = 60.0


def _refresh_providers(shell: Shell, names: frozenset[str]) -> dict[str, Any]:
    """Discover affected rows without a full-disk scan, snapshot, or progress feed."""
    report = discovery.scan(
        registry.load_providers(shell),
        ScanFilters(providers=names),
        datetime.now(UTC),
        contain=False,
    )
    # A failed or unavailable provider is different from a successful empty scan.
    refreshed = {
        timing.name
        for timing in report.per_provider
        if timing.entries > 0
        or not any(note.startswith(f"{timing.name}:") for note in report.diagnostics)
    }
    report.entries = [entry for entry in report.entries if entry.provider in refreshed]
    payload = json.loads(report.to_json())
    return {
        "providers": sorted(refreshed),
        "entries": payload["entries"],
        "started_at": payload["started_at"],
    }


def _review_scan(shell: Shell, names: tuple[str, ...]) -> Report | None:
    providers = registry.load_providers(shell)
    if not set(names) <= {provider.name for provider in providers}:
        return None
    return discovery.scan(providers, ScanFilters(providers=frozenset(names)), datetime.now(UTC))


def _review_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _expired_review() -> JSONResponse:
    return _review_error(
        404,
        "review_expired",
        "This review link expired or belongs to a stopped DevDoctor session. Ask for a new link.",
    )


@router.post("/reviews", status_code=201, response_model=models.ReviewToken)
async def create_review(body: CleanupReviewCreate, request: Request) -> Response:
    names = tuple(dict.fromkeys(body.providers))
    report = await asyncio.to_thread(_review_scan, request.app.state.shell, names)
    if report is None:
        return _review_error(400, "unknown_provider", "One or more provider IDs are invalid.")
    reviews: CleanupReviews = request.app.state.cleanup_reviews
    token = reviews.create(names, report, tuple(body.review_ids))
    if token is None:
        return _review_error(
            409, "finding_changed", "Run diagnosis again. The requested findings changed."
        )
    return JSONResponse(
        status_code=201,
        content={"token": token, **({"review_ids": body.review_ids} if body.review_ids else {})},
    )


@router.get("/reviews/{token}", response_model=models.ReviewInfo)
async def get_review(token: str, request: Request) -> Response:
    reviews: CleanupReviews = request.app.state.cleanup_reviews
    review = reviews.get(token)
    if review is None:
        return _expired_review()
    return JSONResponse(
        headers={"Cache-Control": "no-store"},
        content={
            "providers": review.providers,
            "entries": json.loads(review.report.to_json())["entries"],
            "partial": bool(
                review.report.diagnostics
                or review.report.skipped_paths
                or len(review.report.per_provider) != len(review.providers)
            ),
        },
    )


@router.post("/plan", response_model=models.PreviewInfo)
async def plan(body: PlanRequest, request: Request) -> Response:
    """Preview the exact selection as if each eligible entry were accepted. Never executes."""
    try:
        report = await asyncio.to_thread(scan_selection, request.app.state.shell, body.entry_ids)
    except UnknownEntries as exc:
        return _unknown(exc)
    return JSONResponse(
        content={
            **preview_data(report, yes_safe=body.yes_safe, allow_dangerous=body.allow_dangerous),
            "diagnostics": report.diagnostics,
            "skipped_paths": report.skipped_paths,
        }
    )


@router.get(
    "/jobs/{job_id}",
    response_model=models.ActiveJob | models.FinishedJob,
    responses={503: {"model": models.DetailError}},
)
async def status(job_id: str, request: Request) -> Response:
    """Pending decision, running state, or terminal outcome even if storage failed."""
    state = request.app.state
    runner = state.runner_registry.active()
    if runner is not None and runner.id == job_id:
        return JSONResponse({"job_id": job_id, "state": "active", "pending": runner.pending})

    def lookup() -> dict[str, Any] | None:
        if recovery.recover(state.app_settings.data_dir, state.storage) == job_id:
            raise HTTPException(
                status_code=409, detail="Job owned by another process. Check there or poll again."
            )
        found: dict[str, Any] | None = state.storage.find_cleanup(job_id)
        return found

    for recent_id, audit in state.recent_cleanups:
        if recent_id == job_id:
            if audit is None:
                raise HTTPException(status_code=503, detail="Job ended without a usable audit")
            break
    else:
        try:
            audit = await asyncio.to_thread(lookup)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise HTTPException(status_code=503, detail="Cleanup history unavailable") from exc
    if audit is None:
        raise HTTPException(status_code=404, detail="unknown cleanup job")
    return JSONResponse({"job_id": job_id, "state": "finished", "audit": audit})


async def _prepare_job(fd: int, directory: Path, storage: StorageBackend) -> recovery.Job:
    try:
        return await journal_io(lambda: recovery.Job.start(fd, directory, "web", lambda: storage))
    except recovery.InterruptedCleanup as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Cleanup recovery storage unavailable") from exc


def _reserve(admission: ExitStack) -> int:
    try:
        return admission.enter_context(coordination.exclusive())
    except coordination.Busy:
        raise
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Cleanup lock unavailable") from exc


@router.post(
    "/jobs", response_model=models.CleanJobCreated, responses={503: {"model": models.DetailError}}
)
async def start_job(body: CleanJobCreate, request: Request) -> Response:
    registry_obj = request.app.state.runner_registry
    dashboard_cache: DiskDashboardCache = request.app.state.disk_dashboard_cache
    reviews: CleanupReviews = request.app.state.cleanup_reviews
    review = None
    if body.review_token is not None:
        review = reviews.get(body.review_token)
        if review is None:
            return _expired_review()
        if body.allow_dangerous or body.yes_safe or not review.permits(body.entry_ids):
            return _review_error(
                400,
                "invalid_review_selection",
                "Select reviewable entries from this recommendation.",
            )

    async def run_line_with_chunks(argv: tuple[str, ...], on_chunk: OnChunk) -> ShellResult:
        with coordination.command(fd):
            return await run_argv_streaming(argv, on_chunk=on_chunk, timeout=STEP_TIMEOUT_S)

    storage = request.app.state.storage
    directory = request.app.state.app_settings.data_dir

    def invalidate_dashboard() -> None:
        dashboard_cache.invalidate(storage)

    try:
        # Held from before the re-scan until the runner fills the slot, so a second
        # start (a repeated click on execute) is refused at once, not after a re-scan
        # of its own.
        with registry_obj.claim(), ExitStack() as admission:
            fd = _reserve(admission)
            # Off the event loop: there the scan would stall every other request, this
            # job's own event stream included, until it finished.
            report = await asyncio.to_thread(
                scan_selection, request.app.state.shell, body.entry_ids
            )
            if review is not None and not review.matches(report.entries):
                return _review_error(409, "review_changed", "The recommended entries changed.")
            if body.plan_id is not None:
                proposal = preview_data(
                    report, yes_safe=body.yes_safe, allow_dangerous=body.allow_dangerous
                )
                if body.plan_id != proposal["plan_id"]:
                    raise HTTPException(
                        status_code=409, detail="Cleanup plan changed. Preview again."
                    )
            job = await _prepare_job(fd, directory, storage)
            runner = registry_obj.create(
                lambda: CleanupRunner(
                    report=report,
                    id=job.id,
                    job=job,
                    polling=body.transport == "poll",
                    opts=CleanupOpts(
                        execute=True,
                        yes_safe=body.yes_safe,
                        allow_dangerous=body.allow_dangerous,
                        skip_missing_paths=True,
                    ),
                    stream_command=run_line_with_chunks,
                    # Re-check each worktree immediately before removing it (#110).
                    verify=GitWorktreeProvider(request.app.state.shell).verify_removable,
                    storage=storage,
                    invalidate_dashboard=invalidate_dashboard,
                    refresh_providers=lambda names: _refresh_providers(
                        request.app.state.shell, names
                    ),
                )
            )
            lease = admission.pop_all()
    except UnknownEntries as exc:
        return _unknown(exc)
    except (JobInProgressError, coordination.Busy):
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "job_in_progress",
                    "message": "a cleanup is already active",
                }
            },
        )

    async def _cancel_if_unheard() -> None:
        try:
            await asyncio.wait_for(runner.subscribed.wait(), timeout=SUBSCRIBE_GRACE_S)
        except TimeoutError:
            await runner.cancel()

    async def _execute() -> None:
        watchdog = None if runner.polling else asyncio.create_task(_cancel_if_unheard())
        try:
            await runner.run()
        finally:
            if watchdog is not None:
                watchdog.cancel()
            request.app.state.recent_cleanups.appendleft((runner.id, runner.audit))
            if runner.audit is not None:
                job.finish()
            lease.close()
            registry_obj.release(runner)

    runner._task = asyncio.create_task(_execute())
    return JSONResponse(content={"job_id": runner.id})


@router.get(
    "/jobs/{job_id}/events",
    response_class=Response,
    response_model=models.JobEvent,
    responses={
        200: {
            "description": "Server-sent events. Schema describes decoded events.",
            "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/JobEvent"}}},
        }
    },
)
async def events(job_id: str, request: Request) -> EventSourceResponse:
    registry_obj = request.app.state.runner_registry
    runner = registry_obj.active()
    if runner is None or runner.id != job_id:
        raise HTTPException(status_code=404, detail="no active job with that id")

    if runner.polling:
        raise HTTPException(status_code=409, detail="poll this job using its status endpoint")
    if runner.subscribed.is_set():
        raise HTTPException(status_code=409, detail="This job already has an event subscriber.")
    runner.subscribed.set()

    async def _stream() -> Any:
        completed = False
        try:
            while True:
                ev = await runner.events.get()
                yield {"event": ev["event"], "data": json.dumps(ev["data"])}
                if ev["event"] in ("done", "job_error"):
                    completed = True
                    return
        finally:
            # If the client disconnected mid-job, cancel the runner so the
            # registry slot is released and no orphan task keeps it busy.
            if not completed:
                await runner.cancel()

    return EventSourceResponse(_stream(), ping=10, send_timeout=30)


@router.post("/jobs/{job_id}/answer", status_code=204)
async def answer(job_id: str, body: PromptAnswer, request: Request) -> Response:
    registry_obj = request.app.state.runner_registry
    runner = registry_obj.active()
    if runner is None or runner.id != job_id:
        raise HTTPException(status_code=404, detail="no active job with that id")
    if not await runner.answer_prompt(entry_id=body.entry_id, choice=body.choice):
        raise HTTPException(status_code=409, detail="no matching prompt")
    return Response(status_code=204)


@router.post("/jobs/{job_id}/confirm", status_code=204)
async def confirm(job_id: str, body: ConfirmAnswer, request: Request) -> Response:
    registry_obj = request.app.state.runner_registry
    runner = registry_obj.active()
    if runner is None or runner.id != job_id:
        raise HTTPException(status_code=404, detail="no active job with that id")
    if not await runner.answer_confirm(body.confirmed):
        raise HTTPException(status_code=409, detail="no pending confirmation")
    return Response(status_code=204)


@router.post("/jobs/{job_id}/cancel", status_code=204)
async def cancel(job_id: str, request: Request) -> Response:
    registry_obj = request.app.state.runner_registry
    runner = registry_obj.active()
    if runner is None or runner.id != job_id:
        raise HTTPException(status_code=404, detail="no active job with that id")
    await runner.cancel()
    return Response(status_code=204)


def _unknown(exc: UnknownEntries) -> JSONResponse:
    return JSONResponse(
        status_code=400, content={"error": {"code": "unknown_entry", "ids": exc.ids}}
    )
