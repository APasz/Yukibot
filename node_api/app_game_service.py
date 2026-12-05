"""Game-specific app operations exposed through the node API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi.responses import Response

from _async_utils import run_blocking, wait_with_deferred_cancellation
from _audit import audit_log
from apps._name_files import build_name_list_archive, load_name_groups, save_name_group
from apps._names import NameGroup, name_list_archive_filename
import apps.minecraft.node_api as minecraft_node_api
import apps.sevendays.node_api as sevendays_node_api
from _security import Access_Control, Power_Level
from apps._app import App
from apps.minecraft import Minecraft, MinecraftRecipeMutation
from apps.minecraft.node_api import (
    NodeMinecraftRecipeMutationAction,
    NodeMinecraftRecipeMutationRequest,
    NodeMinecraftRecipeMutationResult,
    NodeMinecraftRecipeWorkspaceState,
)
from apps.sevendays import SevenDays
from apps.sevendays.node_api import NodeSevenDaysSandboxOptionsState
from .route_contracts import HttpExceptionFactory
from .names import NodeNameGroupUpdate


class NodeAppGameService:
    """Owns game-specific app data, recipe mutations, and native name pools."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        require_acl: Callable[[], Access_Control],
        http_exception: HttpExceptionFactory,
        traffic_log: logging.Logger,
        invalidate_client_pack_content: Callable[[App], None],
        client_pack_lock: Callable[[str], asyncio.Lock],
    ) -> None:
        self._node_name = node_name
        self._require_acl = require_acl
        self._http_exception = http_exception
        self._traffic_log = traffic_log
        self._invalidate_client_pack_content = invalidate_client_pack_content
        self._client_pack_lock = client_pack_lock

    async def name_groups(self, app: App) -> tuple[NameGroup, ...] | None:
        try:
            return await run_blocking(load_name_groups, app)
        except (OSError, ValueError) as xcp:
            raise self._http_exception(400, str(xcp)) from xcp

    async def build_name_download_response(self, app: App) -> Response:
        try:
            content = await run_blocking(build_name_list_archive, app)
        except FileNotFoundError as xcp:
            raise self._http_exception(404, str(xcp)) from xcp
        except (OSError, ValueError) as xcp:
            raise self._http_exception(400, str(xcp)) from xcp
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name_list_archive_filename(app.name), safe='')}",
                "Cache-Control": "no-store",
            },
        )

    async def update_name_group(
        self,
        *,
        app: App,
        group_id: str,
        update: NodeNameGroupUpdate,
        actor_user_id: int,
    ) -> NameGroup:
        await self._require_acl().perm_check(actor_user_id, app.config_file_write_level)
        async with self._client_pack_lock(app.name):
            try:
                saving = asyncio.create_task(
                    run_blocking(save_name_group, app, group_id, update.names, expected_revision=update.expected_revision)
                )
                cancelled = await wait_with_deferred_cancellation(saving)
                group = saving.result()
            except FileNotFoundError as xcp:
                raise self._http_exception(404, str(xcp)) from xcp
            except (OSError, ValueError) as xcp:
                raise self._http_exception(400, str(xcp)) from xcp
            except RuntimeError as xcp:
                raise self._http_exception(409, str(xcp)) from xcp
            audit_log(
                "names.group_saved",
                actor_user_id=actor_user_id,
                node_name=self._node_name(),
                app_name=app.name,
                group_id=group_id,
                name_count=len(group.names),
            )
            if group.revision != update.expected_revision:
                try:
                    app.record_client_pack_name_change(group, previous_revision=update.expected_revision)
                except OSError as xcp:
                    raise self._http_exception(
                        500, f"Names were saved, but client-pack change tracking could not be persisted: {xcp}",
                    ) from xcp
                finally:
                    self._invalidate_client_pack_content(app)
        if cancelled:
            raise asyncio.CancelledError
        return group

    def build_minecraft_recipe_workspace_state(
        self, app: App
    ) -> NodeMinecraftRecipeWorkspaceState:
        if not isinstance(app, Minecraft):
            raise self._http_exception(
                404, f"App {app.name!r} does not expose Minecraft recipe data."
            )
        return minecraft_node_api.build_minecraft_recipe_workspace_state(app)

    def build_sevendays_sandbox_options_state(
        self, app: App
    ) -> NodeSevenDaysSandboxOptionsState:
        if not isinstance(app, SevenDays):
            raise self._http_exception(
                404, f"App {app.name!r} does not expose 7D2D sandbox options."
            )
        return sevendays_node_api.build_sevendays_sandbox_options_state(app)

    def build_minecraft_item_icon_response(
        self,
        app: App,
        *,
        item_id: str,
    ) -> Response:
        if not isinstance(app, Minecraft):
            raise self._http_exception(
                404, f"App {app.name!r} does not expose Minecraft recipe item icons."
            )
        try:
            return minecraft_node_api.build_minecraft_item_icon_response(
                app, item_id=item_id
            )
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp

    async def append_minecraft_recipe_mutation(
        self,
        *,
        app: App,
        mutation: MinecraftRecipeMutation,
        actor_user_id: int,
    ) -> NodeMinecraftRecipeMutationResult:
        return await self.mutate_minecraft_recipe_book(
            app=app,
            mutation_request=NodeMinecraftRecipeMutationRequest(
                action=NodeMinecraftRecipeMutationAction.ADD,
                mutation=mutation,
            ),
            actor_user_id=actor_user_id,
        )

    async def mutate_minecraft_recipe_book(
        self,
        *,
        app: App,
        mutation_request: NodeMinecraftRecipeMutationRequest,
        actor_user_id: int,
    ) -> NodeMinecraftRecipeMutationResult:
        if not isinstance(app, Minecraft):
            raise self._http_exception(
                404, f"App {app.name!r} does not expose Minecraft recipe data."
            )
        await self._require_acl().perm_check(actor_user_id, Power_Level.sudo)
        try:
            minecraft_node_api.apply_minecraft_recipe_mutation(
                app=app,
                mutation_request=mutation_request,
                actor_user_id=actor_user_id,
            )
        except IndexError as xcp:
            raise self._http_exception(404, str(xcp)) from xcp
        except FileNotFoundError as xcp:
            raise self._http_exception(404, str(xcp)) from xcp
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp
        except RuntimeError as xcp:
            raise self._http_exception(409, str(xcp)) from xcp
        except Exception as xcp:
            raise self._http_exception(
                500, f"Minecraft recipe mutation failed: {xcp}"
            ) from xcp
        self._traffic_log.info(
            "Node API Minecraft recipe mutation applied: node=%s app=%s actor=%s action=%s index=%s kind=%s",
            self._node_name(),
            app.name,
            actor_user_id,
            mutation_request.action.value,
            mutation_request.mutation_index,
            None
            if mutation_request.mutation is None
            else mutation_request.mutation.to_mapping().get("kind"),
        )
        return NodeMinecraftRecipeMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            message=f"Saved Minecraft recipe change for {app.friendly}.",
            workspace=self.build_minecraft_recipe_workspace_state(app),
        )


__all__: tuple[str, ...] = ("NodeAppGameService",)
