"""Authenticated, same-origin Portal transport for the Mods workspace."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Literal
from urllib.parse import quote

import aiohttp
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel

from _security import Power_Level
from apps._mod_models import ModPlacement
from apps._mod_workspace import (
    ModFeed,
    ModSelection,
    ModUploadResult,
    NodeModUploadPreview,
)
from mod_web_auth import ModWebUser
from node_auth import NodeApiScope

from .app_properties import node_request
from .constants import (
    _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
)
from .node_transport import NodeHttpError
from .types import ModWebNodeLink
from .workspace import ModWebWorkspaceMixin

_CATALOGUE_POLL_SECONDS = 5.0
_PROGRESS_POLL_SECONDS = 1.0


def _path(app_name: str, suffix: str) -> str:
    return f"/apps/{quote(app_name, safe='')}/mods/{suffix}"


class ModWebModsMixin(ModWebWorkspaceMixin):
    async def _mod_feed(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        known: str | None,
    ) -> ModFeed:
        suffix = "catalogue" if not known else f"catalogue?known={quote(known, safe='')}"
        with node_request():
            data = await self._remote_json_async(
                node=node,
                app_name=app_name,
                user=user,
                path=_path(app_name, suffix),
                scopes=(NodeApiScope.MODS_READ,),
                passthrough_errors=True,
            )
            return ModFeed.model_validate(data)

    async def catalogue(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        known: str | None,
    ) -> ModFeed:
        user, node = await self.workspace_access(request, node_name)
        return await self._mod_feed(node, app_name, user, known)

    async def mod_events(
        self,
        request: Request,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        known: str | None,
    ) -> AsyncGenerator[str]:
        level = self._user_level(user)
        previous = None
        while not await request.is_disconnected():
            try:
                current, node = await self.workspace_access(request, node.node_name)
                if current.discord_id != user.discord_id or self._user_level(current) != level:
                    yield "event: forbidden\ndata: {}\n\n"
                    return
                feed = await self._mod_feed(node, app_name, current, known)
            except HTTPException as error:
                event = {401: "signed-out", 403: "forbidden"}.get(error.status_code, "unavailable")
                yield f"event: {event}\ndata: {{}}\n\n"
                return
            if feed.catalogue is not None:
                known = feed.catalogue.revision
            if feed.catalogue is not None or feed.progress != previous:
                yield f"event: snapshot\ndata: {feed.model_dump_json()}\n\n"
            else:
                yield "event: heartbeat\ndata: {}\n\n"
            previous = feed.progress
            await asyncio.sleep(_PROGRESS_POLL_SECONDS if previous else _CATALOGUE_POLL_SECONDS)

    async def mod_command[T: BaseModel](
        self,
        request: Request,
        node_name: str,
        app_name: str,
        suffix: str,
        result: type[T],
        payload: BaseModel | None = None,
        *,
        method: Literal["POST", "PUT"] = "POST",
        level: Power_Level = Power_Level.user,
    ) -> T:
        user, node = await self.workspace_access(request, node_name, level=level)
        with node_request():
            data = await self._remote_json_async(
                node=node,
                app_name=app_name,
                user=user,
                path=_path(app_name, suffix),
                scopes=(NodeApiScope.MODS_WRITE,),
                method=method,
                passthrough_errors=True,
                json_payload=payload.model_dump(mode="json", exclude_unset=True) if payload else None,
                timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
            )
            return result.model_validate(data)

    async def mod_archive(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        selection: ModSelection,
    ) -> Response:
        user, node = await self.workspace_access(request, node_name)
        with node_request():
            return await self._remote_stream_response_async(
                node=node,
                app_name=app_name,
                user=user,
                request=request,
                path=_path(app_name, "archive"),
                scopes=(NodeApiScope.MODS_DOWNLOAD,),
                json_payload=selection.model_dump(mode="json"),
                timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
                passthrough_errors=True,
            )

    async def stream_mod_upload(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        placement: ModPlacement,
        *,
        inspect: bool,
    ) -> NodeModUploadPreview | ModUploadResult:
        """Forward multipart bytes directly. Only the receiving node spools files."""
        user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
        content_type = request.headers.get("content-type", "")
        if content_type.partition(";")[0].strip().lower() != "multipart/form-data":
            raise HTTPException(415, "Use a multipart mod upload.")
        token = self._remote_token(node=node, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,), user=user)
        base = self._absolute_node_api_base_url(node.api_base_url).rstrip("/")
        path = _path(app_name, "upload/inspect" if inspect else "upload")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type}
        if length := request.headers.get("content-length"):
            headers["Content-Length"] = length
        session = await self._remote_http_client()
        with node_request():
            try:
                async with session.post(
                    base + path,
                    headers=headers,
                    params={"placement": placement.value},
                    data=request.stream(),
                    timeout=self._aiohttp_client_timeout(_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT, streaming=True),
                    allow_redirects=False,
                ) as response:
                    if response.status >= 400:
                        raise await NodeHttpError.from_response(base + path, response)
                    result = NodeModUploadPreview if inspect else ModUploadResult
                    return result.model_validate_json(await response.read())
            except (aiohttp.ClientError, TimeoutError) as error:
                raise HTTPException(502, "Mod transfer interrupted.") from error
