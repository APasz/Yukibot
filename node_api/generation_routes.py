"""Factorio Generation. Only a reviewed replacement or a sparse edit can write files."""

import asyncio
import secrets
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from weakref import ref

from fastapi import APIRouter, FastAPI, HTTPException, Request

from _api_forms import PrivateFormRoute
from _async_utils import run_blocking, run_on_loop, wait_with_deferred_cancellation
from _audit import audit_log
from apps._app import App
from apps._generation_models import (
    GENERATION_ROUTE, GenerationApply, GenerationPath, GenerationPreview, GenerationSelection,
    GenerationState, GenerationUpdate, MapExchangeConsent, MapExchangeImport, MapExchangeSelection, MapExchangeString,
    PreviewSource,
)
from apps.factorio import FACTORIO_GENERATION_ACCESS_LEVEL, Factorio
from apps.factorio.generation import (
    GenerationReplacement, check_generation_revision, generation_state, preview_files, save_generation,
)
from apps.factorio.map_exchange import FactorioMapExchangeData, MapExchangeConsentRequired
from node_auth import NodeApiScope
from .configs import config_errors
from .route_contracts import NodeAuthenticatedRouteService

if TYPE_CHECKING:
    from _manager import App_Manager

_PREVIEW_LIFETIME = timedelta(minutes=15)
_MAX_PREVIEWS = 16
_APPLY_EVENTS: dict[PreviewSource, str] = {
    "exchange": "factorio.map_exchange_imported",
    "running-world": "factorio.running_world_generation_synced",
    "repair": "factorio.generation_repaired",
}


@dataclass(frozen=True, slots=True)
class _Replacement(GenerationReplacement):
    app: ref[Factorio]
    actor: int
    source: PreviewSource
    expires_at: datetime


def register_generation_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    manager: Callable[[], "App_Manager"], invalidate: Callable[[str], None], api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}{GENERATION_ROUTE}", route_class=PrivateFormRoute)
    # Owned by the API loop. Keep only the exact replacement text, never a live game or its RCON connection.
    pending: dict[str, _Replacement] = {}

    async def access(request: Request, app_name: str, *, write: bool) -> tuple[Factorio, int]:
        scope = NodeApiScope.CONFIGS_WRITE if write else NodeApiScope.CONFIGS_READ
        context = auth.require_access(request, None, app_name=app_name, scopes=(scope,))
        actor = auth.require_actor(await auth.require_actor_level(context, FACTORIO_GENERATION_ACCESS_LEVEL))
        app = resolve_app(app_name)
        if not isinstance(app, Factorio):
            raise HTTPException(404, "Generation is only available for Factorio.")
        return app, actor.require_actor_user_id()

    async def commit(app: Factorio, actor: int, change: GenerationUpdate | _Replacement) -> GenerationState:
        def write() -> GenerationState:
            with manager().instance_maintenance(app):
                return save_generation(app, change)

        with config_errors():
            task = asyncio.create_task(run_blocking(write))
            cancelled = await wait_with_deferred_cancellation(task)
        invalidate(app.name)
        event = _APPLY_EVENTS[change.source] if isinstance(change, _Replacement) else "factorio.generation_updated"
        audit_log(
            event, actor_user_id=actor, node_name=auth.node_name, app_name=app.name,
            required_level=FACTORIO_GENERATION_ACCESS_LEVEL.name,
        )
        if cancelled:
            raise asyncio.CancelledError
        return task.result()

    @router.get(GenerationPath.SETTINGS)
    async def state(request: Request, app_name: str) -> GenerationState:
        app, _ = await access(request, app_name, write=False)
        return await run_blocking(generation_state, app)

    @router.post(GenerationPath.SETTINGS)
    async def update(request: Request, app_name: str, payload: GenerationUpdate) -> GenerationState:
        app, actor = await access(request, app_name, write=True)
        return await commit(app, actor, payload)

    async def exchange[T](app: Factorio, operation: Callable[[], Coroutine[object, object, T]]) -> T:
        owner = manager()
        try:
            # An offline parser also needs the installed binary to remain stable until it exits.
            with owner.instance_maintenance(app):
                return await run_on_loop(owner.runtime_loop, operation)
        except MapExchangeConsentRequired as exc:
            raise HTTPException(428, str(exc)) from None

    async def export_string(request: Request, app_name: str, consent: MapExchangeConsent | None) -> MapExchangeString:
        app, _ = await access(request, app_name, write=consent is not None)
        with config_errors():
            text = await exchange(app, lambda: app.export_map_exchange_string(
                allow_disabling_achievements=consent is not None and consent.allow_disabling_achievements,
            ))
            return MapExchangeString(map_exchange_string=text)

    @router.get(GenerationPath.EXCHANGE)
    async def export(request: Request, app_name: str) -> MapExchangeString:
        return await export_string(request, app_name, None)

    @router.post(GenerationPath.EXPORT)
    async def export_live(request: Request, app_name: str, payload: MapExchangeConsent) -> MapExchangeString:
        return await export_string(request, app_name, payload)

    async def preview(
        request: Request, app_name: str, payload: GenerationSelection, path: GenerationPath,
    ) -> GenerationPreview:
        app, actor = await access(request, app_name, write=True)

        async def parse(selection: MapExchangeSelection) -> FactorioMapExchangeData:
            text = (
                selection.map_exchange_string if isinstance(selection, MapExchangeImport)
                else await app.running_map_exchange_string()
            )
            return await app.import_map_exchange_string(
                text, allow_disabling_achievements=selection.allow_disabling_achievements,
            )

        with config_errors():
            parsed = None
            if isinstance(payload, MapExchangeSelection):
                # Do not hold the storage reservation over the game round trip.
                await run_blocking(check_generation_revision, app, payload.revision)
                parsed = await exchange(app, lambda: parse(payload))
            before, after = await run_blocking(preview_files, app, payload.revision, parsed)

        now = datetime.now(UTC)
        while pending:
            first = next(iter(pending))
            if len(pending) < _MAX_PREVIEWS and pending[first].expires_at > now:
                break
            del pending[first]
        preview_id = secrets.token_hex(16)
        source = path.preview_source
        expires = now + _PREVIEW_LIFETIME
        pending[preview_id] = _Replacement(
            revision=payload.revision, files=after, app=ref(app), actor=actor, source=source, expires_at=expires,
        )
        return GenerationPreview(
            app_name=app.name, preview_id=preview_id, source=source, expires_at=expires, revision=payload.revision,
            before=before, after=after,
        )

    @router.post(GenerationPath.EXCHANGE)
    async def preview_exchange(request: Request, app_name: str, payload: MapExchangeImport) -> GenerationPreview:
        return await preview(request, app_name, payload, GenerationPath.EXCHANGE)

    @router.post(GenerationPath.RUNNING_WORLD)
    async def preview_running_world(request: Request, app_name: str, payload: MapExchangeSelection) -> GenerationPreview:
        return await preview(request, app_name, payload, GenerationPath.RUNNING_WORLD)

    @router.post(GenerationPath.REPAIR)
    async def preview_repair(request: Request, app_name: str, payload: GenerationSelection) -> GenerationPreview:
        return await preview(request, app_name, payload, GenerationPath.REPAIR)

    @router.post(GenerationPath.APPLY)
    async def apply(request: Request, app_name: str, payload: GenerationApply) -> GenerationState:
        app, actor = await access(request, app_name, write=True)
        saved = pending.get(payload.preview_id)
        if saved is None or saved.app() is not app or saved.actor != actor or saved.expires_at <= datetime.now(UTC):
            raise HTTPException(410, "Preview unavailable. Preview the replacement again.")
        if saved.revision != payload.revision:
            raise HTTPException(412, "The preview belongs to another revision. Reload Generation.")
        # Claim before yielding so a repeated submission cannot apply the same preview twice.
        del pending[payload.preview_id]
        return await commit(app, actor, saved)

    api.include_router(router)
