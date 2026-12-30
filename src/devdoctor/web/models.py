from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from devdoctor.types import ProviderTiming, Risk


class RecipeRequest(BaseModel):
    providers: list[str] | None = None


class RecipeResponse(BaseModel):
    script: str


class CleanupReviewCreate(BaseModel):
    review_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(
        default_factory=list, max_length=12
    )
    providers: list[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]] = Field(
        min_length=1, max_length=6
    )


class PlanRequest(BaseModel):
    # Upper bound guards against a pathological request; a real scan never
    # produces anywhere near this many entries.
    entry_ids: list[str] = Field(min_length=1, max_length=10_000)
    yes_safe: bool = False
    allow_dangerous: bool = False


class CleanJobCreate(PlanRequest):
    transport: Literal["sse", "poll"] = "sse"
    plan_id: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    review_token: str | None = Field(default=None, max_length=32)


class CleanJobCreated(BaseModel):
    job_id: str


class PromptAnswer(BaseModel):
    entry_id: str
    choice: Literal["y", "n", "a", "s", "q"]


class ConfirmAnswer(BaseModel):
    confirmed: bool


class SnapshotCreate(BaseModel):
    note: str | None = None


class SnapshotMeta(BaseModel):
    name: str
    path: str
    scanned_at: str
    hostname: str
    platform: str
    note: str | None
    total_bytes: int
    # Telemetry fields. Optional so v1 snapshot files (no kind/timing data)
    # serve as manual with duration_ms=None and empty per_provider.
    kind: Literal["auto", "manual"] = "manual"
    duration_ms: int | None = None
    entry_count: int | None = None
    per_provider: list[dict[str, object]] | None = None
    total_footprint_bytes: int | None = None
    total_reclaimable_bytes: int | None = None
    total_shared_bytes: int = 0
    unknown_reclaimable_entries: int = 0


class UnclassifiedPathInfo(BaseModel):
    path: str
    bytes: int
    files_only: bool


class DiskCoverageInfo(BaseModel):
    used_bytes: int
    classified_bytes: int
    ratio: float | None
    unclassified: list[UnclassifiedPathInfo]
    skipped: int
    skipped_paths: list[str]


class DiskDashboardEntryInfo(BaseModel):
    id: str
    provider: str
    label: str
    size_bytes: int
    footprint_bytes: int | None = None
    reclaimable_bytes: int | None = None
    shared_bytes: int = 0
    risk: Literal["safe", "reclaimable", "dangerous"]


class DiskDashboardProviderTotalInfo(BaseModel):
    provider: str
    bytes: int
    count: int
    footprint_bytes: int | None = None
    reclaimable_bytes: int | None = None
    shared_bytes: int = 0
    unknown_reclaimable_entries: int | None = None


class DiskDashboardSummaryInfo(BaseModel):
    scanned_at: str
    hostname: str
    platform: str
    total_bytes: int
    entry_count: int
    entries: list[DiskDashboardEntryInfo] = Field(default_factory=list)
    provider_totals: list[DiskDashboardProviderTotalInfo] = Field(default_factory=list)
    total_footprint_bytes: int | None = None
    total_reclaimable_bytes: int | None = None
    total_shared_bytes: int = 0
    unknown_reclaimable_entries: int = 0


class DeleteActionInfo(BaseModel):
    kind: Literal["delete_path"]
    path: str
    recursive: bool


class CommandInfo(BaseModel):
    kind: Literal["command"]
    argv: list[str]


class AdviceInfo(BaseModel):
    kind: Literal["advice"]
    message: str


class PlanRow(BaseModel):
    entry_id: str
    provider: str
    label: str
    path: str | None
    mtime: float | None
    risk: Risk
    estimate_bytes: int | None
    actions: list[DeleteActionInfo | CommandInfo | AdviceInfo]
    covers: list[str]


class SkippedRow(BaseModel):
    entry_id: str
    reason: str


class PlanInfo(BaseModel):
    plan_id: str
    plan: list[PlanRow]
    skipped: list[SkippedRow]
    estimated_reclaimable_bytes: int
    unknown_entries: int
    requires_approval: list[str]


class PreviewInfo(PlanInfo):
    diagnostics: list[str]
    skipped_paths: list[str]


class ConfirmationInfo(PlanInfo):
    summary: str


class EntryInfo(BaseModel):
    id: str
    provider: str
    label: str
    path: str | None
    size_bytes: int
    footprint_bytes: int | None
    reclaimable_bytes: int | None
    shared_bytes: int
    apparent_bytes: int | None
    usage_explicit: bool
    mtime: float | None
    risk: Risk
    recipe: list[str]
    actions: list[DeleteActionInfo | CommandInfo | AdviceInfo]
    uid: int | None
    gid: int | None
    mode: int | None
    owner: str | None
    group: str | None
    perms: str | None
    covers: list[str]


class CoverageSummary(BaseModel):
    used_bytes: int
    classified_bytes: int
    ratio: float | None
    unclassified: list[UnclassifiedPathInfo] | None
    skipped: int
    skipped_paths: list[str]


