"""Administrative directory. Only the authenticated session supplies the actor."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel

from _json_data import MAX_SAFE_INTEGER
from profile_models import DirectoryQuery, HistoryQuery, ProfileChange, ProfileHistory, UserDirectory

from .browser import FRONTEND_ROOT, BrowserIdentity, frontend_page, no_browser_cache, require_same_origin
from .frontend_assets import PageAssets


class UsersBackend(Protocol):
    def browser_identity(self, request: Request) -> BrowserIdentity: ...
    def user_directory(self, query: DirectoryQuery) -> UserDirectory: ...
    def profile_history(self, query: HistoryQuery) -> list[ProfileHistory]: ...


class UsersPage(BaseModel):
    identity: BrowserIdentity
    directory: UserDirectory


def create_users_router(backend: UsersBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT) -> APIRouter:
    router = APIRouter(tags=["users"], dependencies=[Depends(no_browser_cache)])
    assets = PageAssets("Users", "/api/users")

    def service() -> UsersBackend:
        if backend is None:
            raise RuntimeError("Users backend is not configured.")
        return backend

    def admin(request: Request) -> BrowserIdentity:
        identity = service().browser_identity(request)
        if not identity.is_admin:
            raise HTTPException(403, "Admin access is required.")
        return identity

    @router.get("/users", response_model=None, include_in_schema=False)
    @router.get("/mod-web/users", response_model=None, include_in_schema=False)
    def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(request, authorize=admin, title="Users", assets=assets, frontend_root=frontend_root)

    def call[T, R](operation: Callable[[T], R], query: T) -> R:
        try:
            return operation(query)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "Cannot reach Yuki. Try again.") from exc

    @router.get("/api/users", operation_id="list_users")
    def directory(request: Request) -> UsersPage:
        viewer = admin(request)
        users = call(service().user_directory, DirectoryQuery(actor=int(viewer.user_id)))
        return UsersPage(identity=viewer, directory=users)

    @router.post("/api/users", operation_id="update_user")
    def update(request: Request, change: ProfileChange) -> UserDirectory:
        require_same_origin(request)
        viewer = admin(request)
        return call(service().user_directory, DirectoryQuery(actor=int(viewer.user_id), change=change))

    @router.get("/api/users/{profile_id}/history", operation_id="user_history")
    def history(request: Request, profile_id: int) -> list[ProfileHistory]:
        viewer = admin(request)
        if not 1 <= profile_id <= MAX_SAFE_INTEGER:
            raise HTTPException(422, "Invalid profile ID.")
        return call(service().profile_history, HistoryQuery(actor=int(viewer.user_id), profile_id=profile_id))

    return router
