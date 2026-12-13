from __future__ import annotations

from devdoctor.config import AppSettings, save_app_settings, update_app_settings
from devdoctor.contracts import AppSettingsInfo, AppSettingsPatch
from devdoctor.storage import FilesystemStorage, SQLiteStorage, StorageBackend, build_storage


def apply_settings(
    current: AppSettings, body: AppSettingsPatch
) -> tuple[AppSettings, StorageBackend]:
    next_settings = update_app_settings(
        current,
        storage_backend=body.storage_backend,
        data_dir=body.data_dir,
        sqlite_path=body.sqlite_path,
    )

    try:
        next_storage = build_storage(next_settings)
        if isinstance(next_storage, SQLiteStorage):
            next_storage.import_filesystem(FilesystemStorage(data_dir=next_settings.data_dir))
    except Exception as exc:
        raise ValueError(
            f"could not initialize {next_settings.storage_backend} storage: {exc}"
        ) from exc
    save_app_settings(next_settings)
    return next_settings, next_storage


def settings_info(settings: AppSettings) -> AppSettingsInfo:
    return AppSettingsInfo(
        storage_backend=settings.storage_backend,
        data_dir=str(settings.data_dir),
        sqlite_path=str(settings.sqlite_path),
        available_backends=["filesystem", "sqlite"],
    )
