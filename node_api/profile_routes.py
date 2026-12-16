"""Authenticated preview and execution of 7D2D profile migrations."""

from collections.abc import Callable
from typing import Any

from fastapi import Request

from apps._app import App
from apps.sevendays.profiles import ProfileMigrationExecution, ProfileMigrationRequest
from _audit import audit_log
from node_auth import NodeApiScope
from .app_operations import NodeAppOperationsService
from .route_contracts import NodeAuthenticatedRouteService


def register_profile_routes(
    nicegui_app: Any, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    operations: NodeAppOperationsService, api_prefix: str,
) -> None:
    def actor(request: Request, token: str | None, app_name: str) -> int:
        context = auth.require_access(
            request, token, app_name=app_name, scopes=(NodeApiScope.SAVES_WRITE, NodeApiScope.CONFIGS_WRITE),
        )
        return auth.require_actor(context).require_actor_user_id()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/sevendays/profiles")
    async def inventory(app_name: str, request: Request, access_token: str | None = None) -> dict[str, object]:
        actor_user_id = actor(request, access_token, app_name)
        result = await operations.player_profiles(app=resolve_app(app_name), actor_user_id=actor_user_id)
        return result.model_dump(mode="json")

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/sevendays/profiles/preview")
    async def preview(
        app_name: str, payload: ProfileMigrationRequest, request: Request, access_token: str | None = None,
    ) -> dict[str, object]:
        actor_user_id = actor(request, access_token, app_name)
        result = await operations.preview_player_profiles(
            app=resolve_app(app_name), actor_user_id=actor_user_id, migration=payload,
        )
        return result.model_dump(mode="json")

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/sevendays/profiles/migrate")
    async def migrate(
        app_name: str, payload: ProfileMigrationExecution, request: Request, access_token: str | None = None,
    ) -> dict[str, object]:
        actor_user_id = actor(request, access_token, app_name)
        result = await operations.migrate_player_profiles(
            app=resolve_app(app_name), actor_user_id=actor_user_id, execution=payload,
        )
        audit_log(
            "sevendays.profiles.migrated", node_name=auth.node_name, app_name=app_name,
            actor_user_id=actor_user_id, profiles=result.profile_count, saves=result.save_count,
            target_backend=payload.migration.target_backend.value, backup=result.backup_path,
        )
        return result.model_dump(mode="json")
