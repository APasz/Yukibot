"""Authenticated browser endpoints for the chat relay."""

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse

from .browser import (
    BROWSER_NO_STORE_HEADERS,
    FRONTEND_ROOT,
    frontend_access_error,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)
from .chat_models import ChatConfiguration, ChatMessage, ChatSend

if TYPE_CHECKING:
    from web_dash.chat import ModWebChatMixin


def create_chat_router(
    backend: "ModWebChatMixin | None" = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["chat"], dependencies=[Depends(no_browser_cache)])

    def service() -> "ModWebChatMixin":
        if backend is None:
            raise RuntimeError("Chat backend is not configured.")
        return backend

    @router.get("/chat/{app_name}", include_in_schema=False, response_model=None)
    @router.get("/mod-web/chat/{app_name}", include_in_schema=False, response_model=None)
    def legacy_page(request: Request, app_name: str) -> HTMLResponse | RedirectResponse:
        chat = service()
        denied = frontend_access_error(request, authorize=chat.browser_chat_authorize, frontend_root=frontend_root)
        if denied is not None:
            return denied
        destination = chat.browser_chat_legacy_path(app_name)
        if request.url.query:
            destination += f"?{request.url.query}"
        return RedirectResponse(destination, status_code=303, headers=BROWSER_NO_STORE_HEADERS)

    @router.get("/mod-web/nodes/{node_name}/chat/{app_name}", include_in_schema=False, response_model=None)
    def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=service().browser_chat_authorize,
            title="Chat",
            frontend_root=frontend_root,
        )

    prefix = "/api/chat/{node_name}/{app_name}"

    @router.get(prefix + "/config", operation_id="chat_configuration")
    async def configuration(request: Request, node_name: str, app_name: str) -> ChatConfiguration:
        return await service().browser_chat_configuration(request, node_name, app_name)

    @router.get(prefix + "/events", include_in_schema=False)
    async def events(request: Request, node_name: str, app_name: str) -> StreamingResponse:
        user, node, entry = await service().browser_chat_access(request, node_name, app_name)
        return StreamingResponse(
            service().browser_chat_events(request, user, node, entry.name),
            media_type="text/event-stream",
            headers={**BROWSER_NO_STORE_HEADERS, "X-Accel-Buffering": "no"},
        )

    @router.post(prefix + "/messages", operation_id="chat_send", dependencies=[Depends(require_same_origin)])
    async def send(request: Request, node_name: str, app_name: str, payload: ChatSend) -> ChatMessage:
        return await service().browser_chat_send(request, node_name, app_name, payload)

    return router
