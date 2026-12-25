"""Node-local Minecraft recipe editing, registry snapshots and item textures."""

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response

import identity
from _api_forms import PrivateFormRoute
from _async_utils import run_blocking, run_blocking_owned
from _audit import audit_log
from _security import RECIPE_WRITE_ACCESS, Access_Control
from apps._app import App
from apps._recipe_models import (
    ITEM_ICON_SUFFIX, ITEMS_SUFFIX, RECIPES_ROUTE, ItemRegistryState, RecipeEdit, RecipeState, ResourceId,
)
from apps.minecraft import Minecraft, is_player_name, recipes
from node_auth import NodeApiScope
from .configs import config_errors
from .route_contracts import NodeAuthenticatedRouteService

if TYPE_CHECKING:
    from _manager import App_Manager

log = logging.getLogger(__name__)
_PACK_SCRIPT = recipes.SCRIPT_PATH.relative_to("kubejs").as_posix()
_UNAVAILABLE = "Recipes require Minecraft with KubeJS enabled."


def supports_minecraft_recipes(app: App) -> bool:
    return isinstance(app, Minecraft) and bool(app.mods_with_kubejs())


def _registry(app: Minecraft) -> ItemRegistryState:
    if not supports_minecraft_recipes(app):
        raise HTTPException(404, _UNAVAILABLE)
    return recipes.registry_state(app)


def _item_icon(app: Minecraft, item_id: str) -> Response:
    mods = app.mods_with_kubejs()
    if not mods:
        raise HTTPException(404, _UNAVAILABLE)
    content = app.item_icons.read(item_id, (mod.path for mod in mods))
    if content is not None:
        return Response(content, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})
    return Response(
        content=_placeholder_svg(item_id),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=60"},
    )


def _placeholder_svg(item_id: str) -> str:
    item_tail = item_id.partition(":")[2].rpartition("/")[2]
    condensed_tail: str = "".join(character for character in item_tail if character.isalnum())
    badge_text: str = (condensed_tail[:2] or "??").upper()
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Minecraft item icon">'
        '<rect width="64" height="64" fill="#0b0b10"/>'
        '<rect x="3" y="3" width="58" height="58" fill="#17171f" stroke="#52525b" stroke-width="2"/>'
        '<rect x="7" y="7" width="50" height="50" fill="#1f1a2b" stroke="#8b5cf6" stroke-opacity="0.42"/>'
        f'<text x="32" y="38" fill="#ede9fe" font-size="18" font-family="monospace" text-anchor="middle">{badge_text}</text>'
        "</svg>"
    )


def register_recipe_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    manager: Callable[[], "App_Manager"], acl: Callable[[], Access_Control], client_pack_lock: Callable[[str], asyncio.Lock],
    invalidate: Callable[[App], None], api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}{RECIPES_ROUTE}", route_class=PrivateFormRoute)
    assets = APIRouter()

    def minecraft(app_name: str) -> Minecraft:
        app = resolve_app(app_name)
        if not isinstance(app, Minecraft):
            raise HTTPException(404, _UNAVAILABLE)
        return app

    def state(app: Minecraft, actor: int | None, edit: RecipeEdit | None = None) -> recipes.RecipeResult:
        status = app.kubejs_recipe_support_status()
        if status is None:
            raise HTTPException(404, _UNAVAILABLE)
        can_manage = actor is not None and acl().can(actor, RECIPE_WRITE_ACCESS)
        username = None
        if actor is not None and can_manage:
            alias = identity.Name_Cache().get_game_alias(actor, "minecraft")
            if alias and is_player_name(alias):
                username = alias
        return recipes.recipe_state(app, status, can_manage=can_manage, username=username, edit=edit)

    @router.get("")
    async def read(request: Request, app_name: str) -> RecipeState:
        context = auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        actor = auth.resolve_actor_if_available(context).actor_user_id
        with config_errors():
            return (await run_blocking(state, minecraft(app_name), actor)).state

    def commit(app: Minecraft, actor: int, edit: RecipeEdit) -> RecipeState:
        with manager().instance_maintenance(app):
            saved, script_changed = state(app, actor, edit)
            if not script_changed and saved.revision == edit.expected_revision:
                return saved
            audit_log(
                "minecraft.recipes_updated", node_name=auth.node_name, app_name=app.name, actor_user_id=actor,
                action=edit.action, required_level=RECIPE_WRITE_ACCESS.name,
            )
            if script_changed and _PACK_SCRIPT not in app.cfg.client_pack_excluded_kubejs_scripts:
                try:
                    invalidate(app)
                except (OSError, ValueError, RuntimeError):
                    log.exception("Client pack tracking failed after saving recipes for %s", app.name)
                    return saved.model_copy(update={
                        "warning": "Recipes saved, but client-pack tracking failed. Check the pack before publishing.",
                    })
            return saved

    @router.post("")
    async def save(request: Request, app_name: str, payload: RecipeEdit) -> RecipeState:
        context = auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.APP_MANAGE,))
        actor = auth.require_actor(context).require_actor_user_id()
        app = minecraft(app_name)
        async with client_pack_lock(app.name):
            with config_errors():
                return await run_blocking_owned(commit, app, actor, payload)

    @router.get(ITEMS_SUFFIX)
    async def items(request: Request, app_name: str) -> ItemRegistryState:
        auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        with config_errors():
            return await run_blocking(_registry, minecraft(app_name))

    @assets.get(ITEM_ICON_SUFFIX)
    async def icon(request: Request, app_name: str, item_id: ResourceId) -> Response:
        auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        with config_errors():
            return await run_blocking(_item_icon, minecraft(app_name), item_id)

    router.include_router(assets)
    api.include_router(router)
