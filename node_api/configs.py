"""Actor-specific config access. Discover roots inside the same reservation as each change."""

import asyncio
import errno
import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import ValidationError

import config
from _async_utils import run_blocking, wait_with_deferred_cancellation
from _audit import audit_log
from _file import File_Utils, InsufficientDiskSpaceError
from _security import Access_Control
from apps._app import App
from apps._config_files import AppConfigFileRoot, ConfigAccessError, ConfigChangedError, ConfigFiles
from apps._config_models import (
    ConfigCatalogue, ConfigCreate, ConfigDeleted, ConfigDocument, ConfigRootMode, ConfigSelection, ConfigWrite,
)
from apps._setting_metadata import SettingsConflictError
from apps.factorio import Factorio
from apps.factorio.node_api import FACTORIO_MOD_SETTINGS_ACCESS_LEVEL
from .storage_service import attachment

if TYPE_CHECKING:
    from _manager import App_Manager

log = logging.getLogger(__name__)


@contextmanager
def config_errors() -> Generator[None]:
    try:
        yield
    except ConfigAccessError as error:
        raise HTTPException(403, str(error)) from None
    except FileNotFoundError:
        raise HTTPException(404, "Config file or root is no longer available.") from None
    except (FileExistsError, NotADirectoryError):
        raise HTTPException(409, "The config destination is already occupied.") from None
    except ConfigChangedError as error:
        raise HTTPException(412, str(error)) from None
    except (SettingsConflictError, RuntimeError) as error:
        raise HTTPException(409, str(error)) from None
    except (ValidationError, UnicodeError):
        raise HTTPException(400, "Invalid config data.") from None
    except InsufficientDiskSpaceError:
        raise HTTPException(507, "Insufficient space for config files.") from None
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise HTTPException(507, "Insufficient space for config files.") from None
        if error.errno == errno.ENAMETOOLONG:
            raise HTTPException(400, "Config path is too long.") from None
        log.exception("Config storage failed")
        raise HTTPException(500, "Config storage failed. Check the node log.") from None


class NodeConfigService:
    def __init__(
        self, *, node_name: Callable[[], str], manager: Callable[[], "App_Manager"], acl: Callable[[], Access_Control],
        invalidate: Callable[[App], None], client_pack_lock: Callable[[str], asyncio.Lock],
    ) -> None:
        self._node_name = node_name
        self._manager = manager
        self._acl = acl
        self._invalidate = invalidate
        self._client_pack_lock = client_pack_lock

    def _files(self, app: App, actor: int) -> ConfigFiles:
        files = app.config_files(self._acl().level_of(actor))
        if not files.roots:
            raise HTTPException(404, "This app does not support configs.")
        return files

    async def catalogue(self, app: App, actor: int) -> ConfigCatalogue:
        def discover() -> ConfigCatalogue:
            files = self._files(app, actor)
            roots, entries = files.catalogue()
            if not roots:
                raise ConfigAccessError("Config read access required.")
            return ConfigCatalogue(
                node=self._node_name(), app_name=app.name, app_friendly=app.friendly,
                roots=roots, configs=entries, settings_warning=files.settings_warning,
                can_manage_mod_settings=isinstance(app, Factorio) and files.level >= FACTORIO_MOD_SETTINGS_ACCESS_LEVEL,
            )

        with config_errors():
            return await run_blocking(discover)

    async def read(self, app: App, actor: int, file_id: str) -> ConfigDocument:
        with config_errors():
            return await run_blocking(lambda: self._files(app, actor).read(file_id))

    async def _change[T: ConfigDocument | ConfigDeleted](
        self, app: App, actor: int, event: Literal["config.file_created", "config.file_written", "config.file_deleted"],
        operation: Callable[[ConfigFiles], T],
    ) -> T:
        def commit() -> T:
            with self._manager().instance_maintenance(app), app.reserve_config_files(self._acl().level_of(actor)) as files:
                return operation(files)

        # Names and client pack publication share files with Minecraft mod configs.
        async with self._client_pack_lock(app.name):
            with config_errors():
                task = asyncio.create_task(run_blocking(commit))
                cancelled = await wait_with_deferred_cancellation(task)
                result = task.result()
            try:
                self._invalidate(app)
            except (OSError, ValueError, RuntimeError) as error:
                # A failed instances.json update cannot undo the file operation.
                log.error("Client pack invalidation failed: app=%s error=%s", app.name, type(error).__name__)
                notice = "Check the client pack before publishing. Its status could not be saved."
                if isinstance(result, ConfigDocument):
                    warning = f"{result.warning} {notice}" if result.warning else notice
                    result = result.model_copy(update={"warning": warning})
                else:
                    result = result.model_copy(update={"message": f"{result.message} {notice}"})
            audit_log(
                event, actor_user_id=actor, node_name=self._node_name(), app_name=app.name,
                config_id=result.file.id if isinstance(result, ConfigDocument) else result.id,
            )
            if cancelled:
                raise asyncio.CancelledError
            return result

    async def write(self, app: App, actor: int, edit: ConfigWrite) -> ConfigDocument:
        return await self._change(
            app, actor, "config.file_written", lambda files: files.write(edit.id, edit.content, revision=edit.revision),
        )

    async def create(self, app: App, actor: int, edit: ConfigCreate) -> ConfigDocument:
        return await self._change(
            app, actor, "config.file_created", lambda files: files.create(edit.root_id, edit.relative_path, edit.content),
        )

    async def delete(self, app: App, actor: int, edit: ConfigSelection) -> ConfigDeleted:
        return await self._change(
            app, actor, "config.file_deleted", lambda files: files.delete(edit.id, revision=edit.revision),
        )

    async def download_root(self, app: App, actor: int, root_id: str) -> tuple[ConfigFiles, AppConfigFileRoot]:
        """Reauthorise even resumed downloads before accessing a retained archive."""
        def resolve() -> tuple[ConfigFiles, AppConfigFileRoot]:
            files = self._files(app, actor)
            return files, files.root(root_id)

        with config_errors():
            return await run_blocking(resolve)

    @staticmethod
    async def download(
        app: App, files: ConfigFiles, root: AppConfigFileRoot, relative_path: str | None,
    ) -> Response:
        with config_errors():
            if relative_path is not None or root.mode is ConfigRootMode.FILE:
                relative = root.path.name if relative_path is None else relative_path
                document = await run_blocking(files.read, f"{root.id}/{relative}")
                return Response(
                    content=document.content.encode(config.STR_ENCODE), media_type="application/octet-stream",
                    headers={"Content-Disposition": attachment(document.file.label)},
                )
            paths = await run_blocking(lambda: tuple(path for path, _ in root.files()))
            if not paths:
                raise HTTPException(404, "No downloadable config files in this root.")
            name = "".join(c if c.isalnum() or c in "-_" else "_" for c in app.friendly)
            filename = f"{name.strip('_') or app.name}_{root.id}_configs.zip"
            archive = await File_Utils.compress(
                paths, filename, arc_base=root.path, unique_output=True, follow_links=False,
            )
            return FileResponse(path=archive, filename=filename)
