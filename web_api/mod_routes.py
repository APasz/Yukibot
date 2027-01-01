"""Browser API for the per-instance Mods panel."""

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from apps._launcher_models import (
    LauncherLookup,
    LauncherPreview,
    MetadataApply,
    MetadataCancel,
    MetadataJobQuery,
    MetadataJobResponse,
    MetadataJobStatus,
    MetadataPath,
    MetadataScan,
)
from apps._mod_models import ModPlacement, ModSourceKind
from apps._mod_workspace import (
    FactorioModApply,
    FactorioModLookup,
    FactorioModPreview,
    FactorioModSelection,
    FactorioModVersions,
    FactorioPortalPath,
    ModBatch,
    ModCompatibilityEdit,
    ModEdit,
    ModOutcome,
    ModPackChoices,
    ModPackEdit,
    ModPackPreview,
    ModPackSaved,
    ModPackSelection,
    ModPublished,
    ModPublishRequest,
    ModRefreshed,
    ModRequest,
    ModResults,
    ModSelection,
    ModSubstituteOptions,
    ModUploadDiscarded,
    ModUploadResult,
    NodeModUploadPreview,
    NodeModUploadSelection,
    UploadId,
    WorkshopEdit,
    WorkshopSaved,
)

from .browser import (
    MULTIPART_UPLOAD,
    WORKSPACE_UPLOAD_SUFFIX,
    MODS_PREFIX,
    BrowserFormRoute,
    EventStream,
    no_browser_cache,
    require_same_origin,
)
from .mod_models import ModListOptions, ModPackConflict, ModPackDetails, ModPackDraft, ModPackPublication, ModPanelFeed

if TYPE_CHECKING:
    from web_dash.app_mods import ModWebModsMixin


