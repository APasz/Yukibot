"""Standalone mirrors page and authenticated management API."""

from pathlib import Path
from collections.abc import Callable, Coroutine
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from mirror_models import GitReferenceOption, MirrorError
from .browser import FRONTEND_ROOT, frontend_page, no_browser_cache, require_same_origin
from .frontend_assets import PageAssets
from .mirrors_models import (
    GitMirrorRequest,
    MirrorAction,
    MirrorBranchRequest,
    MirrorInspectionRequest,
    MirrorMutationResult,
    MirrorReferences,
    MirrorReferencesRequest,
    MirrorsConfiguration,
    MirrorSetup,
    MirrorUploadFields,
)


class MirrorsBackend(Protocol):
    def authorize_mirrors(self, request: Request) -> None: ...
    async def mirrors_configuration(self, request: Request) -> MirrorsConfiguration: ...
    async def inspect_mirror(
        self, request: Request, payload: MirrorInspectionRequest
    ) -> MirrorReferences: ...
    async def mirror_references(
        self, request: Request, source: MirrorReferencesRequest
    ) -> tuple[GitReferenceOption, ...]: ...
    async def create_git_mirror(
        self, request: Request, payload: GitMirrorRequest
    ) -> MirrorMutationResult: ...
    async def upload_mirror(
        self, request: Request, fields: MirrorUploadFields
    ) -> MirrorMutationResult: ...
    async def mirror_action(
        self, request: Request, project_id: str, payload: MirrorAction
    ) -> MirrorMutationResult: ...
    async def mirror_branches(
        self, request: Request, project_id: str
    ) -> MirrorReferences: ...
    async def track_mirror_branch(
        self, request: Request, project_id: str, payload: MirrorBranchRequest
    ) -> MirrorMutationResult: ...
    async def mirror_setup(self, request: Request, project_id: str) -> MirrorSetup: ...


def create_mirrors_router(
    backend: MirrorsBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    assets = PageAssets("Mirrors", "/api/mirrors/config")

    def service() -> MirrorsBackend:
        if backend is None:
            raise RuntimeError("Mirrors backend is not configured.")
        return backend

    class MirrorRoute(APIRoute):
        def get_route_handler(
            self,
        ) -> Callable[[Request], Coroutine[object, object, Response]]:
            handler = super().get_route_handler()

            async def guarded(request: Request) -> Response:
                try:
                    if request.url.path.startswith("/api/"):
                        service().authorize_mirrors(request)
                        if request.method != "GET":
                            require_same_origin(request)
                    return await handler(request)
                except RequestValidationError as error:
                    raise HTTPException(
                        422,
                        "Mirror request is invalid. Check the settings.",
                        headers={"Cache-Control": "no-store"},
                    ) from error
                except MirrorError as error:
                    raise HTTPException(
                        422, str(error), headers={"Cache-Control": "no-store"}
                    ) from error
                except HTTPException as error:
                    error.headers = {
                        **(error.headers or {}),
                        "Cache-Control": "no-store",
                    }
                    raise

            return guarded

    router = APIRouter(
        tags=["mirrors"],
        dependencies=[Depends(no_browser_cache)],
        route_class=MirrorRoute,
    )

    @router.get("/mod-web/mirrors", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=service().authorize_mirrors,
            title="Mirrors",
            assets=assets,
            frontend_root=frontend_root,
        )

    @router.get(assets.config, operation_id="mirrors_configuration")
    async def configuration(request: Request) -> MirrorsConfiguration:
        return await service().mirrors_configuration(request)

    @router.post("/api/mirrors/inspect", operation_id="inspect_mirror")
    async def inspect(
        request: Request, payload: MirrorInspectionRequest
    ) -> MirrorReferences:
        return await service().inspect_mirror(request, payload)

    @router.post("/api/mirrors/references", operation_id="mirror_references")
    async def references(
        request: Request, source: MirrorReferencesRequest
    ) -> tuple[GitReferenceOption, ...]:
        return await service().mirror_references(request, source)

    @router.post("/api/mirrors/git", operation_id="create_git_mirror")
    async def create_git(
        request: Request, payload: GitMirrorRequest
    ) -> MirrorMutationResult:
        return await service().create_git_mirror(request, payload)

    @router.post(
        "/api/mirrors/upload",
        operation_id="upload_mirror",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/zip": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            },
        },
    )
    async def upload(
        request: Request, fields: Annotated[MirrorUploadFields, Query()]
    ) -> MirrorMutationResult:
        """Stream the archive directly; metadata travels in bounded query fields."""
        return await service().upload_mirror(request, fields)

    @router.post(
        "/api/mirrors/projects/{project_id}/actions", operation_id="mirror_action"
    )
    async def action(
        request: Request, project_id: str, payload: MirrorAction
    ) -> MirrorMutationResult:
        return await service().mirror_action(request, project_id, payload)

    @router.get(
        "/api/mirrors/projects/{project_id}/branches", operation_id="mirror_branches"
    )
    async def branches(request: Request, project_id: str) -> MirrorReferences:
        return await service().mirror_branches(request, project_id)

    @router.put(
        "/api/mirrors/projects/{project_id}/branch", operation_id="track_mirror_branch"
    )
    async def track_branch(
        request: Request, project_id: str, payload: MirrorBranchRequest
    ) -> MirrorMutationResult:
        return await service().track_mirror_branch(request, project_id, payload)

    @router.get("/api/mirrors/projects/{project_id}/setup", operation_id="mirror_setup")
    async def setup(request: Request, project_id: str) -> MirrorSetup:
        return await service().mirror_setup(request, project_id)

    return router
