from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from unittest.mock import patch

from nicegui import Client, core, ui
from nicegui.api_router import APIRouter
from nicegui.elements.button import Button

from _security import Power_Level
from apps._app import ChatRelaySupport
from apps._config import (
    ClientPackConfig,
    ModPageLink,
    ModPlacement,
    ModType,
    is_client_pack_candidate,
)
from apps._mod_catalog import ModAction, ModSourceKind
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppMutationAction, NodeAppMutationResult, NodeAppRuntimeSummary, NodeAppTransitionState
from node_api.files import NodeConfigList
from node_api.mod import NodeModEntry, NodeModList, NodeModSourceStatus, NodeModSummary
from web_dash.mod_page_context import ModPageContext
from web_dash.nicegui_protocols import ModWebUi
from web_dash.types import ModWebBasePageModel, ModWebPageModel


def button_by_text(client: Client, text: str) -> Button:
    return next(element for element in client.elements.values() if isinstance(element, Button) and element.text == text)


async def run_with_client[T](client: Client, action: Callable[[], Awaitable[T]]) -> T:
    """Run a simulated event handler in the target client's UI context."""
    with client:
        return await action()


def app_mutation_result(
    model: ModWebBasePageModel, *, action: NodeAppMutationAction = NodeAppMutationAction.UPDATE_DETAILS
) -> NodeAppMutationResult:
    return NodeAppMutationResult(
        app_name=model.app_name,
        app_friendly=model.app_friendly,
        node=model.node_name,
        action=action,
        message="Saved.",
        app_stats=model.app_stats,
    )


def app_runtime_summary(
    *, running: bool = False, enabled: bool = True, transition: NodeAppTransitionState = NodeAppTransitionState.NONE
) -> NodeAppRuntimeSummary:
    return NodeAppRuntimeSummary(
        running=running,
        enabled=enabled,
        version=None,
        player_count=None,
        player_capacity=None,
        relay_support=ChatRelaySupport.NONE,
        storage_percent=None,
        storage_free_bytes=None,
        storage_total_bytes=None,
        transition_state=transition,
    )


def mod_entry(
    *,
    name: str,
    friendly: str | None = None,
    description: str | None = None,
    enabled: bool = True,
    mod_type: ModType = ModType.REGULAR,
    coremod: bool = False,
    downloadable: bool = True,
    download_block_reason: str | None = None,
    download_block_label: str | None = None,
    origin: str = "manual",
    version: str | None = "1.0.0",
    added: str = "2026-06-04T20:00:00",
    size_bytes: int = 128,
    size_text: str = "128B",
    client_pack: ClientPackConfig | None = None,
    placement: ModPlacement | None = None,
    source: ModSourceKind = ModSourceKind.LOCAL,
    source_key: str | None = None,
    mod_pages: tuple[ModPageLink, ...] = (),
    available_actions: tuple[ModAction, ...] = (),
    artifact_available: bool = True,
    client_required: bool = False,
    client_pack_eligible: bool | None = None,
) -> NodeModEntry:
    resolved_placement = placement or (
        ModPlacement.SERVER_ENABLED if enabled else ModPlacement.SERVER_DISABLED
    )
    resolved_client_pack = client_pack or ClientPackConfig(
        included_in_client=mod_type.included_in_client_by_default
    )
    return NodeModEntry(
        name=name,
        friendly=friendly or name,
        description=description,
        enabled=enabled,
        mod_type=mod_type,
        coremod=coremod,
        downloadable=downloadable,
        download_block_reason=download_block_reason,
        download_block_label=download_block_label,
        origin=origin,
        version=version,
        added=added,
        size_bytes=size_bytes,
        size_text=size_text,
        placement=resolved_placement,
        server_loadable=resolved_placement.server_loadable,
        client_pack_eligible=(
            is_client_pack_candidate(resolved_placement, mod_type.side)
            and resolved_client_pack.included_in_client
            and downloadable
            if client_pack_eligible is None
            else client_pack_eligible
        ),
        archive_name=name,
        source_path=(
            f"/mods/{name}"
            if source is ModSourceKind.LOCAL
            else f"{source.value}:{source_key if source_key is not None else name}"
        ),
        mod_pages=mod_pages,
        client_pack=resolved_client_pack,
        source=source,
        source_key=source_key,
        available_actions=available_actions,
        artifact_available=artifact_available,
        client_required=client_required,
    )


def mod_list(
    *,
    app_name: str = "minecraft_alpha",
    mods: tuple[NodeModEntry, ...] = (),
    source_statuses: tuple[NodeModSourceStatus, ...] = (),
) -> NodeModList:
    return NodeModList(
        app_name=app_name,
        app_friendly="Minecraft Alpha",
        node="yuki",
        summary=NodeModSummary(
            total_count=len(mods),
            enabled_count=sum(1 for mod in mods if mod.enabled),
            disabled_count=sum(1 for mod in mods if not mod.enabled),
            coremod_count=sum(1 for mod in mods if mod.coremod),
            downloadable_count=sum(1 for mod in mods if mod.downloadable),
            non_downloadable_count=sum(1 for mod in mods if not mod.downloadable),
        ),
        mods=mods,
        app_stats=None,
        source_statuses=source_statuses,
    )


def page_context(
    ui: ModWebUi,
    mods: tuple[NodeModEntry, ...] = (),
    *,
    app_scope: str = "minecraft",
) -> ModPageContext:
    model = ModWebPageModel(
        node_name="test-node",
        app_name="minecraft_alpha",
        app_friendly="Minecraft Alpha",
        app_color_hex=None,
        app_scope=app_scope,
        supports_configs=False,
        config_read_level=Power_Level.user,
        config_write_level=Power_Level.sudo,
        supports_save_uploads=False,
        supports_save_rename=False,
        save_write_level=Power_Level.sudo,
        configs=NodeConfigList(
            app_name="minecraft_alpha",
            app_friendly="Minecraft Alpha",
            node="test-node",
            configs=(),
        ),
        saves=None,
        app_stats=None,
        app_start_blocked=False,
        settings=None,
        console_actions=None,
        mods=mod_list(app_name="minecraft_alpha", mods=mods),
        download_all_url="/mods/download",
        download_enabled_url="/mods/download?enabled_only=true",
        mod_download_urls={},
    )
    return ModPageContext.create(
        ui=ui,
        model=model,
        user=ModWebUser(
            discord_id=42, username="tester", global_name=None, avatar_hash=None
        ),
    )


@contextmanager
def native_ui_client() -> Generator[Client]:
    """Build real controls on an isolated page without starting an HTTP server."""
    with patch.object(core, "loop", asyncio.get_running_loop()):
        client = Client(ui.page("/mod-page-check", api_router=APIRouter()))
        try:
            with client:
                yield client
        finally:
            client.delete()