def create_mod_router(backend: "ModWebModsMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix=MODS_PREFIX, tags=["mods"], route_class=BrowserFormRoute, dependencies=[Depends(no_browser_cache)]
    )
    write = [Depends(require_same_origin)]
    pack_conflicts: dict[int | str, dict[str, type[ModPackConflict]]] = {409: {"model": ModPackConflict}}

    def service() -> "ModWebModsMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/catalogue", operation_id="workspace_mods")
    async def catalogue(request: Request, node_name: str, app_name: str, known: str | None = None) -> ModPanelFeed:
        return await service().catalogue(request, node_name, app_name, known)

    @router.get("/pack", operation_id="workspace_mod_pack_details")
    async def pack_details(request: Request, node_name: str, app_name: str) -> ModPackDetails:
        return await service().mod_pack_details(request, node_name, app_name)

    @router.get("/list", operation_id="workspace_mod_list")
    async def mod_list(
        request: Request, node_name: str, app_name: str, options: Annotated[ModListOptions, Query()]
    ) -> str:
        return await service().mod_list_text(request, node_name, app_name, options)

    @router.get("/events", include_in_schema=False)
    async def events(request: Request, node_name: str, app_name: str, known: str | None = None) -> EventStream:
        user, node = await service().workspace_access(request, node_name)
        return EventStream(request, service().mod_events(request, node, app_name, user, known))

    @router.post(f"/{FactorioPortalPath.VERSIONS}", operation_id="workspace_factorio_mod_versions", dependencies=write)
    async def factorio_versions(
        request: Request, node_name: str, app_name: str, payload: FactorioModLookup,
    ) -> FactorioModVersions:
        return await service().mod_command(
            request, node_name, app_name, FactorioPortalPath.VERSIONS, FactorioModVersions, payload, read_only=True,
        )

    @router.post(f"/{FactorioPortalPath.PREVIEW}", operation_id="workspace_factorio_mod_preview", dependencies=write)
    async def factorio_preview(
        request: Request, node_name: str, app_name: str, payload: FactorioModSelection,
    ) -> FactorioModPreview:
        return await service().mod_command(
            request, node_name, app_name, FactorioPortalPath.PREVIEW, FactorioModPreview, payload, read_only=True,
        )

    @router.post(f"/{FactorioPortalPath.APPLY}", operation_id="workspace_factorio_mod_apply", dependencies=write)
    async def factorio_apply(
        request: Request, node_name: str, app_name: str, payload: FactorioModApply,
    ) -> ModUploadResult:
        return await service().mod_command(
            request, node_name, app_name, FactorioPortalPath.APPLY, ModUploadResult, payload,
        )

    @router.post(f"/{MetadataPath.PREVIEW}", operation_id="workspace_metadata_preview", dependencies=write)
    async def metadata_preview(
        request: Request, node_name: str, app_name: str, payload: LauncherLookup,
    ) -> LauncherPreview:
        return await service().metadata_command(request, node_name, app_name, MetadataPath.PREVIEW, LauncherPreview, payload)

    @router.post(f"/{MetadataPath.DISCOVER}", operation_id="workspace_metadata_discover", dependencies=write)
    async def metadata_discover(
        request: Request, node_name: str, app_name: str, payload: MetadataScan,
    ) -> MetadataJobStatus:
        return await service().metadata_command(request, node_name, app_name, MetadataPath.DISCOVER, MetadataJobStatus, payload)

    @router.post(f"/{MetadataPath.APPLY}", operation_id="workspace_metadata_apply", dependencies=write)
    async def metadata_apply(
        request: Request, node_name: str, app_name: str, payload: MetadataApply,
    ) -> MetadataJobStatus:
        return await service().metadata_command(request, node_name, app_name, MetadataPath.APPLY, MetadataJobStatus, payload)

    @router.post(f"/{MetadataPath.JOB}", operation_id="workspace_metadata_job", dependencies=write)
    async def metadata_job(
        request: Request, node_name: str, app_name: str, payload: MetadataJobQuery,
    ) -> MetadataJobResponse:
        return await service().metadata_command(request, node_name, app_name, MetadataPath.JOB, MetadataJobResponse, payload)

    @router.post(f"/{MetadataPath.CANCEL}", operation_id="workspace_metadata_cancel", dependencies=write)
    async def metadata_cancel(
        request: Request, node_name: str, app_name: str, payload: MetadataCancel,
    ) -> MetadataJobStatus:
        return await service().metadata_command(request, node_name, app_name, MetadataPath.CANCEL, MetadataJobStatus, payload)

    @router.post("/batch", operation_id="workspace_mod_batch", dependencies=write)
    async def batch(request: Request, node_name: str, app_name: str, payload: ModBatch) -> ModResults:
        return await service().mod_command(request, node_name, app_name, "batch", ModResults, payload)

    @router.put("/edit", operation_id="workspace_edit_mod", dependencies=write)
    async def edit(request: Request, node_name: str, app_name: str, payload: ModEdit) -> ModOutcome:
        return await service().mod_command(request, node_name, app_name, "edit", ModOutcome, payload, method="PUT")

    @router.put("/workshop", operation_id="workspace_edit_workshop", dependencies=write)
    async def workshop(request: Request, node_name: str, app_name: str, payload: WorkshopEdit) -> WorkshopSaved:
        from _security import WORKSHOP_WRITE_ACCESS

        return await service().mod_command(
            request, node_name, app_name, "workshop", WorkshopSaved, payload, method="PUT", level=WORKSHOP_WRITE_ACCESS,
        )

    @router.post("/compatibility/substitutes", operation_id="workspace_mod_substitutes", dependencies=write)
    async def substitutes(request: Request, node_name: str, app_name: str, payload: ModRequest) -> ModSubstituteOptions:
        from _security import Power_Level

        return await service().mod_command(
            request, node_name, app_name, "compatibility/substitutes", ModSubstituteOptions, payload,
            level=Power_Level.admin, read_only=True,
        )

    @router.put("/compatibility", operation_id="workspace_mod_compatibility", dependencies=write)
    async def compatibility(
        request: Request, node_name: str, app_name: str, payload: ModCompatibilityEdit,
    ) -> ModPackSaved:
        from _security import Power_Level

        return await service().mod_command(
            request, node_name, app_name, "compatibility", ModPackSaved, payload, method="PUT", level=Power_Level.admin,
        )

    @router.put("/pack", operation_id="workspace_save_client_pack", dependencies=write)
    async def configure_pack(request: Request, node_name: str, app_name: str, payload: ModPackEdit) -> ModPackSaved:
        from _security import Power_Level

        return await service().mod_command(
            request,
            node_name,
            app_name,
            "pack",
            ModPackSaved,
            payload,
            method="PUT",
            level=Power_Level.admin,
        )

    @router.put("/pack/draft", operation_id="workspace_save_client_pack_draft", dependencies=write, responses=pack_conflicts)
    async def save_draft(request: Request, node_name: str, app_name: str, payload: ModPackDraft) -> ModPackDraft:
        return await service().save_pack_draft(request, node_name, app_name, payload)

    @router.post("/pack/selection", operation_id="workspace_client_pack_selection", dependencies=write)
    async def pack_selection(request: Request, node_name: str, app_name: str, payload: ModPackChoices) -> ModPackSelection:
        from _security import Power_Level

        return await service().mod_command(
            request, node_name, app_name, "pack/selection", ModPackSelection, payload,
            level=Power_Level.visitor, read_only=True,
        )

    @router.post("/pack/preview", operation_id="workspace_preview_client_pack", dependencies=write)
    async def preview_pack(request: Request, node_name: str, app_name: str, payload: ModPublishRequest) -> ModPackPreview:
        from _security import Power_Level

        return await service().mod_command(
            request, node_name, app_name, "pack/preview", ModPackPreview, payload, level=Power_Level.admin, read_only=True,
        )

    @router.post("/publish", operation_id="workspace_publish_client_pack", dependencies=write, responses=pack_conflicts)
    async def publish(request: Request, node_name: str, app_name: str, payload: ModPackPublication) -> ModPublished:
        return await service().publish_pack(request, node_name, app_name, payload)

    @router.post("/sources/{source}/refresh", operation_id="workspace_refresh_mod_source", dependencies=write)
    async def refresh(request: Request, node_name: str, app_name: str, source: ModSourceKind) -> ModRefreshed:
        from _security import Power_Level

        return await service().mod_command(
            request,
            node_name,
            app_name,
            f"sources/{source.value}/refresh",
            ModRefreshed,
            level=Power_Level.sudo,
        )

    @router.post("/archive", operation_id="workspace_mod_archive", dependencies=write, response_class=Response)
    async def archive(request: Request, node_name: str, app_name: str, payload: ModSelection) -> Response:
        return await service().mod_archive(request, node_name, app_name, payload)

    @router.post(
        WORKSPACE_UPLOAD_SUFFIX,
        operation_id="workspace_mod_upload",
        dependencies=write,
        openapi_extra=MULTIPART_UPLOAD,
    )
    async def upload(
        request: Request,
        node_name: str,
        app_name: str,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        inspect: bool = False,
    ) -> NodeModUploadPreview | ModUploadResult:
        return await service().stream_mod_upload(request, node_name, app_name, placement, inspect=inspect)

    @router.post("/upload/{upload_id}/apply", operation_id="workspace_install_mods", dependencies=write)
    async def install(
        request: Request,
        node_name: str,
        app_name: str,
        upload_id: UploadId,
        payload: NodeModUploadSelection,
    ) -> ModUploadResult:
        return await service().mod_command(
            request,
            node_name,
            app_name,
            f"upload/{upload_id}/apply",
            ModUploadResult,
            payload,
        )

    @router.post("/upload/{upload_id}/discard", operation_id="workspace_discard_upload", dependencies=write)
    async def discard(request: Request, node_name: str, app_name: str, upload_id: UploadId) -> ModUploadDiscarded:
        return await service().mod_command(
            request,
            node_name,
            app_name,
            f"upload/{upload_id}/discard",
            ModUploadDiscarded,
        )

    return router
