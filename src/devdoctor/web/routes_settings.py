from fastapi import APIRouter, HTTPException, Request

from devdoctor.contracts import AppSettingsInfo, AppSettingsPatch
from devdoctor.settings import apply_settings, settings_info

router = APIRouter(prefix="/api")


@router.get("/settings", response_model=AppSettingsInfo)
def get_settings(request: Request) -> AppSettingsInfo:
    return settings_info(request.app.state.app_settings)


@router.patch("/settings", response_model=AppSettingsInfo)
def patch_settings(body: AppSettingsPatch, request: Request) -> AppSettingsInfo:
    state = request.app.state
    try:
        state.app_settings, state.storage = apply_settings(state.app_settings, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return settings_info(state.app_settings)