class ReportInfo(BaseModel):
    schema_version: int
    kind: Literal["auto", "manual"]
    scanned_at: str
    started_at: str | None
    duration_ms: int | None
    hostname: str
    platform: str
    note: str | None
    total_bytes: int
    total_footprint_bytes: int
    total_reclaimable_bytes: int
    total_shared_bytes: int
    unknown_reclaimable_entries: int
    entry_count: int
    per_provider: list[ProviderTiming]
    entries: list[EntryInfo] | None
    skipped_paths: list[str]
    diagnostics: list[str]
    coverage: CoverageSummary | None


class ReviewToken(BaseModel):
    review_ids: list[str] = Field(default_factory=list)
    token: str


class ReviewInfo(BaseModel):
    providers: list[str]
    entries: list[EntryInfo]
    partial: bool


class PromptInfo(BaseModel):
    entry_id: str
    label: str
    risk: Risk
    size_bytes: int
    footprint_bytes: int | None
    reclaimable_bytes: int | None
    shared_bytes: int
    recipe: list[str]


class PromptEvent(BaseModel):
    event: Literal["prompt"]
    data: PromptInfo


class ConfirmationEvent(BaseModel):
    event: Literal["awaiting_confirm"]
    data: ConfirmationInfo


class ResultInfo(BaseModel):
    entry_id: str
    status: Literal["ok", "skipped", "error", "dry_run"]
    freed_bytes: int
    message: str | None
    bytes_verified: bool
    estimate_unknown: bool


class RefreshInfo(BaseModel):
    providers: list[str]
    entries: list[EntryInfo]
    started_at: str | None
    removed_paths: list[str]


class DoneInfo(BaseModel):
    persisted: bool = True
    results: list[ResultInfo]
    estimated_reclaimed_bytes: int
    bytes_verified: bool
    free_before_bytes: int | None
    free_after_bytes: int | None
    free_space_lagged: bool
    cancelled: bool = False
    provider_refresh: RefreshInfo | None = None


class StartInfo(BaseModel):
    entry_id: str
    cmd: str


class ProgressInfo(BaseModel):
    entry_id: str
    stream: str
    chunk: str


class JobErrorInfo(BaseModel):
    code: str
    message: str
    provider_refresh: RefreshInfo | None = None


class StartEvent(BaseModel):
    event: Literal["execute_start"]
    data: StartInfo


class ProgressEvent(BaseModel):
    event: Literal["execute_progress"]
    data: ProgressInfo


class ResultEvent(BaseModel):
    event: Literal["execute_result"]
    data: ResultInfo


class DoneEvent(BaseModel):
    event: Literal["done"]
    data: DoneInfo


class ErrorEvent(BaseModel):
    event: Literal["job_error"]
    data: JobErrorInfo


class JobEvent(
    RootModel[
        Annotated[
            PromptEvent
            | ConfirmationEvent
            | StartEvent
            | ProgressEvent
            | ResultEvent
            | DoneEvent
            | ErrorEvent,
            Field(discriminator="event"),
        ]
    ]
):
    """Event name paired with the decoded JSON data from a cleanup stream."""


class AuditRow(BaseModel):
    entry_id: str
    provider: str | None
    label: str | None
    path: str | None


class AuditPlan(AuditRow):
    estimate_bytes: int | None
    risk: Risk
    actions: list[str]


class AuditResult(AuditRow):
    status: str
    freed_bytes: int
    message: str | None
    bytes_verified: bool


class AuditInfo(BaseModel):
    persisted: bool = True
    schema_version: int = 1
    type: Literal["cleanup"]
    at: str
    outcome: str
    source: Literal["cli", "web"]
    job_id: str | None
    plan: list[AuditPlan]
    results: list[AuditResult]
    total_freed_bytes: int
    total_estimated_reclaimed_bytes: int
    bytes_verified: bool
    free_before_bytes: int | None
    free_after_bytes: int | None
    error: str | None = None


class ActiveJob(BaseModel):
    job_id: str
    state: Literal["active"]
    pending: PromptEvent | ConfirmationEvent | None


class FinishedJob(BaseModel):
    job_id: str
    state: Literal["finished"]
    audit: AuditInfo


class HistoryEvent(BaseModel, extra="allow"):
    """Older audit records and snapshot or memory activity."""

    type: str
    at: str


class HistoryInfo(BaseModel):
    events: list[AuditInfo | HistoryEvent]


class DiskUsageInfo(BaseModel):
    mount: str
    total_bytes: int
    used_bytes: int
    free_bytes: int


class ErrorInfo(BaseModel):
    code: str
    message: str | None = None
    ids: list[str] | None = None


class APIError(BaseModel):
    error: ErrorInfo


class DetailError(BaseModel):
    detail: str | list[dict[str, object]]


class HealthInfo(BaseModel):
    ok: bool
    app: str
    version: str
