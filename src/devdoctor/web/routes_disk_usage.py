from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import JSONResponse

from devdoctor.operations import disk_usage as usage
from devdoctor.web import models

router = APIRouter(prefix="/api")


@router.get("/disk-usage", response_model=models.DiskUsageInfo)
def disk_usage() -> JSONResponse:
    return JSONResponse(content=usage())
