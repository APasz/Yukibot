"""Authenticated, same-origin Portal transport for the Mods workspace."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel

from _async_utils import run_blocking
from _security import Power_Level
from apps._launcher_models import MetadataPath
from apps._mod_models import CLIENT_PACK_CHANGELOG_MAX_LENGTH, ModPlacement, mod_capabilities_for_scope
from apps._mod_workspace import (
    ModFeed,
    ModPublished,
    ModPublishRequest,
    ModSelection,
    ModUploadResult,
    NodeModUploadPreview,
)
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.mod import NodeModMutationAction, required_mod_mutation_level
from node_auth import NodeApiScope
from web_api.mod_models import ModListOptions, ModPackDetails, ModPackDraft, ModPackPublication, ModPanelFeed

from .app_properties import node_request
from .constants import (
    _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
    log,
)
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
    ) -> ModPanelFeed:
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
            feed = ModFeed.model_validate(data)
            return ModPanelFeed(
                user_id=str(user.discord_id),
                heartbeat_seconds=_CATALOGUE_POLL_SECONDS,
                catalogue=feed.catalogue,
                progress=feed.progress,
            )

    async def catalogue(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        known: str | None,
    ) -> ModPanelFeed:
        user, node = await self.workspace_access(request, node_name)
        return await self._mod_feed(node, app_name, user, known)

    async def _pack_entry(
        self, node: ModWebNodeLink, app_name: str, user: ModWebUser, *, properties_only: bool = False,
    ) -> NodeAppEntry:
        with node_request():
            entry = await self._remote_app_entry_async(node, app_name, user, properties_only=properties_only)
        if entry.name.casefold() != app_name.casefold():
            raise HTTPException(502, "The node returned a different client-pack instance.")
        if not mod_capabilities_for_scope(entry.scope).supports_client_pack:
            raise HTTPException(404, "This instance does not support client packs.")
        return entry

    async def mod_pack_details(self, request: Request, node_name: str, app_name: str) -> ModPackDetails:
        user, node = await self.workspace_access(request, node_name)
        entry = await self._pack_entry(node, app_name, user)
        draft = None
        if self._user_level(user) >= Power_Level.admin:
            draft = await run_blocking(self._backend.client_pack_drafts.get, node.node_name, entry.name)
        return ModPackDetails(
            releases={release.version: release.changelog for release in entry.client_pack_releases},
            file_previews={preview.display_name: preview.content_text for preview in entry.client_pack_file_previews}
            if entry.client_pack_published_version and not entry.client_pack_content_dirty
            else {},
            draft=draft,
            changelog_limit=CLIENT_PACK_CHANGELOG_MAX_LENGTH,
            has_scripts=any(script.included for script in entry.client_pack_kubejs_scripts),
        )

    async def save_pack_draft(
        self, request: Request, node_name: str, app_name: str, draft: ModPackDraft,
    ) -> ModPackDraft:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.admin)
        entry = await self._pack_entry(node, app_name, user, properties_only=True)
        drafts = self._backend.client_pack_drafts
        saved = await run_blocking(drafts.save, node.node_name, entry.name, draft)
        if saved is None:
            current = await run_blocking(drafts.get, node.node_name, entry.name)
            raise HTTPException(409, current.model_dump())
        return saved

    async def publish_pack(
        self, request: Request, node_name: str, app_name: str, publication: ModPackPublication,
    ) -> ModPublished:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.admin)
        drafts = self._backend.client_pack_drafts
        draft = await run_blocking(drafts.get, node.node_name, app_name)
        if draft.revision != publication.draft_revision:
            await self._pack_entry(node, app_name, user, properties_only=True)
            raise HTTPException(409, draft.model_dump())
        payload = ModPublishRequest(
            revision=publication.revision, changelog=draft.changelog, include_automatic=publication.include_automatic,
        )
        result = await self._node_mod_command(user, node, app_name, "publish", ModPublished, payload)
        if draft.revision is not None:
            try:
                cleared = await run_blocking(drafts.clear, node.node_name, app_name, draft.revision)
            except Exception:
                # The node has committed the release. Retrying publication would be misleading.
                log.exception("Failed to clear published draft: node=%s app=%s", node.node_name, app_name)
                result.message += " Could not clear the shared draft."
            else:
                if not cleared:
                    result.message += " The shared draft changed during publication and was kept."
        return result

    async def mod_list_text(
        self, request: Request, node_name: str, app_name: str, options: ModListOptions
    ) -> str:
        from .app_page import ModWebAppPageMixin

        user, node = await self.workspace_access(request, node_name)
        with node_request():
            entry, inventory = await asyncio.gather(
                self._remote_app_entry_async(node, app_name, user, properties_only=True),
                self._remote_mod_list_async(node, app_name, user),
            )
        return await run_blocking(
            ModWebAppPageMixin._render_modlist,
            inventory.mods,
            instance_name=entry.friendly,
            pack_version=entry.client_pack_published_version,
            include_pack_version=mod_capabilities_for_scope(entry.scope).supports_client_pack,
            output_format=options.output_format,
            include_version=options.include_version,
            include_filename=options.include_filename,
            include_disabled=options.include_disabled,
            include_builtin=options.include_builtin,
            include_client=options.include_client,
        )

    async def mod_events(
        self,
        request: Request,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        known: str | None,
    ) -> AsyncGenerator[str]:
        level = self._user_level(user)
        first = True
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
            # A batch may have finished between the initial GET and this subscription.
            if first or feed.catalogue is not None or feed.progress != previous:
                first = False
                yield f"event: snapshot\ndata: {feed.model_dump_json()}\n\n"
            else:
                yield "event: heartbeat\ndata: {}\n\n"
            previous = feed.progress
            await asyncio.sleep(_PROGRESS_POLL_SECONDS if previous else _CATALOGUE_POLL_SECONDS)

    async def metadata_command[T: BaseModel](
        self, request: Request, node_name: str, app_name: str, path: MetadataPath, result: type[T], payload: BaseModel,
    ) -> T:
        return await self.mod_command(
            request, node_name, app_name, path, result, payload,
            level=required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES),
            read_only=path.read_only,
        )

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
        read_only: bool = False,
    ) -> T:
        user, node = await self.workspace_access(request, node_name, level=level)
        return await self._node_mod_command(user, node, app_name, suffix, result, payload, method=method, read_only=read_only)

    async def _node_mod_command[T: BaseModel](
        self, user: ModWebUser, node: ModWebNodeLink, app_name: str, suffix: str, result: type[T],
        payload: BaseModel | None, *, method: Literal["POST", "PUT"] = "POST", read_only: bool = False,
    ) -> T:
        with node_request():
            data = await self._remote_json_async(
                node=node,
                app_name=app_name,
                user=user,
                path=_path(app_name, suffix),
                scopes=(NodeApiScope.MODS_READ if read_only else NodeApiScope.MODS_WRITE,),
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
        result = NodeModUploadPreview if inspect else ModUploadResult
        return await self.stream_workspace_upload(
            request, node, app_name, user, scope=NodeApiScope.MODS_WRITE,
            path=_path(app_name, "upload/inspect" if inspect else "upload"),
            params={"placement": placement.value}, result=result, review=inspect,
        )
