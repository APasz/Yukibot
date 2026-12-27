"""Shared temporary-file handling for streamed node API uploads."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path, PurePosixPath
from time import perf_counter
from typing import Protocol, cast

from fastapi import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import config
from _api_forms import MAX_JSON_FORM_BYTES
from _async_utils import run_blocking
from _file import SPACE_CHECK_INTERVAL_BYTES, InsufficientDiskSpaceError, require_free_disk_space
from apps._artwork import ARTWORK_BINDINGS, ARTWORK_ROUTE, ARTWORK_UPLOAD, ArtworkSlot
from apps._blueprint_models import BLUEPRINTS_ROUTE
from apps._generation_models import GENERATION_ROUTE
from apps._recipe_models import RECIPES_ROUTE
from ykart import MAX_PACKAGE_BYTES

_MULTIPART_OVERHEAD_BYTES = 1024**2
_UPLOAD_CHUNK_BYTES = 1024**2
log = logging.getLogger(__name__)


class UploadStream(Protocol):
    """The streamed portion of an uploaded file required by Node API persistence."""

    filename: str | None

    async def read(self, size: int) -> bytes: ...

    async def close(self) -> None: ...


class _RequestBodyTooLargeError(HTTPException):
    """Preserve 413 when FastAPI handles a chunked body error before the middleware."""


class _UploadStorageFullError(Exception):
    """Abort reception before exhausting the temporary filesystem."""


def _limit_detail(limit: int) -> str:
    return f"Request body exceeds the {limit} byte limit."


def _validate_size_limit(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} size limit must be a positive integer.")


def _body_headers(scope: Scope) -> tuple[int | None, bool]:
    """Read the first Content-Length and multipart flag in one pass over the ASGI headers."""
    headers = cast(Iterable[tuple[bytes, bytes]], scope.get("headers", ()))
    raw_length: bytes | None = None
    multipart = False
    for name, value in headers:
        key = name.lower()
        if key == b"content-length" and raw_length is None:
            raw_length = value
        elif key == b"content-type" and value.lower().startswith(b"multipart/form-data"):
            multipart = True
    try:
        length = int(raw_length) if raw_length is not None else None
    except (TypeError, ValueError):
        length = None
    return length, multipart


def _request_chunk_size(message: Mapping[str, object]) -> int | None:
    if message.get("type") != "http.request":
        return None
    body = message.get("body", b"")
    return len(body) if isinstance(body, bytes) else None


class NodeApiRequestBodyLimitMiddleware:
    """Reject oversized Node API request bodies before multipart parsing writes them to disk."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int,
        api_prefix: str,
        mod_max_bytes: int | None = None,
        save_max_bytes: int | None = None,
    ) -> None:
        _validate_size_limit(max_bytes, "Node API request")
        if mod_max_bytes is not None:
            _validate_size_limit(mod_max_bytes, "Mod upload")
        if save_max_bytes is not None:
            _validate_size_limit(save_max_bytes, "Save upload")

        self._app = app
        self._max_bytes = max_bytes
        self._api_prefix = api_prefix
        self._apps_prefix = f"{api_prefix.rstrip('/')}/apps/"
        self._upload_limits = {f"{BLUEPRINTS_ROUTE.lstrip('/')}/upload": max_bytes}
        for slot in ArtworkSlot:
            route = ARTWORK_ROUTE.lstrip("/") + ARTWORK_UPLOAD.format(slot=slot.value)
            self._upload_limits[route] = min(max_bytes, MAX_PACKAGE_BYTES + _MULTIPART_OVERHEAD_BYTES)
        if mod_max_bytes is not None:
            self._upload_limits["mods/upload"] = self._upload_limits["mods/upload/inspect"] = (
                mod_max_bytes + _MULTIPART_OVERHEAD_BYTES
            )
        if save_max_bytes is not None:
            self._upload_limits["saves/upload"] = save_max_bytes + _MULTIPART_OVERHEAD_BYTES
        self._upload_lock = asyncio.Lock()

    def _limited_path(self, scope: Mapping[str, object]) -> str | None:
        if scope.get("type") != "http" or scope.get("method") not in {"POST", "PUT", "PATCH"}:
            return None
        path = scope.get("path")
        return path if isinstance(path, str) and path.startswith(self._api_prefix) else None

    def _app_route(self, path: str) -> str:
        if not path.startswith(self._apps_prefix):
            return ""
        app_name, _, route = path[len(self._apps_prefix):].partition("/")
        return route if app_name else ""

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        path = self._limited_path(scope)
        if path is None:
            await self._app(scope, receive, send)
            return

        route = self._app_route(path)
        upload_limit = self._upload_limits.get(route)
        limit = upload_limit if upload_limit is not None else self._max_bytes
        if route == ARTWORK_ROUTE.lstrip("/") + ARTWORK_BINDINGS or route.startswith(
            ("map/", GENERATION_ROUTE.lstrip("/"), RECIPES_ROUTE.lstrip("/"))
        ):
            limit = min(limit, MAX_JSON_FORM_BYTES)
        if upload_limit is not None and self._upload_lock.locked():
            await self._send_error(send, 429, "Another upload is being received. Please retry shortly.")
            return

        content_length, multipart = _body_headers(scope)
        if content_length is not None and content_length > limit:
            await self._send_error(send, 413, _limit_detail(limit))
            return
        if upload_limit is not None:
            await self._upload_lock.acquire()
            try:
                await run_blocking(require_free_disk_space, Path(tempfile.gettempdir()), max(content_length or 0, 0))
            except InsufficientDiskSpaceError as xcp:
                self._upload_lock.release()
                await self._send_error(send, 507, str(xcp))
                return
            except BaseException:
                self._upload_lock.release()
                raise

        received_bytes = 0
        started_at = perf_counter()
        last_chunk_at = started_at
        largest_chunk_gap = 0.0
        received_chunks = 0
        response_status: int | None = None
        next_space_check = SPACE_CHECK_INTERVAL_BYTES

        async def limited_receive() -> Message:
            nonlocal received_bytes, next_space_check, last_chunk_at, largest_chunk_gap, received_chunks
            message = await receive()
            chunk_size = _request_chunk_size(message)
            if chunk_size is None:
                return message
            if multipart:
                now = perf_counter()
                largest_chunk_gap = max(largest_chunk_gap, now - last_chunk_at)
                last_chunk_at = now
                received_chunks += 1
            received_bytes += chunk_size
            if received_bytes > limit:
                raise _RequestBodyTooLargeError(413, _limit_detail(limit))
            if upload_limit is not None and received_bytes >= next_space_check:
                try:
                    await run_blocking(require_free_disk_space, Path(tempfile.gettempdir()), 0)
                except InsufficientDiskSpaceError as xcp:
                    raise _UploadStorageFullError(str(xcp)) from xcp
                next_space_check = received_bytes + SPACE_CHECK_INTERVAL_BYTES
            return message

        async def tracked_send(message: MutableMapping[str, object]) -> None:
            nonlocal response_status
            if message.get("type") == "http.response.start":
                status = message["status"]
                if not isinstance(status, int):
                    raise TypeError("ASGI response status must be an integer.")
                response_status = status
            await send(message)

        try:
            await self._app(scope, limited_receive, tracked_send)
        except _RequestBodyTooLargeError as error:
            if response_status is None:
                await self._send_error(tracked_send, error.status_code, error.detail)
        except _UploadStorageFullError as xcp:
            if response_status is None:
                await self._send_error(tracked_send, 507, str(xcp))
        finally:
            if upload_limit is not None:
                self._upload_lock.release()
            if multipart:
                receive_duration = last_chunk_at - started_at
                log.info(
                    "Upload request finished: path=%s status=%s bytes=%s expected_bytes=%s chunks=%s "
                    "receive_seconds=%.3f request_seconds=%.3f bytes_per_second=%.0f max_chunk_gap_seconds=%.3f",
                    path, response_status, received_bytes, content_length, received_chunks, receive_duration,
                    perf_counter() - started_at, received_bytes / receive_duration if receive_duration > 0 else 0,
                    largest_chunk_gap,
                )

    @staticmethod
    async def _send_error(send: Send, status: int, detail: str) -> None:
        body = detail.encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def validated_upload_filename(filename: str, *, kind: str) -> str:
    """Return a safe single-component upload filename."""
    resolved = filename.strip()
    if not resolved:
        raise ValueError(f"{kind} upload filename is required.")
    if (
        resolved in {".", ".."}
        or any(ord(char) < 32 for char in resolved)
        or PurePosixPath(resolved).name != resolved
        or "\\" in resolved
    ):
        raise ValueError(f"{kind} upload filename must not include directories.")
    return resolved


async def persist_upload_to_temp(
    upload: UploadStream, *, max_bytes: int | None = None, directory: Path | None = None,
) -> Path:
    """Write an upload to a temporary file and close its request stream."""
    temp_path: Path | None = None
    try:
        try:
            limit = config.NODE_API_UPLOAD_MAX_BYTES if max_bytes is None else max_bytes
            _validate_size_limit(limit, "Upload")
            suffix = Path(upload.filename or "upload").suffix if directory is None else ".tmp"
            uploaded_bytes = 0
            with tempfile.NamedTemporaryFile(
                prefix="yukibot-upload-", suffix=suffix, dir=directory, delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                while chunk := await upload.read(_UPLOAD_CHUNK_BYTES):
                    uploaded_bytes += len(chunk)
                    if uploaded_bytes > limit:
                        raise ValueError(f"Upload exceeds the {limit} byte limit.")
                    handle.write(chunk)
            return temp_path
        finally:
            await upload.close()
    except BaseException:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise
