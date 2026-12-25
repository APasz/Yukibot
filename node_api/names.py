"""Native name pools, saved archive snapshots and client-pack change tracking."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Response

from _async_utils import run_blocking, run_blocking_owned
from _audit import audit_log
from _security import Access_Control
from apps._app import App
from apps._name_files import build_name_list_archive, load_name_groups, save_name_group
from apps._names import NameGroup, NameGroupEntry, NodeNameGroupUpdate, name_list_archive_filename
from .configs import config_errors
from .mod import require_mod_permission
from .storage_service import attachment

if TYPE_CHECKING:
    from _manager import App_Manager

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NodeNameService:
    node_name: Callable[[], str]
    manager: Callable[[], "App_Manager"]
    acl: Callable[[], Access_Control]
    client_pack_lock: Callable[[str], asyncio.Lock]
    invalidate: Callable[[App], None]

    async def groups(self, app: App) -> tuple[NameGroupEntry, ...] | None:
        with config_errors():
            return await run_blocking(load_name_groups, app)

    async def download(self, app: App) -> Response:
        with config_errors():
            content = await run_blocking(build_name_list_archive, app)
        filename = name_list_archive_filename(app.name)
        return Response(
            content=content, media_type="application/zip",
            headers={"Content-Disposition": attachment(filename), "Cache-Control": "no-store"},
        )

    async def save(
        self, *, app: App, group_id: str, update: NodeNameGroupUpdate, actor_user_id: int,
    ) -> NameGroup:
        async with self.client_pack_lock(app.name):
            await require_mod_permission(self.acl(), actor_user_id, app.config_file_write_level)
            # Keep the publication lock until the worker finishes, even if the editor disconnects.
            with config_errors():
                return await run_blocking_owned(self._commit, app, group_id, update, actor_user_id)

    def _commit(self, app: App, group_id: str, update: NodeNameGroupUpdate, actor: int) -> NameGroup:
        with self.manager().instance_maintenance(app):
            group = save_name_group(app, group_id, update.names, expected_revision=update.expected_revision)
            audit_log(
                "names.group_saved", actor_user_id=actor, node_name=self.node_name(), app_name=app.name,
                group_id=group_id, name_count=len(group.names),
            )
            if group.revision == update.expected_revision:
                return group

            try:
                try:
                    app.record_client_pack_name_change(group, previous_revision=update.expected_revision)
                finally:
                    self.invalidate(app)
            except (OSError, ValueError, RuntimeError) as error:
                log.error("Client pack tracking failed: app=%s group=%s error=%s", app.name, group_id, type(error).__name__)
                return group.model_copy(update={
                    "warning": "Names were saved, but client-pack tracking failed. Check the pack before publishing.",
                })
            return group
