"""Typed same-origin Configs endpoints. The browser never receives a node token."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response

from apps._config_models import (
    ConfigCatalogue, ConfigCreate, ConfigDeleted, ConfigDocument, ConfigId, ConfigRead, ConfigRootId,
    ConfigSelection, ConfigWrite, NodeFactorioModSettings,
)
from .browser import (
    CONFIGS_PREFIX, MOD_SETTINGS_UPLOAD, SINGLE_FILE_UPLOAD, BrowserFormRoute, no_browser_cache, require_same_origin,
)

if TYPE_CHECKING:
    from web_dash.app_configs import ModWebConfigsMixin


def create_config_router(backend: "ModWebConfigsMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix=CONFIGS_PREFIX, tags=["configs"], route_class=BrowserFormRoute, dependencies=[Depends(no_browser_cache)],
    )
    write = [Depends(require_same_origin)]

    def service() -> "ModWebConfigsMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/catalogue", operation_id="workspace_configs")
    async def catalogue(request: Request, node_name: str, app_name: str) -> ConfigCatalogue:
        return await service().config_request(request, node_name, app_name, "catalogue", ConfigCatalogue)

    @router.get("/file", operation_id="workspace_read_config")
    async def read(request: Request, node_name: str, app_name: str, file_id: ConfigId) -> ConfigDocument:
        return await service().config_request(request, node_name, app_name, ConfigRead(id=file_id), ConfigDocument)

    @router.post("/write", operation_id="workspace_write_config", dependencies=write)
    async def update(request: Request, node_name: str, app_name: str, payload: ConfigWrite) -> ConfigDocument:
        return await service().config_request(request, node_name, app_name, payload, ConfigDocument)

    @router.post("/create", operation_id="workspace_create_config", dependencies=write)
    async def create(request: Request, node_name: str, app_name: str, payload: ConfigCreate) -> ConfigDocument:
        return await service().config_request(request, node_name, app_name, payload, ConfigDocument)

    @router.post("/delete", operation_id="workspace_delete_config", dependencies=write)
    async def delete(request: Request, node_name: str, app_name: str, payload: ConfigSelection) -> ConfigDeleted:
        return await service().config_request(request, node_name, app_name, payload, ConfigDeleted)

    @router.get("/download", operation_id="workspace_download_config", response_class=Response)
    async def download(
        request: Request, node_name: str, app_name: str, root_id: ConfigRootId, relative_path: ConfigId | None = None,
    ) -> Response:
        query = {"root_id": root_id}
        if relative_path is not None:
            query["relative_path"] = relative_path
        return await service().config_download(request, node_name, app_name, target="configs/download", query=query)

    @router.get("/mod-settings", operation_id="workspace_factorio_mod_settings")
    async def mod_settings(request: Request, node_name: str, app_name: str) -> NodeFactorioModSettings:
        return await service().config_request(request, node_name, app_name, "mod-settings", NodeFactorioModSettings)

    @router.get("/mod-settings/download", operation_id="workspace_download_mod_settings", response_class=Response)
    async def download_mod_settings(request: Request, node_name: str, app_name: str) -> Response:
        return await service().config_download(
            request, node_name, app_name, target="factorio/mod-settings/download", query={},
        )

    @router.post(
        MOD_SETTINGS_UPLOAD, operation_id="workspace_upload_mod_settings", dependencies=write,
        openapi_extra=SINGLE_FILE_UPLOAD,
    )
    async def upload_mod_settings(request: Request, node_name: str, app_name: str) -> NodeFactorioModSettings:
        return await service().config_mod_settings_upload(request, node_name, app_name)

    @router.post("/mod-settings/reset", operation_id="workspace_reset_mod_settings", dependencies=write)
    async def reset_mod_settings(request: Request, node_name: str, app_name: str) -> NodeFactorioModSettings:
        return await service().config_request(request, node_name, app_name, "reset-mod-settings", NodeFactorioModSettings)

    return router
