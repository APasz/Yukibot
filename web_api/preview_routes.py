"""Development-only previews of the standalone browser pages."""

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import Field, TypeAdapter

from .browser import BROWSER_NO_STORE_HEADERS, FRONTEND_ROOT, frontend_page, no_browser_cache
from .status_models import StatusPageConfiguration, StatusPageDocument
from .status_pages import insert_frontend_bootstrap, json_script, status_page_response

DEV_PREVIEWS_PATH = "/mod-web/dev/previews"
INLINE_PREVIEWS_PATH = "/mod-web/dev/inline-previews"
TOAST_PREVIEWS_PATH = "/mod-web/dev/toasts"
NOTIFICATION_PREVIEWS_PATH = "/mod-web/dev/notifications"
FRONTEND_PREVIEW_DOCUMENT_ID = "yukibot-frontend-preview"
HTTP_ERROR_PREVIEW_STATUSES = (
    HTTPStatus.BAD_REQUEST, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND,
    HTTPStatus.METHOD_NOT_ALLOWED, HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.CONFLICT, HTTPStatus.GONE,
    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, HTTPStatus.UNPROCESSABLE_ENTITY, HTTPStatus.TOO_MANY_REQUESTS,
    HTTPStatus.INTERNAL_SERVER_ERROR, HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
)


@dataclass(frozen=True, slots=True)
class ErrorPagePreview:
    label: str
    url: str
    page: StatusPageConfiguration
    kind: Literal["status"] = "status"


@dataclass(frozen=True, slots=True)
class SignInPagePreview:
    label: str
    url: str
    scenario: Literal["signin-oauth", "signin-setup"]
    kind: Literal["signin"] = "signin"


type FrontendFailurePhase = Literal["startup", "chunk", "render", "effect"]


@dataclass(frozen=True, slots=True)
class FrontendFailurePreview:
    label: str
    url: str
    phase: FrontendFailurePhase
    kind: Literal["frontend"] = "frontend"


type ErrorPreview = Annotated[ErrorPagePreview | SignInPagePreview | FrontendFailurePreview, Field(discriminator="kind")]

SIGN_IN_ERROR_PREVIEWS = (
    SignInPagePreview("Sign-in Unavailable", "/mod-web/dev/error/sign-in-unavailable", "signin-setup"),
    SignInPagePreview("OAuth Failure", "/mod-web/dev/error/oauth-failure", "signin-oauth"),
)
_FRONTEND_FAILURE_SCENARIOS: tuple[tuple[str, FrontendFailurePhase], ...] = (
    ("Frontend Startup", "startup"), ("Missing JavaScript Chunk", "chunk"),
    ("Frontend Render", "render"), ("Frontend Effect", "effect"),
)
FRONTEND_FAILURE_PREVIEWS = tuple(
    FrontendFailurePreview(label, f"/mod-web/dev/error/frontend-{phase}", phase)
    for label, phase in _FRONTEND_FAILURE_SCENARIOS
)
_FRONTEND_PREVIEW_ADAPTER = TypeAdapter(FrontendFailurePreview)


@dataclass(frozen=True, slots=True)
class DevPreviewConfiguration:
    errors: tuple[ErrorPreview, ...]
    inline_previews_href: str = INLINE_PREVIEWS_PATH
    toast_previews_href: str = NOTIFICATION_PREVIEWS_PATH


def require_dev_previews() -> None:
    import config

    if not config.INDEV:
        raise HTTPException(404, "Dev previews are not available.")


def create_preview_router(
    configuration: Callable[[], DevPreviewConfiguration] | None = None,
    *, frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_dev_previews), Depends(no_browser_cache)])

    @router.get(DEV_PREVIEWS_PATH, response_model=None, include_in_schema=False)
    @router.get(INLINE_PREVIEWS_PATH, response_model=None, include_in_schema=False)
    @router.get(NOTIFICATION_PREVIEWS_PATH, response_model=None, include_in_schema=False)
    def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request, authorize=None, title="Dev previews", frontend_root=frontend_root
        )

    @router.get("/api/dev/previews", operation_id="dev_preview_configuration")
    def preview_configuration() -> DevPreviewConfiguration:
        if configuration is None:
            raise RuntimeError("Dev preview configuration is not configured.")
        return configuration()

    @router.get("/mod-web/dev/error/config-failure", response_model=None, include_in_schema=False)
    def config_failure() -> RedirectResponse:
        return RedirectResponse(
            f"{TOAST_PREVIEWS_PATH}/config-failure", status_code=303, headers=BROWSER_NO_STORE_HEADERS
        )

    @router.get("/mod-web/dev/error/{preview_id}", response_model=None, include_in_schema=False)
    def error_page(preview_id: str, request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        available = preview_configuration()
        selected = next((preview for preview in available.errors if preview.url == request.url.path), None)
        if selected is None:
            raise HTTPException(404, f"Unknown error preview: {preview_id}")
        if isinstance(selected, SignInPagePreview):
            return RedirectResponse(
                f"{INLINE_PREVIEWS_PATH}?{urlencode({'frame': '1', 'scenario': selected.scenario})}",
                status_code=303, headers=BROWSER_NO_STORE_HEADERS,
            )
        if isinstance(selected, FrontendFailurePreview):
            response = page(request)
            if not isinstance(response, FileResponse):
                return response
            html = (frontend_root / "index.html").read_text(encoding="utf-8")
            bootstrap = json_script(FRONTEND_PREVIEW_DOCUMENT_ID, _FRONTEND_PREVIEW_ADAPTER.dump_json(selected).decode())
            return HTMLResponse(insert_frontend_bootstrap(html, bootstrap), headers=BROWSER_NO_STORE_HEADERS)
        return status_page_response(
            StatusPageDocument(page=selected.page, preview_href=DEV_PREVIEWS_PATH),
            status_code=200, frontend_root=frontend_root,
        )

    return router
