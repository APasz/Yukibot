"""Authenticated workspace property edits and reviewed profile migrations."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError

from apps._profile_models import (
    ProfileInventory,
    ProfileMigrationExecution,
    ProfileMigrationPreview,
    ProfileMigrationRequest,
    ProfileMigrationResult,
)

from .browser import BrowserFormRoute, no_browser_cache, require_same_origin
from .workspace_shell import PropertyCommand, PropertyConfiguration, PropertyEdit, PropertyResult, PropertySnapshot

if TYPE_CHECKING:
    from web_dash.app_properties import ModWebPropertiesMixin


class _PropertiesRoute(BrowserFormRoute):
    def validation_detail(self, error: RequestValidationError) -> object:
        # Invalid union discriminators can include the submitted tag in the message.
        if self.operation_id == "instance_action":
            return "Invalid instance action."
        return super().validation_detail(error)


def create_properties_router(backend: "ModWebPropertiesMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/workspace/{node_name}/{app_name}",
        tags=["properties"],
        route_class=_PropertiesRoute,
        dependencies=[Depends(no_browser_cache)],
    )
    write = [Depends(require_same_origin)]

    def service() -> "ModWebPropertiesMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/properties", operation_id="instance_properties")
    async def properties(request: Request, node_name: str, app_name: str) -> PropertyConfiguration:
        return await service().instance_properties(request, node_name, app_name)

    @router.put("/properties", operation_id="save_instance_properties", dependencies=write)
    async def save(request: Request, node_name: str, app_name: str, payload: PropertyEdit) -> PropertySnapshot:
        return await service().save_instance_properties(request, node_name, app_name, payload)

    @router.post("/actions", operation_id="instance_action", dependencies=write)
    async def action(request: Request, node_name: str, app_name: str, payload: PropertyCommand) -> PropertyResult:
        return await service().instance_action(request, node_name, app_name, payload)

    @router.get("/profiles", operation_id="instance_profiles")
    async def profiles(request: Request, node_name: str, app_name: str) -> ProfileInventory:
        return await service().instance_profiles(request, node_name, app_name, ProfileInventory)

    @router.post("/profiles/preview", operation_id="preview_profile_migration", dependencies=write)
    async def preview(
        request: Request,
        node_name: str,
        app_name: str,
        payload: ProfileMigrationRequest,
    ) -> ProfileMigrationPreview:
        return await service().instance_profiles(request, node_name, app_name, ProfileMigrationPreview, payload)

    @router.post("/profiles/migrate", operation_id="execute_profile_migration", dependencies=write)
    async def migrate(
        request: Request,
        node_name: str,
        app_name: str,
        payload: ProfileMigrationExecution,
    ) -> ProfileMigrationResult:
        return await service().instance_profiles(request, node_name, app_name, ProfileMigrationResult, payload)

    return router
