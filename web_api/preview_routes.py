"""Development-only previews of the standalone browser pages."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .browser import BROWSER_NO_STORE_HEADERS, FRONTEND_ROOT, frontend_page, no_browser_cache
from .status_models import StatusPageConfiguration

DEV_PREVIEWS_PATH = "/mod-web/dev/previews"
INLINE_PREVIEWS_PATH = "/mod-web/dev/inline-previews"
TOAST_PREVIEWS_PATH = "/mod-web/dev/toasts"
NOTIFICATION_PREVIEWS_PATH = "/mod-web/dev/notifications"


@dataclass(frozen=True, slots=True)
class ErrorPagePreview:
    label: str
    url: str
    page: StatusPageConfiguration


@dataclass(frozen=True, slots=True)
class DevPreviewConfiguration:
    errors: tuple[ErrorPagePreview, ...]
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
        if not any(preview.url == request.url.path for preview in available.errors):
            raise HTTPException(404, f"Unknown error preview: {preview_id}")
        return page(request)

    return router
