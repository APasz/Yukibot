"""Portal projections and subscriptions for standalone app workspaces."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import ExitStack
from dataclasses import replace
from typing import Literal
from urllib.parse import quote

import aiohttp
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel

from _api_forms import require_multipart_upload
from _async_utils import run_blocking
from _security import (
    ARTWORK_WRITE_ACCESS,
    BLUEPRINT_ACCESS,
    LOG_ACCESS,
    MAP_READ_ACCESS,
    RECIPE_WRITE_ACCESS,
    Access_Control,
    Power_Level,
)
from apps._artwork import (
    ARTWORK_BINDINGS, ARTWORK_LAYER, ARTWORK_IMAGE_POLICY, ARTWORK_ROUTE, ARTWORK_UPLOAD,
    ArtworkMapping, ArtworkSlot, ArtworkState, ImageVersion, Revision,
)
from apps._blueprint_models import (
    BLUEPRINTS_ROUTE,
    BlueprintSelection,
    NodeBlueprintList,
    NodeBlueprintMutationResult,
)
from apps._console import ConsoleResponseSource
from apps._generation_models import (
    GENERATION_ROUTE,
    GenerationPath,
    GenerationPreview,
    GenerationSelection,
    GenerationState,
    MapExchangeConsent,
    MapExchangeString,
)
from apps._logs import LogListing, LogPreview
from apps._mod_models import mod_capabilities_for_scope
from apps._player_access import PLAYER_ACCESS_KEY, AccessPlayer, PlayerLookup
from apps._recipe_models import (
    ITEM_ICON_SUFFIX,
    ITEMS_SUFFIX,
    RECIPES_ROUTE,
    ItemRegistryState,
    RecipeEdit,
    RecipeState,
)
from apps._sandbox_models import SandboxCodeEdit, SandboxCodeSettings
from apps._setting_models import (
    RevealedSetting,
    SettingReferencePage,
    SettingReferenceQuery,
    SettingReveal,
    SettingsEdit,
)
from apps._update_models import (
    ReleaseRefresh,
    UpdateCatalogue,
    UpdateCommand,
    UpdateStarted,
)
from apps.factorio import FACTORIO_GENERATION_ACCESS_LEVEL
from apps.sevendays.node_api import SANDBOX_CODE_ROUTE
from apps.sevendays.sandbox import SANDBOX_ACTION, SANDBOX_REFRESH_LEVEL
from config import AppScopes
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppEntry,
    NodeAppMutationAction,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppUpdateRequest,
    required_app_mutation_level,
)
from node_api.logs import LogArchive, LogId
from node_api.mod import required_mod_download_level
from node_api.realtime_service import NodeRealtimeService
from node_api.settings import NodeSettingList, settings_scopes
from node_api.system import NodeSystemSummary
from node_auth import NodeApiScope
from web_api.home_models import HomeAvailability, UpdateProgress
from web_api.workspace_shell import (
    AppSetting,
    AppSettings,
    ConsoleAction,
    ConsoleCommand,
    ConsoleConfiguration,
    ConsoleOutput,
    ConsoleResult,
    KillControl,
    WorkspaceActivity,
    WorkspacePoints,
    WorkspaceRelay,
    WorkspaceRuntime,
    WorkspaceSandbox,
    WorkspaceSection,
    WorkspaceShell,
    WorkspaceSnapshot,
    WorkspaceTab,
)

from .app_properties import node_request, title_font_style
from .constants import (
    _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    CONSOLE_MAX_LINES,
)
from .links import mod_web_node_app_path, mod_web_node_chat_path
from .node_access import HttpNodeAppAccess
from .node_transport import NodeHttpError
from .remote_node_monitor import RemoteNodeMonitorSnapshot
from .service_base import ModWebServiceSupport
from .types import ModWebConsoleStdoutUpdate, ModWebNodeLink
from .utils import _app_display_name, _resolve_app_scope
from .workspace_activity import (
    kill_disabled,
    player_count_text,
    runtime_status,
    start_stop_control,
    version_tooltip,
    workspace_activity,
)

_HEARTBEAT_SECONDS = 15.0
_CONTROL_LEVEL = Power_Level.user
START_LEVEL = required_app_mutation_level(NodeAppMutationAction.START)
_UPDATE_LEVEL = required_app_mutation_level(NodeAppMutationAction.UPDATE)
# Allow the publisher's 30-second discovery timeout to return a useful error.
_UPDATE_TIMEOUT_SECONDS = 45.0

type _TabRule = tuple[WorkspaceTab, Callable[[NodeAppEntry, Power_Level], bool]]


def can_download_names(entry: NodeAppEntry, level: Power_Level) -> bool:
    scope = _resolve_app_scope(app_name=entry.name, app_scope=entry.scope)
    return mod_capabilities_for_scope(scope).requires_client_name_files and level >= required_mod_download_level(None)


_TAB_RULES: tuple[_TabRule, ...] = (
    (
        WorkspaceTab(id=WorkspaceSection.MODS, label="Mods", featured=True),
        lambda app, _: app.supports_mods,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.MAP, label="Map"),
        lambda app, level: app.supports_map and level >= MAP_READ_ACCESS,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.SANDBOX, label="Sandbox"),
        lambda app, _: app.supports_sevendays_sandbox_options,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.RECIPES, label="Recipes"),
        lambda app, level: app.supports_minecraft_recipes and level >= Power_Level.visitor,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.NAMES, label="Names"),
        lambda app, level: app.supports_names and (level >= app.config_read_level or can_download_names(app, level)),
    ),
    (
        WorkspaceTab(id=WorkspaceSection.SETTINGS, label="Settings"),
        lambda app, level: app.supports_settings and level >= _CONTROL_LEVEL,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.GENERATION, label="Generation"),
        lambda app, level: level >= FACTORIO_GENERATION_ACCESS_LEVEL
        and _resolve_app_scope(app_name=app.name, app_scope=app.scope) == AppScopes.factorio,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.SAVES, label="Saves"),
        lambda app, level: app.supports_saves and level >= _CONTROL_LEVEL,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.BLUEPRINTS, label="Blueprints"),
        lambda app, level: app.supports_blueprints and level >= BLUEPRINT_ACCESS,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.CONFIGS, label="Configs"),
        lambda app, level: app.supports_configs and level >= app.config_read_level,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.CONSOLE, label="Console"),
        lambda _, level: level >= _CONTROL_LEVEL,
    ),
    (
        WorkspaceTab(id=WorkspaceSection.CHAT, label="Chat", featured=True),
        lambda app, _: app.supports_chat,
    ),
)


def workspace_tabs(entry: NodeAppEntry, level: Power_Level) -> tuple[WorkspaceTab, ...]:
    """Home and the shell share display order. The first visible tab opens by default."""
    return tuple(tab for tab, available in _TAB_RULES if available(entry, level))


def _logs_path(app_name: str) -> str:
    return f"/apps/{quote(app_name, safe='')}/logs"


def _on_loop[T](callback: Callable[[T], None]) -> Callable[[T], None]:
    """Deliver broker callbacks on the event loop that owns the stream."""
    loop = asyncio.get_running_loop()

    def dispatch(value: T) -> None:
        loop.call_soon_threadsafe(callback, value)

    return dispatch


def _console_output(
    previous: ModWebConsoleStdoutUpdate | None, current: ModWebConsoleStdoutUpdate
) -> ConsoleOutput:
    snapshot = current.snapshot
    last = previous.snapshot if previous else None
    appended = None
    if last is not None and snapshot is not None:
        appended = NodeRealtimeService.console_stdout_appended_lines(
            last, snapshot, max_lines=CONSOLE_MAX_LINES
        )
    lines = snapshot.lines if snapshot else ()
    return ConsoleOutput(
        connection=current.connection,
        append=appended is not None,
        truncated=snapshot.truncated if snapshot else False,
        lines=appended if appended is not None else lines,
        running=snapshot.running if snapshot else None,
    )


class ModWebWorkspaceMixin(ModWebServiceSupport):
    def authorize_workspace(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=Power_Level.visitor)

    def authorize_artwork(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=ARTWORK_WRITE_ACCESS)

    def workspace_path(self, app_name: str) -> str:
        return mod_web_node_app_path(self._default_mod_web_node_name(), app_name)

    async def recipe_request[T: (RecipeState, ItemRegistryState)](
        self, request: Request, node_name: str, app_name: str, result: type[T], edit: RecipeEdit | None = None,
    ) -> T:
        level = Power_Level.visitor if edit is None else RECIPE_WRITE_ACCESS
        user, node = await self.workspace_access(request, node_name, level=level)
        scope = NodeApiScope.MODS_READ if edit is None else NodeApiScope.APP_MANAGE
        suffix = ITEMS_SUFFIX if result is ItemRegistryState else ""
        with node_request():
            response = await self._remote_json_async(
                node=node, app_name=app_name, user=user, scopes=(scope,),
                path=f"/apps/{quote(app_name, safe='')}{RECIPES_ROUTE}{suffix}",
                method="GET" if edit is None else "POST",
                json_payload=edit.model_dump(mode="json", exclude_none=True) if edit is not None else None,
                passthrough_errors=True,
            )
            parsed = await run_blocking(result.model_validate, response)
            if parsed.app_name != app_name:
                raise ValueError("The node returned a different Minecraft instance.")
            if isinstance(parsed, RecipeState) and not self._user_has_level(user, RECIPE_WRITE_ACCESS):
                return parsed.model_copy(update={"can_edit": False, "can_delete": False})
            return parsed

    async def recipe_item_icon(self, request: Request, node_name: str, app_name: str, item_id: str) -> Response:
        user, node = await self.workspace_access(request, node_name)
        with node_request():
            return await self._remote_stream_response_async(
                node=node, app_name=app_name, user=user, scopes=(NodeApiScope.MODS_READ,),
                path=f"/apps/{quote(app_name, safe='')}{RECIPES_ROUTE}{ITEM_ICON_SUFFIX}", query={"item_id": item_id},
                timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
            )

    async def generation_request[T: (GenerationState, GenerationPreview, MapExchangeString)](
        self, request: Request, node_name: str, app_name: str, result: type[T],
        payload: GenerationSelection | MapExchangeConsent | None = None, *, suffix: GenerationPath = GenerationPath.SETTINGS,
    ) -> T:
        user, node = await self.workspace_access(request, node_name, level=FACTORIO_GENERATION_ACCESS_LEVEL)
        scope = NodeApiScope.CONFIGS_READ if payload is None else NodeApiScope.CONFIGS_WRITE
        with node_request():
            response = await self._remote_json_async(
                node=node, app_name=app_name, user=user, scopes=(scope,),
                path=f"/apps/{quote(app_name, safe='')}{GENERATION_ROUTE}{suffix}",
                method="GET" if payload is None else "POST",
                json_payload=payload.model_dump(mode="json", exclude_unset=True) if payload is not None else None,
                timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS, passthrough_errors=True,
            )
            parsed = result.model_validate(response)
            if isinstance(parsed, (GenerationState, GenerationPreview)) and parsed.app_name != app_name:
                raise ValueError("The node returned a different Factorio instance.")
            if isinstance(parsed, GenerationPreview) and (
                not isinstance(payload, GenerationSelection) or parsed.revision != payload.revision
                or parsed.source != suffix.preview_source
            ):
                raise ValueError("The node returned a mismatched generation preview.")
            return parsed

    async def update_catalogue(
        self, request: Request, node_name: str, app_name: str, *, refresh: ReleaseRefresh,
    ) -> UpdateCatalogue:
        user, node = await self.workspace_access(request, node_name, level=_UPDATE_LEVEL)
        with node_request():
            payload = await self._remote_json_async(
                node=node, app_name=app_name, user=user, scopes=(NodeApiScope.APP_MANAGE,),
                path=f"/apps/{quote(app_name, safe='')}/update/catalogue?refresh={str(refresh).lower()}",
                timeout=_UPDATE_TIMEOUT_SECONDS,
            )
            return UpdateCatalogue.model_validate(payload)

    async def start_update(
        self, request: Request, node_name: str, app_name: str, command: UpdateCommand,
    ) -> UpdateStarted:
        user, node = await self.workspace_access(request, node_name, level=_UPDATE_LEVEL)
        mutation = NodeAppUpdateRequest.model_validate(command.transport_payload())
        with node_request():
            result = await self._remote_app_mutation_async(
                node, app_name, mutation, user, timeout_seconds=_UPDATE_TIMEOUT_SECONDS,
            )
        return UpdateStarted(message=result.message)

    async def stream_workspace_upload[T: BaseModel](
        self, request: Request, node: ModWebNodeLink, app_name: str, user: ModWebUser, *,
        scope: NodeApiScope, path: str, params: dict[str, str], result: type[T], review: bool = False,
    ) -> T:
        content_type = require_multipart_upload(request)
        token = self._remote_token(node=node, app_name=app_name, scopes=(scope,), user=user)
        base = self._absolute_node_api_base_url(node.api_base_url).rstrip("/")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type}
        if length := request.headers.get("content-length"):
            headers["Content-Length"] = length
        session = await self._remote_http_client()
        with node_request(), self._backend.transfers.upload(
            request, user.discord_id, node=node.node_name, app=app_name, review=review,
        ) as (_, body):
            try:
                async with session.post(
                    base + path,
                    headers=headers,
                    params=params,
                    data=body,
                    timeout=self._aiohttp_client_timeout(_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT, streaming=True),
                    allow_redirects=False,
                ) as response:
                    if response.status >= 400:
                        raise await NodeHttpError.from_response(base + path, response)
                    return result.model_validate_json(await response.read())
            except (aiohttp.ClientError, TimeoutError) as error:
                raise HTTPException(502, "File transfer interrupted.") from error

    async def artwork_request(
        self, request: Request, node_name: str, app_name: str, slot: ArtworkSlot,
        change: ArtworkMapping | Revision | None = None,
    ) -> ArtworkState:
        level = Power_Level.visitor if change is None else ARTWORK_WRITE_ACCESS
        user, node = await self.workspace_access(request, node_name, level=level)
        scope = NodeApiScope.ARTWORK_READ if change is None else NodeApiScope.ARTWORK_WRITE
        method: Literal["GET", "PUT", "DELETE"] = "GET"
        suffix = f"/{slot.value}"
        payload = None
        if isinstance(change, ArtworkMapping):
            method, suffix = "PUT", ARTWORK_BINDINGS
            payload = change.model_dump(mode="json")
        elif change is not None:
            method = "DELETE"
            suffix += f"?revision={change}"
        with node_request():
            data = await self._remote_json_async(
                node=node, app_name=app_name, user=user, scopes=(scope,),
                path=f"/apps/{quote(app_name, safe='')}{ARTWORK_ROUTE}{suffix}",
                method=method, json_payload=payload, passthrough_errors=True,
            )
            return ArtworkState.model_validate(data)

    async def artwork_upload(
        self, request: Request, node_name: str, app_name: str, slot: ArtworkSlot, revision: Revision,
    ) -> ArtworkState:
        user, node = await self.workspace_access(request, node_name, level=ARTWORK_WRITE_ACCESS)
        return await self.stream_workspace_upload(
            request, node, app_name, user, scope=NodeApiScope.ARTWORK_WRITE,
            path=f"/apps/{quote(app_name, safe='')}{ARTWORK_ROUTE}{ARTWORK_UPLOAD.format(slot=slot.value)}",
            params={"revision": revision}, result=ArtworkState,
        )

    async def artwork_layer(
        self, request: Request, node_name: str, app_name: str, slot: ArtworkSlot,
        digest: ImageVersion, if_none_match: str | None,
    ) -> Response:
        user, node = await self.workspace_access(request, node_name)
        suffix = ARTWORK_LAYER.format(slot=slot.value, digest=digest)
        with node_request():
            response = await self._remote_stream_response_async(
                node=node, app_name=app_name, user=user, scopes=(NodeApiScope.ARTWORK_READ,),
                path=f"/apps/{quote(app_name, safe='')}{ARTWORK_ROUTE}{suffix}",
                if_none_match=if_none_match, timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
            )
            response.headers["Content-Security-Policy"] = ARTWORK_IMAGE_POLICY
            return response

    async def blueprint_catalogue(self, request: Request, node_name: str, app_name: str) -> NodeBlueprintList:
        user, node = await self.workspace_access(request, node_name, level=BLUEPRINT_ACCESS)
        with node_request():
            return await self._remote_blueprint_list_async(node, app_name, user)

    async def blueprint_upload(self, request: Request, node_name: str, app_name: str) -> NodeBlueprintMutationResult:
        user, node = await self.workspace_access(request, node_name, level=BLUEPRINT_ACCESS)
        return await self.stream_workspace_upload(
            request, node, app_name, user, scope=NodeApiScope.BLUEPRINTS_WRITE,
            path=f"/apps/{quote(app_name, safe='')}{BLUEPRINTS_ROUTE}/upload", params={},
            result=NodeBlueprintMutationResult,
        )

    async def blueprint_delete(
        self, request: Request, node_name: str, app_name: str, payload: BlueprintSelection,
    ) -> NodeBlueprintMutationResult:
        user, node = await self.workspace_access(request, node_name, level=BLUEPRINT_ACCESS)
        with node_request():
            return await self._remote_blueprint_delete_async(node, app_name, payload, user)

    async def _workspace_entry(
        self, request: Request, node_name: str, app_name: str, *, level: Power_Level
    ) -> tuple[ModWebUser, ModWebNodeLink, NodeAppEntry]:
        user, node = await self.workspace_access(request, node_name, level=level)
        with node_request():
            entry = await self._remote_app_entry_async(node, app_name, user, properties_only=True)
        return user, node, entry

    async def workspace_configuration(
        self, request: Request, node_name: str, app_name: str
    ) -> WorkspaceShell:
        user, _, entry = await self._workspace_entry(request, node_name, app_name, level=Power_Level.visitor)
        return await run_blocking(self._workspace_shell, entry, user)

    def _workspace_shell(self, entry: NodeAppEntry, user: ModWebUser) -> WorkspaceShell:
        entry = self._resolved_remote_app_entry(entry)
        settings = self._backend.user_settings_for(user_id=user.discord_id)
        scope = _resolve_app_scope(app_name=entry.name, app_scope=entry.scope)
        points = entry.resource_points
        return WorkspaceShell(
            identity=self.browser_identity_for(user, settings=settings),
            mode=settings.appearance.workspace_mode,
            app_settings_page_size=settings.appearance.app_settings_page_size,
            hidden_value_style=settings.appearance.hidden_value_style,
            recipe_grid=settings.recipe_grid,
            scope=scope,
            game=_app_display_name(scope, entry.install_profile),
            install_profile=entry.install_profile,
            node_color=self._node_role_color_hex(node_name=entry.node),
            app_name=entry.name,
            logs=self._user_has_level(user, LOG_ACCESS),
            player_access=(
                scope in {AppScopes.minecraft, AppScopes.sevendays}
                and entry.supports_settings and self._user_has_level(user, Power_Level.admin)
            ),
            artwork=self._user_has_level(user, ARTWORK_WRITE_ACCESS),
            updates=entry.supports_updates and self._user_has_level(user, _UPDATE_LEVEL),
            properties=self._user_has_level(
                user, required_app_mutation_level(NodeAppMutationAction.UPDATE_DETAILS)
            ),
            title=entry.friendly,
            node=entry.node,
            color=entry.color_hex,
            title_style=title_font_style(
                app_name=entry.name, app_scope=scope, title_font_preset=entry.title_font_preset
            ),
            address=entry.join_address,
            direct_address=entry.join_direct_ip_address,
            tabs=workspace_tabs(entry, self._user_level(user)),
            chat_url=mod_web_node_chat_path(entry.node, entry.name)
            if entry.supports_chat
            else None,
            cpu=WorkspacePoints(
                running=points.cpu_points_running, startup=points.cpu_points_startup
            )
            if points
            else None,
            ram=WorkspacePoints(
                running=points.ram_points_running, startup=points.ram_points_startup
            )
            if points
            else None,
            heartbeat_seconds=_HEARTBEAT_SECONDS,
        )

    def _workspace_runtime(
        self,
        *,
        stats: NodeAppRuntimeSummary | None,
        user: ModWebUser,
        start_blocked: bool = False,
        runtime_stale: bool = False,
    ) -> WorkspaceRuntime:
        status = runtime_status(stats) if stats else None
        player_stats = stats if stats and stats.running and not runtime_stale else None
        activity: list[WorkspaceActivity] = []
        if stats is not None and stats.running:
            players = player_count_text(player_stats)
            if players is not None:
                activity.append(WorkspaceActivity(id="players", label="Players", value=players))
            for provider in stats.activity_providers:
                if not provider.enabled or provider.current_value is None:
                    continue
                if (runtime_stale or players is not None) and provider.provider_id.casefold() in {"player", "players"}:
                    continue
                activity.append(workspace_activity(provider))
        start_stop = None
        if self._user_has_level(user, START_LEVEL):
            start_stop = start_stop_control(status, start_blocked=start_blocked)
        kill = None
        if self._user_has_level(user, required_app_mutation_level(NodeAppMutationAction.KILL)):
            kill = KillControl(action="kill", label="Kill", disabled=kill_disabled(stats))
        return WorkspaceRuntime(
            icon=stats.icon if stats else None,
            banner=stats.banner if stats else None,
            enabled=stats.enabled if stats else None,
            state=status.state if status else None,
            stale=runtime_stale,
            status=status.label if status else "Unknown",
            running=stats.running if stats else None,
            player_count=player_stats.player_count if player_stats else None,
            tone=status.tone if status else "grey",
            version=stats.version if stats else None,
            version_source=version_tooltip(stats.version_source) if stats else None,
            minecraft_loader=stats.minecraft_loader if stats else None,
            players=player_stats.connected_player_names if player_stats else (),
            console_ready=status is not None and status.state == "running",
            relay=WorkspaceRelay(
                label=stats.relay_support.display_value.replace("<->", "↔").replace("->", "→"),
                inbound=stats.relay_support.supports_inbound,
                outbound=stats.relay_support.supports_outbound,
            )
            if stats
            else None,
            activity=tuple(activity),
            start_stop=start_stop,
            kill=kill,
        )

    async def _live_events(
        self,
        request: Request,
        user: ModWebUser,
        changed: asyncio.Event,
        render: Callable[[], WorkspaceSnapshot | UpdateProgress | ConsoleOutput | None],
        *,
        level: Power_Level,
    ) -> AsyncGenerator[str]:
        """Coalesce updates and check the session before delivering any data."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _HEARTBEAT_SECONDS
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    await changed.wait()
            except TimeoutError:
                pass
            try:
                current = await run_blocking(
                    self._require_http_user, request=request, required_level=level
                )
            except HTTPException as error:
                if error.status_code not in {401, 403}:
                    raise
                yield f"event: {'signed-out' if error.status_code == 401 else 'forbidden'}\ndata: {{}}\n\n"
                return
            if current.discord_id != user.discord_id or self._user_level(current) != level:
                yield "event: forbidden\ndata: {}\n\n"
                return
            payload = None
            if changed.is_set():
                changed.clear()
                payload = render()
            if payload is None and loop.time() < deadline:
                continue
            deadline = loop.time() + _HEARTBEAT_SECONDS
            if payload is None:
                yield "event: heartbeat\ndata: {}\n\n"
            else:
                event = "progress" if isinstance(payload, UpdateProgress) else "snapshot"
                yield f"event: {event}\ndata: {payload.model_dump_json()}\n\n"

    async def workspace_events(
        self, request: Request, user: ModWebUser, node: ModWebNodeLink, app_name: str, *, progress_events: bool = False,
    ) -> AsyncGenerator[str]:
        level = max(Power_Level.visitor, self._user_level(user))
        needs_capacity = level >= START_LEVEL
        changed = asyncio.Event()
        stats: NodeAppRuntimeSummary | None = None
        runtime_dirty = False
        runtime_stale = False
        start_blocked: bool | None = None
        cached_blocked = False
        offline = False
        progress: UpdateProgress | None = None
        sent_runtime: WorkspaceRuntime | None = None
        sent_offline = False
        sent_progress: UpdateProgress | None = None

        def blocks_start(summary: NodeSystemSummary) -> bool:
            return app_name in summary.start_blocked_app_ids

        def replay(event: NodeAppStateStreamEvent) -> None:
            # The initial HTTP reads supersede cached state but do not include update progress.
            nonlocal progress, cached_blocked, runtime_stale
            runtime_stale = event.runtime_changed and event.app_stats is None
            progress = event.update_progress
            if needs_capacity and event.system_summary is not None:
                cached_blocked = blocks_start(event.system_summary)

        def app_changed(event: NodeAppStateStreamEvent) -> None:
            nonlocal stats, start_blocked, progress, runtime_dirty, runtime_stale
            if event.is_initial or event.update_changed:
                current = event.update_progress
                if current != progress:
                    progress = current
                    changed.set()
            if event.runtime_changed or event.app_stats is not None:
                # A cached zero must never bypass Stop confirmation during a reconnect.
                stale = event.app_stats is None
                latest = event.app_stats or stats
                if stale != runtime_stale or latest != stats:
                    stats = latest
                    runtime_stale = stale
                    runtime_dirty = True
                    changed.set()
            if needs_capacity and event.system_summary is not None:
                blocked = blocks_start(event.system_summary)
                if blocked != start_blocked:
                    start_blocked = blocked
                    runtime_dirty = True
                    changed.set()

        def node_changed(snapshot: RemoteNodeMonitorSnapshot) -> None:
            nonlocal offline
            down = snapshot.availability is HomeAvailability.OFFLINE
            if down != offline:
                offline = down
                changed.set()

        def render() -> WorkspaceSnapshot | UpdateProgress | None:
            nonlocal runtime_dirty, sent_runtime, sent_offline, sent_progress
            if stats is None or start_blocked is None:
                raise RuntimeError("Workspace stream rendered before its initial reads completed.")
            same_state = offline == sent_offline
            if sent_runtime is None or runtime_dirty:
                runtime = self._workspace_runtime(
                    stats=stats, start_blocked=start_blocked, user=user, runtime_stale=runtime_stale,
                )
                same_state = same_state and runtime == sent_runtime
                sent_runtime = runtime
                runtime_dirty = False
            if same_state and progress == sent_progress:
                return None
            sent_progress = progress
            # Opening, completion and any change to the base state require a full snapshot.
            if same_state and progress_events and progress is not None:
                return progress
            sent_offline = offline
            return WorkspaceSnapshot(runtime=sent_runtime, node_down=offline, update=progress)

        with ExitStack() as subscriptions:
            subscriptions.callback(
                self._create_remote_app_state_subscription(
                    node=node,
                    app_name=app_name,
                    user=user,
                    on_update=_on_loop(app_changed),
                    on_replay=replay,
                )
            )
            subscriptions.callback(
                self._subscribe_remote_node_monitor(
                    node=node,
                    on_update=_on_loop(node_changed),
                )
            )
            # A shared app stream may already be running. Subscribe before the initial reads.
            read_stats = self._remote_app_runtime_summary_async(node, app_name, user)
            if needs_capacity:
                initial_stats, initial_system = await asyncio.gather(
                    read_stats,
                    self._remote_node_system_summary_or_none_async(
                        node, user, error_context="Workspace summary failed"
                    ),
                )
            else:
                initial_stats = await read_stats
                initial_system = None
            stats = stats or initial_stats
            if start_blocked is None:
                start_blocked = blocks_start(initial_system) if initial_system is not None else cached_blocked
            changed.set()
            async for event in self._live_events(request, user, changed, render, level=level):
                yield event

    async def _read_logs[T: (LogListing, LogPreview)](
        self, request: Request, node_name: str, app_name: str, model: type[T], suffix: str = ""
    ) -> T:
        user, node = await self.workspace_access(request, node_name, level=LOG_ACCESS)
        with node_request():
            payload = await self._remote_json_async(
                node=node, user=user, app_name=app_name,
                path=_logs_path(app_name) + suffix, scopes=(NodeApiScope.LOGS_READ,)
            )
            return model.model_validate(payload)

    async def log_files(self, request: Request, node_name: str, app_name: str) -> LogListing:
        return await self._read_logs(request, node_name, app_name, LogListing)

    async def preview_log(
        self, request: Request, node_name: str, app_name: str, log_id: LogId, *, expanded: bool
    ) -> LogPreview:
        suffix = f"/{log_id}/preview?expanded={str(expanded).lower()}"
        return await self._read_logs(request, node_name, app_name, LogPreview, suffix)

    async def download_logs(
        self, request: Request, node_name: str, app_name: str, selection: LogId | LogArchive
    ) -> Response:
        user, node = await self.workspace_access(request, node_name, level=LOG_ACCESS)
        suffix = f"{selection}/download" if isinstance(selection, str) else "archive"
        with node_request():
            return await self._remote_stream_response_async(
                node=node,
                app_name=app_name,
                user=user,
                request=request,
                path=f"{_logs_path(app_name)}/{suffix}",
                scopes=(NodeApiScope.LOGS_READ,),
                json_payload=selection.model_dump() if isinstance(selection, LogArchive) else None,
                timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
            )

    async def workspace_sandbox(self, request: Request, node_name: str, app_name: str) -> WorkspaceSandbox:
        user, node = await self.workspace_access(request, node_name)
        with node_request():
            state = await HttpNodeAppAccess(reader=self, node=node, app_name=app_name, user=user).sandbox()
        can_refresh = self._user_has_level(user, SANDBOX_REFRESH_LEVEL)
        return WorkspaceSandbox(
            snapshot=state.payload, load_error=state.load_error,
            refresh=ConsoleCommand(action_key=SANDBOX_ACTION) if can_refresh else None,
        )

    async def sandbox_code(
        self, request: Request, node_name: str, app_name: str, edit: SandboxCodeEdit | None = None,
    ) -> SandboxCodeSettings:
        user, node = await self.workspace_access(request, node_name, level=_CONTROL_LEVEL)
        with node_request():
            payload = await self._remote_json_async(
                node=node, user=user, app_name=app_name, path=f"/apps/{quote(app_name, safe='')}{SANDBOX_CODE_ROUTE}",
                scopes=settings_scopes(write=edit is not None), method="GET" if edit is None else "POST",
                json_payload=edit.model_dump() if edit is not None else None,
            )
            return SandboxCodeSettings.model_validate(payload)

    async def workspace_player_lookup(
        self, request: Request, node_name: str, app_name: str, query: PlayerLookup,
    ) -> AccessPlayer:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.sudo)
        with node_request():
            payload = await self._remote_json_async(
                node=node, user=user, app_name=app_name, method="POST",
                path=f"/apps/{quote(app_name, safe='')}/settings/player",
                scopes=(NodeApiScope.SETTINGS_READ,), json_payload=query.model_dump(),
            )
            player = AccessPlayer.model_validate(payload)
            if player.name.casefold() != query.name.casefold():
                raise ValueError("The node returned a different player.")
            return player

    async def workspace_setting_references(
        self, request: Request, node_name: str, app_name: str, query: SettingReferenceQuery,
    ) -> SettingReferencePage:
        user, node = await self.workspace_access(request, node_name, level=_CONTROL_LEVEL)
        with node_request():
            payload = await self._remote_json_async(
                node=node, user=user, app_name=app_name, method="POST",
                path=f"/apps/{quote(app_name, safe='')}/settings/references",
                scopes=(NodeApiScope.SETTINGS_READ,), json_payload=query.model_dump(exclude_unset=True),
            )
            return SettingReferencePage.model_validate(payload)

    async def _workspace_setting_list(
        self, request: Request, node_name: str, app_name: str, edit: SettingsEdit | None = None,
    ) -> tuple[ModWebUser, NodeSettingList]:
        # The node checks the canonical app ID and requires a settings manager on every request.
        access_edit = bool(edit and edit.structured and PLAYER_ACCESS_KEY in edit.structured.changes)
        level = Power_Level.sudo if access_edit else _CONTROL_LEVEL
        user, node = await self.workspace_access(request, node_name, level=level)
        with node_request():
            if edit is None:
                listing = await self._remote_setting_list_async(node, app_name, user)
            else:
                payload = await self._remote_json_async(
                    node=node, user=user, app_name=app_name, method="POST",
                    path=f"/apps/{quote(app_name, safe='')}/settings",
                    scopes=settings_scopes(write=True),
                    timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS if access_edit else _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
                    json_payload=edit.model_dump(exclude_unset=True),
                )
                listing = await run_blocking(NodeSettingList.from_mapping, payload)
            if listing.app_name != app_name:
                raise ValueError("The node returned settings for a different instance.")
            structured = listing.structured
            if structured and any(field.renderer == "player-access" for field in structured.fields):
                # Portal and node permissions can differ. Enforce both before returning player data.
                level = self._user_level(user)
                if level < Power_Level.sudo:
                    fields = tuple(
                        field.model_copy(update={"can_edit": False}) if field.renderer == "player-access" else field
                        for field in structured.fields if field.renderer != "player-access" or level >= Power_Level.admin
                    )
                    listing = replace(listing, structured=structured.model_copy(update={"fields": fields}) if fields else None)
        return user, listing

    async def workspace_settings(
        self, request: Request, node_name: str, app_name: str, edit: SettingsEdit | None = None,
    ) -> AppSettings:
        user, listing = await self._workspace_setting_list(request, node_name, app_name, edit)
        if listing.revision is None:
            raise HTTPException(409, "Update this node to enable the Settings editor.")

        def permitted(name: str) -> bool:
            level = Access_Control.parse_level(name)
            if level is None:
                raise ValueError("Invalid settings access level.")
            return self._user_has_level(user, level)

        with node_request():
            return AppSettings(
                revision=listing.revision,
                structured=listing.structured,
                settings=tuple(AppSetting.model_validate(item, from_attributes=True) for item in listing.settings),
                pending_change_count=listing.pending_change_count,
                can_save=permitted(listing.required_save_level_name),
                can_reload=permitted(listing.required_reload_level_name),
                conditions=listing.conditions,
            )

    async def reveal_app_setting(
        self, request: Request, node_name: str, app_name: str, reveal: SettingReveal,
    ) -> str:
        user, node = await self.workspace_access(request, node_name, level=_CONTROL_LEVEL)
        with node_request(private_error="Unable to reveal the saved value."):
            payload = await self._remote_json_async(
                node=node, user=user, app_name=app_name, method="POST",
                path=f"/apps/{quote(app_name, safe='')}/settings/reveal",
                scopes=(NodeApiScope.SETTINGS_READ,), json_payload=reveal.model_dump(),
            )
            result = RevealedSetting.model_validate(payload)
            if (result.app_name, result.key, result.revision) != (app_name, reveal.key, reveal.revision):
                raise ValueError("The node returned a different setting or revision.")
            return result.value

    async def console_access(
        self, request: Request, node_name: str, app_name: str
    ) -> tuple[ModWebUser, ModWebNodeLink, NodeAppEntry]:
        return await self._workspace_entry(request, node_name, app_name, level=_CONTROL_LEVEL)

    async def console_configuration(
        self, request: Request, node_name: str, app_name: str
    ) -> ConsoleConfiguration:
        user, node, entry = await self.console_access(request, node_name, app_name)
        actions: tuple[ConsoleAction, ...] = ()
        if entry.supports_console_actions:
            with node_request():
                listing = await self._remote_console_action_list_async(node, entry.name, user)
            actions = tuple(
                ConsoleAction.model_validate(item, from_attributes=True) for item in listing.actions
            )
        return ConsoleConfiguration(
            user_id=str(user.discord_id),
            actions=actions,
            max_lines=CONSOLE_MAX_LINES,
            heartbeat_seconds=_HEARTBEAT_SECONDS,
        )

    async def console_execute(
        self, request: Request, node_name: str, app_name: str, command: ConsoleCommand
    ) -> ConsoleResult:
        user, node, entry = await self.console_access(request, node_name, app_name)
        if not entry.supports_console_actions:
            raise HTTPException(404, "This app does not support console actions.")
        with node_request():
            result = await self._remote_execute_console_action_async(
                node, entry.name, command.action_key, (command.value or "").strip() or None, user
            )

        return ConsoleResult(
            summary=result.summary,
            success=result.success,
            text=result.text,
            source_label=None
            if result.source is ConsoleResponseSource.NONE
            else result.source.value.upper(),
        )

    async def console_events(
        self, request: Request, user: ModWebUser, node: ModWebNodeLink, app_name: str
    ) -> AsyncGenerator[str]:
        level = max(_CONTROL_LEVEL, self._user_level(user))
        changed = asyncio.Event()
        latest: ModWebConsoleStdoutUpdate | None = None
        previous: ModWebConsoleStdoutUpdate | None = None

        def update(value: ModWebConsoleStdoutUpdate) -> None:
            nonlocal latest
            latest = value
            changed.set()

        def render() -> ConsoleOutput | None:
            nonlocal previous
            if latest is None or latest == previous:
                return None
            frame = _console_output(previous, latest)
            previous = latest
            return frame

        unsubscribe = self._create_remote_console_stdout_subscription(
            node=node,
            app_name=app_name,
            user=user,
            max_lines=CONSOLE_MAX_LINES,
            on_update=_on_loop(update),
        )
        try:
            async for event in self._live_events(request, user, changed, render, level=level):
                yield event
        finally:
            unsubscribe()
