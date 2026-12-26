from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from logging import Logger
from os import stat_result
from pathlib import Path
from typing import Final

from fastapi import UploadFile
from fastapi.responses import FileResponse

from _file import has_linked_component
from _security import Power_Level
from _utils import Utilities
from apps._app import App
from apps._config_models import NodeFactorioModSettings
from apps._setting_metadata import SettingsConflictError
from apps.factorio import factorio_mod_settings_path
from node_api.upload import persist_upload_to_temp, validated_upload_filename

_FACTORIO_SCOPE: Final[str] = "factorio"
FACTORIO_MOD_SETTINGS_ACCESS_LEVEL = Power_Level.sudo


def _mod_settings_target(app: App) -> Path:
    target = factorio_mod_settings_path(app.directory)
    if has_linked_component(app.directory.absolute(), target):
        raise ValueError("Factorio mod settings cannot contain links.")
    if target.exists() and not target.is_file():
        raise ValueError("Factorio mod settings path is not a file.")
    return target


def build_factorio_mod_settings_state(*, app: App, node_name: str) -> NodeFactorioModSettings:
    pointer = _mod_settings_target(app)
    if not pointer.exists():
        return NodeFactorioModSettings(
            app_name=app.name,
            app_friendly=app.friendly,
            node=node_name,
            file_exists=False,
        )
    stat: stat_result = pointer.stat()
    return NodeFactorioModSettings(
        app_name=app.name,
        app_friendly=app.friendly,
        node=node_name,
        file_exists=True,
        size_bytes=stat.st_size,
        size_text=Utilities.humanise_bytes(stat.st_size),
        modified_at=datetime.fromtimestamp(stat.st_mtime).isoformat(sep=" ", timespec="seconds"),
    )


def build_factorio_mod_settings_download_response(*, app: App) -> FileResponse:
    pointer = _mod_settings_target(app)
    if not pointer.exists():
        raise FileNotFoundError("Factorio mod settings file does not exist.")
    return FileResponse(
        path=pointer,
        filename=pointer.name,
        media_type="application/octet-stream",
    )


class FactorioNodeApiService:
    """Owns Factorio-specific node API mod-settings operations."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        invalidate_app_state: Callable[[str], None],
        http_exception: Callable[[int, str], Exception],
        traffic_log: Logger,
    ) -> None:
        self._node_name = node_name
        self._invalidate_app_state = invalidate_app_state
        self._http_exception = http_exception
        self._traffic_log = traffic_log

    def mod_settings_state(self, *, app: App) -> NodeFactorioModSettings:
        self._require_factorio_mod_settings_app(app)
        try:
            return build_factorio_mod_settings_state(app=app, node_name=self._node_name())
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp

    def mod_settings_download_response(self, *, app: App) -> FileResponse:
        self._require_factorio_mod_settings_app(app)
        try:
            return build_factorio_mod_settings_download_response(app=app)
        except FileNotFoundError as xcp:
            raise self._http_exception(404, str(xcp)) from xcp
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp

    async def upload_mod_settings(
        self,
        *,
        app: App,
        upload: UploadFile,
        upload_name: str,
    ) -> NodeFactorioModSettings:
        self._require_factorio_mod_settings_app(app)
        try:
            target = _mod_settings_target(app)
            if validated_upload_filename(upload_name, kind="Factorio mod settings") != target.name:
                raise ValueError(f"Factorio mod settings upload must be named {target.name}.")
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = await persist_upload_to_temp(upload, directory=target.parent)
        except ValueError as error:
            raise self._http_exception(400, str(error)) from error
        try:
            return self._commit_mod_settings(app, staged)
        finally:
            staged.unlink(missing_ok=True)

    def delete_mod_settings(self, *, app: App) -> NodeFactorioModSettings:
        self._require_factorio_mod_settings_app(app)
        return self._commit_mod_settings(app, None)

    def _commit_mod_settings(self, app: App, staged: Path | None) -> NodeFactorioModSettings:
        try:
            with app.reserve_save_settings():
                target = _mod_settings_target(app)
                if staged is None:
                    target.unlink(missing_ok=True)
                else:
                    staged.replace(target)
        except (SettingsConflictError, RuntimeError) as error:
            raise self._http_exception(409, str(error)) from error
        except ValueError as error:
            raise self._http_exception(400, str(error)) from error
        self._traffic_log.info(
            "Node API %s Factorio mod settings: node=%s app=%s",
            "deleted" if staged is None else "uploaded", self._node_name(), app.name,
        )
        self._invalidate_app_state(app.name)
        return self.mod_settings_state(app=app)

    def _require_factorio_mod_settings_app(self, app: App) -> None:
        if app.scope != _FACTORIO_SCOPE:
            raise self._http_exception(400, f"{app.friendly} does not support Factorio mod settings.")
