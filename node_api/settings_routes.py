"""HTTP registration for app settings routes."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import APIRouter, FastAPI, Request

from _api_forms import PrivateFormRoute
from _async_utils import run_blocking
from apps._player_access import AccessPlayer, PlayerLookup
from apps._setting_metadata import SettingsBadRequest
from apps._setting_models import RevealedSetting, SettingReferencePage, SettingReferenceQuery, SettingReveal, SettingsEdit
from apps._app import App
from .app_operations import NodeAppOperationsService
from .route_contracts import NodeAuthenticatedRouteService
from .settings import NodeSettingMutationResult, NodeSettingWriteRequest, settings_scopes
from node_auth import NodeApiScope


def register_settings_routes(
    api: FastAPI,
    *,
    auth: NodeAuthenticatedRouteService,
    resolve_app: Callable[[str], App],
    operations: NodeAppOperationsService,
    api_prefix: str,
    traffic_log: logging.Logger,
) -> None:
    """Register per-app setting read, write, save, and reload endpoints."""
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}/settings", route_class=PrivateFormRoute)

    @router.get("")
    async def _list_settings(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API setting list request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_READ,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)

        def listing() -> dict[str, object]:
            return operations.build_setting_list(app=app, actor_user_id=actor_user_id).to_mapping()

        return await run_blocking(listing)

    @router.post("/reveal")
    async def _reveal_setting(
        app_name: str, payload: SettingReveal, request: Request, access_token: str | None = None,
    ) -> RevealedSetting:
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_READ,),
        )
        actor = auth.require_actor(context).require_actor_user_id()
        return await run_blocking(operations.reveal_setting, app=resolve_app(app_name), actor_user_id=actor, reveal=payload)

    @router.post("/player")
    async def _lookup_player(
        app_name: str, payload: PlayerLookup, request: Request, access_token: str | None = None,
    ) -> AccessPlayer:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_READ,))
        return await operations.lookup_access_player(
            app=resolve_app(app_name), actor_user_id=auth.require_actor(context).require_actor_user_id(), query=payload,
        )

    @router.post("/references")
    async def _setting_references(
        app_name: str, payload: SettingReferenceQuery, request: Request, access_token: str | None = None,
    ) -> SettingReferencePage:
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_READ,),
        )
        return await operations.setting_references(
            app=resolve_app(app_name), actor_user_id=auth.require_actor(context).require_actor_user_id(), query=payload,
        )

    @router.post("", responses={400: {"model": SettingsBadRequest}})
    async def _edit_settings(
        app_name: str, payload: SettingsEdit, request: Request, access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request, access_token, app_name=app_name,
            scopes=settings_scopes(write=True),
        )
        result = await operations.edit_settings(
            app=resolve_app(app_name), actor_user_id=auth.require_actor(context).require_actor_user_id(), edit=payload,
        )
        return result.to_mapping()

    @router.put("/{setting_key}")
    async def _write_setting(
        app_name: str,
        setting_key: str,
        payload: NodeSettingWriteRequest,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API setting write request: node=%s app=%s setting=%s", auth.node_name, app_name, setting_key
        )
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_WRITE,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        result: NodeSettingMutationResult = await operations.update_setting(
            app=app,
            setting_key=setting_key,
            value=payload.value,
            actor_user_id=actor_user_id,
        )
        return result.to_mapping()

    @router.post("/save")
    async def _save_settings(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API settings save request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_WRITE,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        return (await operations.save_settings(app=app, actor_user_id=actor_user_id)).to_mapping()

    @router.post("/reload")
    async def _reload_settings(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API settings reload request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.SETTINGS_WRITE,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        return (await operations.reload_settings(app=app, actor_user_id=actor_user_id)).to_mapping()

    api.include_router(router)
