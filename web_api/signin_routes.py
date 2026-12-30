"""Public sign-in pages and their read-only browser contracts."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

from .browser import (
    FRONTEND_ROOT,
    SIGN_IN_PATH,
    BROWSER_NO_STORE_HEADERS,
    BrowserDeployment,
    BrowserUtilityLink,
    frontend_page,
    no_browser_cache,
    safe_next_path,
)
from .frontend_assets import PageAssets


class SignInAdministrator(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    display_name: str
    avatar_uri: str | None = None


class SignInAdministratorGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    label: str
    administrators: tuple[SignInAdministrator, ...]


class SignInDevelopmentLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    label: str


class SignInInformationLink(BrowserUtilityLink):
    deployment: BrowserDeployment | None = None


class SignInConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: Literal["discord", "development", "unavailable"]
    next_path: str
    show_api_actions: bool = False
    development_levels: tuple[SignInDevelopmentLevel, ...] = ()
    administrator_groups: tuple[SignInAdministratorGroup, ...] = ()
    information_links: tuple[SignInInformationLink, ...]
    callback_url: str | None = None


type SignInNodeState = Literal["alive", "down", "checking", "degraded"]


class SignInNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    label: str
    state: SignInNodeState
    avatar_uri: str


def create_signin_router(
    signed_in: Callable[[Request], bool] | None = None,
    configuration: Callable[[str], SignInConfiguration] | None = None,
    nodes: Callable[[], Awaitable[tuple[SignInNode, ...]]] | None = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["sign-in"], dependencies=[Depends(no_browser_cache)])

    def config_query(request: Request) -> str | None:
        # Keep user-supplied return destinations out of preload headers.
        return None if "next_path" in request.query_params else "next_path=%2F"

    assets = PageAssets("Signin", "/api/signin/config", config_query)

    @router.get(SIGN_IN_PATH, response_model=None, include_in_schema=False)
    def page(
        request: Request, next_path: str = "/"
    ) -> HTMLResponse | FileResponse | RedirectResponse:
        if signed_in is None:
            raise RuntimeError("Sign-in session lookup is not configured.")
        if signed_in(request):
            return RedirectResponse(
                safe_next_path(next_path),
                status_code=303,
                headers=BROWSER_NO_STORE_HEADERS,
            )
        return frontend_page(
            request, authorize=None, title="Sign-in", assets=assets, frontend_root=frontend_root
        )

    @router.get("/auth/error", response_model=None, include_in_schema=False)
    def error_page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request, authorize=None, title="Sign-in", assets=assets, frontend_root=frontend_root
        )

    @router.get(assets.config, operation_id="sign_in_configuration")
    def config(next_path: str = "/") -> SignInConfiguration:
        if configuration is None:
            raise RuntimeError("Sign-in configuration is not configured.")
        return configuration(safe_next_path(next_path))

    @router.get("/api/signin/nodes", operation_id="sign_in_nodes")
    async def node_statuses() -> tuple[SignInNode, ...]:
        # Existing node monitors belong to the application's event loop.
        if nodes is None:
            raise RuntimeError("Sign-in node status is not configured.")
        return await nodes()

    return router
