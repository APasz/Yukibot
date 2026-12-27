"""Authenticated, same-origin Portal transport for the Mods workspace."""

from __future__ import annotations

import asyncio
import csv
import json
import re
from collections.abc import AsyncGenerator
from io import StringIO
from typing import Literal, assert_never
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel

from _async_utils import run_blocking
from _security import Power_Level
from apps._launcher_models import MetadataPath
from apps._mod_models import (
    CLIENT_PACK_CHANGELOG_MAX_LENGTH,
    ClientPackPolicy,
    ModPlacement,
    ModType,
    mod_capabilities_for_scope,
)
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
from node_api.mod import (
    NodeModEntry,
    NodeModMutationAction,
    required_mod_mutation_level,
)
from node_auth import NodeApiScope
from web_api.mod_models import (
    ModListOptions,
    ModPackDetails,
    ModPackDraft,
    ModPackPublication,
    ModPanelFeed,
    ModWebModlistFormat,
)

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


def _escape_table(characters: str) -> dict[int, str]:
    return {ord("\r"): " ", ord("\n"): " ", **{ord(char): f"\\{char}" for char in "\\" + characters}}


_MARKDOWN_TEXT = _escape_table("`*_[]<>")
_MARKDOWN_CELL = _escape_table("|")
_DISCORD_TEXT = _escape_table("`*_~|")


def _discord_code(value: str) -> str:
    value = value.replace("\r", " ").replace("\n", " ")
    if "`" not in value:
        return f"`{value}`"
    longest = max(len(match[0]) for match in re.finditer(r"`+", value))
    delimiter = "`" * (longest + 1)
    padding = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{delimiter}{padding}{value}{padding}{delimiter}"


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

    @classmethod
    def _render_modlist(
        cls,
        mods: tuple[NodeModEntry, ...],
        *,
        instance_name: str,
        pack_version: str | None,
        output_format: ModWebModlistFormat,
        include_version: bool,
        include_filename: bool,
        include_pack_version: bool = True,
        include_disabled: bool = False,
        include_builtin: bool = False,
        include_client: bool = True,
    ) -> str:
        filtered_mods = tuple(
            entry for entry in mods
            if (include_disabled or entry.placement is not ModPlacement.SERVER_DISABLED)
            and (include_builtin or entry.mod_type is not ModType.BUILTIN)
            and (include_client or entry.placement is not ModPlacement.CLIENT_ONLY)
        )

        def is_optional(entry: NodeModEntry) -> bool:
            client_requirement = cls._mod_client_requirement(entry)
            if client_requirement is not None:
                return client_requirement == "Optional"
            return entry.client_pack.policy is ClientPackPolicy.OPTIONAL

        def structured_item(entry: NodeModEntry) -> dict[str, str | bool | None]:
            item: dict[str, str | bool | None] = {"name": entry.friendly}
            if include_version:
                item["version"] = entry.version
            if include_filename:
                item["filename"] = entry.archive_name
            if is_optional(entry):
                item["optional"] = True
            return item

        columns = ["name"]
        if include_version:
            columns.append("version")
        if include_filename:
            columns.append("filename")

        version_label = pack_version or "Unpublished"
        match output_format:
            case ModWebModlistFormat.JSON:
                return json.dumps([structured_item(entry) for entry in filtered_mods], ensure_ascii=False, indent=4)
            case ModWebModlistFormat.JSONL:
                return "\n".join(json.dumps(structured_item(entry), ensure_ascii=False) for entry in filtered_mods)
            case ModWebModlistFormat.CSV:
                if any(is_optional(entry) for entry in filtered_mods):
                    columns.append("optional")
                output = StringIO(newline="")
                writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
                writer.writeheader()
                writer.writerows(structured_item(entry) for entry in filtered_mods)
                return output.getvalue().rstrip("\n")
            case ModWebModlistFormat.PLAINTEXT:
                heading = instance_name
                if include_pack_version:
                    heading += f" [{version_label}]"
            case ModWebModlistFormat.MARKDOWN_GFM | ModWebModlistFormat.MARKDOWN_COMMONMARK:
                heading = f"# {instance_name.translate(_MARKDOWN_TEXT)}"
                if include_pack_version:
                    heading += f" [{version_label.translate(_MARKDOWN_TEXT)}]"
            case ModWebModlistFormat.DISCORD:
                heading = instance_name.translate(_DISCORD_TEXT)
                if include_pack_version:
                    heading += f" [{version_label.translate(_DISCORD_TEXT)}]"
                heading = f"**{heading}**"
            case _:
                assert_never(output_format)

        lines: list[str] = []
        table = output_format is ModWebModlistFormat.MARKDOWN_GFM
        prefix = "" if output_format is ModWebModlistFormat.PLAINTEXT else "- "
        if table:
            lines.append(f"| {' | '.join(column.title() for column in columns)} |")
            lines.append(f"| {' | '.join('---' for _ in columns)} |")

        for entry in filtered_mods:
            name, version, filename = entry.friendly, entry.version or "Unknown", entry.archive_name
            if output_format is ModWebModlistFormat.DISCORD:
                name = f"**{name.translate(_DISCORD_TEXT)}**"
                if include_version:
                    version = _discord_code(version)
                if include_filename:
                    filename = _discord_code(filename)
            elif output_format is not ModWebModlistFormat.PLAINTEXT:
                escapes = _MARKDOWN_CELL if table else _MARKDOWN_TEXT
                name = name.translate(escapes)
                if include_version:
                    version = version.translate(escapes)
                if include_filename:
                    filename = filename.translate(escapes)
            if is_optional(entry):
                name += " [Optional]"
            parts = [name]
            if include_version:
                parts.append(version if table else f"[{version}]")
            if include_filename:
                parts.append(filename if table else f"({filename})")
            if table:
                lines.append(f"| {' | '.join(parts)} |")
            else:
                lines.append(prefix + " ".join(parts))
        body = "\n".join(lines)
        return f"{heading}\n\n{body}" if body else heading

    async def mod_list_text(
        self, request: Request, node_name: str, app_name: str, options: ModListOptions
    ) -> str:
        user, node = await self.workspace_access(request, node_name)
        with node_request():
            entry, inventory = await asyncio.gather(
                self._remote_app_entry_async(node, app_name, user, properties_only=True),
                self._remote_mod_list_async(node, app_name, user),
            )
        return await run_blocking(
            self._render_modlist,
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
