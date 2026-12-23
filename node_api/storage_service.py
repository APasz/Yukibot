"""App-agnostic save storage operations for the node API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from fastapi.responses import FileResponse, Response

from _async_utils import run_blocking_owned, run_on_loop
from _file import File_Utils
from _utils import Utilities
from apps._app import App
from apps._save_files import AppSaveEntry, AppSaveEntryKind, SaveApiUnavailable
from apps._save_models import SaveFormat
from .files import (
    NodeSaveEntry,
    NodeSaveList,
    NodeSaveRootEntry,
)


def attachment(filename: str) -> str:
    encoded = quote(filename, safe="")
    return f"attachment; filename*=UTF-8''{encoded}" if encoded != filename else f'attachment; filename="{filename}"'


class RuntimeHttpExceptionFactory(Protocol):
    """Translate app runtime failures to an HTTP-compatible exception."""

    def __call__(self, *, app: App, action: str, error: RuntimeError) -> Exception: ...


class NodeStorageService:
    """Owns app-agnostic save storage operations."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        http_exception: Callable[[int, str], Exception],
        runtime_http_exception: RuntimeHttpExceptionFactory,
        traffic_log: logging.Logger,
        runtime_loop: Callable[[], asyncio.AbstractEventLoop | None] = lambda: None,
    ) -> None:
        self._runtime_loop = runtime_loop
        self._node_name = node_name
        self._http_exception = http_exception
        self._runtime_http_exception = runtime_http_exception
        self._traffic_log = traffic_log

    async def build_save_list(self, app: App) -> NodeSaveList:
        loop = self._runtime_loop() if app.save_policy and app.save_policy.format is SaveFormat.LIVE else None
        saves = await run_on_loop(loop, app.list_save_files_async)
        self._traffic_log.info(
            "Node API built save list: node=%s app=%s saves=%s",
            self._node_name(),
            app.name,
            len(saves),
        )
        return replace(
            await run_blocking_owned(self.build_empty_save_list, app),
            saves=tuple(self._save_entry(save) for save in saves),
        )

    def build_empty_save_list(self, app: App) -> NodeSaveList:
        return NodeSaveList(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            roots=tuple(
                NodeSaveRootEntry(id=root.id, label=root.label)
                for root in app.save_file_roots
            ),
            saves=(),
        )

    async def build_save_download_response(self, *, app: App, save_id: str, portable: bool = True) -> Response:
        try:
            if archive := await app.download_save_archive(save_id, portable=portable):
                filename, archive_path = archive
                if not archive_path.is_file():
                    raise FileNotFoundError("The save archive is unavailable.")
                return FileResponse(path=archive_path, filename=filename)
            if app.save_policy and app.save_policy.format is SaveFormat.LIVE:
                live = await run_on_loop(self._runtime_loop(), lambda: app.download_save_content(save_id))
                if live is None:
                    raise SaveApiUnavailable("The live save API returned no content.")
                filename, content = live
                return Response(
                    content=content, media_type="application/octet-stream",
                    headers={"Content-Disposition": attachment(filename)},
                )
            source = await run_blocking_owned(app.resolve_save_file, save_id)
            if source.is_file(follow_symlinks=False):
                return FileResponse(path=source, filename=source.name)
            if not source.is_dir(follow_symlinks=False):
                raise FileNotFoundError("The selected save is unavailable.")
            filename = self._save_archive_name(app=app, save_path=source)
            archive_path = await File_Utils.compress(
                source, filename, arc_base=source.parent, unique_output=True, follow_links=False,
            )
            return FileResponse(path=archive_path, filename=filename)
        except FileNotFoundError as error:
            raise self._http_exception(404, "The selected save is unavailable.") from error
        except ValueError as error:
            raise self._http_exception(400, str(error)) from error
        except SaveApiUnavailable as error:
            raise self._http_exception(503, str(error)) from error
        except RuntimeError as error:
            raise self._runtime_http_exception(app=app, action="Save download", error=error) from error

    @staticmethod
    def _save_entry(save_file: AppSaveEntry) -> NodeSaveEntry:
        size_bytes = save_file.size_bytes
        size_text = (
            "Directory"
            if save_file.kind is AppSaveEntryKind.DIRECTORY
            else Utilities.humanise_bytes(size_bytes)
        )
        return NodeSaveEntry(
            id=save_file.id,
            label=save_file.label,
            relative_path=save_file.relative_path,
            root_id=save_file.root_id,
            root_label=save_file.root_label,
            kind=save_file.kind.value,
            size_bytes=size_bytes,
            size_text=size_text,
            modified_at=save_file.modified_at.isoformat(sep=" ", timespec="seconds"),
        )

    @staticmethod
    def _save_archive_name(*, app: App, save_path: Path) -> str:
        app_name = "".join(
            character if character.isalnum() or character in {"-", "_"} else "_"
            for character in app.friendly.strip()
        )
        save_name = "".join(
            character if character.isalnum() or character in {"-", "_", "."} else "_"
            for character in save_path.name.strip()
        )
        base_app_name = app_name.strip("_") or app.name
        base_save_name = save_name.strip("_") or save_path.name
        return f"{base_app_name}_{base_save_name}.zip"
