"""Machine-readable discovery and path-redacted task measurements."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from devdoctor import task_disk as disk
from devdoctor.agent_cli import capabilities

router = APIRouter(prefix="/api")


class ParameterInfo(BaseModel):
    name: str
    flags: list[str]
    required: bool
    repeatable: bool
    is_flag: bool
    type: str
    choices: list[str] | None
    help: str | None


class CommandDescription(BaseModel):
    options: list[str]
    arguments: list[str]
    parameters: list[ParameterInfo]


class Capabilities(BaseModel):
    version: str
    commands: dict[str, CommandDescription | dict[str, CommandDescription]]
    openapi: str


@router.get("/capabilities", response_model=Capabilities)
def describe(request: Request) -> dict[str, object]:
    # The CLI loads the web application for serve. Inspect it only after startup.
    from devdoctor.cli import build_cli  # noqa: PLC0415

    return capabilities(build_cli(request.app.state.shell))


class BaselineRequest(BaseModel):
    workspace: Path
    worktrees: tuple[Path, ...] = ()
    shared_providers: tuple[str, ...] = ()


class BaselineInfo(BaseModel):
    baseline: str


class ComparisonRequest(BaselineInfo):
    workspace: Path


class ChangeInfo(BaseModel):
    area: str
    worktree: int | None
    delta_bytes: int | None


class ChangeGroup(BaseModel):
    known_delta_bytes: int
    unmeasured_items: int
    changes: list[ChangeInfo]
    omitted_changes: int


class ComparisonInfo(BaselineInfo):
    schema_version: int
    before: str
    after: str
    note: str
    included_worktrees: int
    scope_changes: dict[str, int]
    workspace: ChangeGroup
    worktrees: ChangeGroup
    shared_caches: ChangeGroup


@router.post("/task-disk/baseline")
def baseline(body: BaselineRequest, request: Request) -> BaselineInfo:
    if set(body.shared_providers) - set(disk.CACHE_PROVIDERS):
        raise HTTPException(status_code=422, detail="Unknown shared cache provider")
    state = request.app.state
    try:
        name = disk.capture(
            state.shell,
            body.workspace,
            state.app_settings.data_dir,
            body.worktrees,
            body.shared_providers,
        )
    except (disk.TaskDiskError, OSError) as exc:
        raise HTTPException(
            status_code=400, detail="Could not measure workspace or save baseline"
        ) from exc
    return BaselineInfo(baseline=name)


@router.post("/task-disk/compare", response_model=ComparisonInfo)
def compare(body: ComparisonRequest, request: Request) -> dict[str, object]:
    state = request.app.state
    try:
        earlier, after = disk.reread(
            state.shell, body.workspace, state.app_settings.data_dir, body.baseline
        )
    except (disk.TaskDiskError, OSError) as exc:
        raise HTTPException(
            status_code=400, detail="Could not compare workspace to baseline"
        ) from exc
    return disk.summary(body.baseline, earlier, after, disk.compare(earlier.reading, after))
