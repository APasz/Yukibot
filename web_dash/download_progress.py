"""Byte progress for native downloads and archives streamed through Portal."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from contextlib import nullcontext
from typing import cast
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request
from pydantic import TypeAdapter, ValidationError
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from web_api.notification_models import LocalPath
from web_api.transfers import Transfer

from .constants import _SAME_ORIGIN_NODE_PROXY_BASE

log = logging.getLogger(__name__)
_RETRY_PATH = TypeAdapter(LocalPath)


def retry_path(request: Request, query: Mapping[str, object] | None) -> str | None:
    """Replay only local GET downloads, using the validated selection, never raw query fields."""
    path: object = request.scope.get("path")
    if request.scope.get("method") != "GET" or not isinstance(path, str):
        return None
    if not path.startswith(("/api/workspace/", f"{_SAME_ORIGIN_NODE_PROXY_BASE}/")):
        return None
    if any(segment in (".", "..") for segment in path.split("/")):
        return None
    url = quote(path) + ("?" + urlencode(query, doseq=True) if query else "")
    try:
        return _RETRY_PATH.validate_python(url)
    except ValidationError:
        return None


class DownloadStreamingResponse(StreamingResponse):
    """Count bytes accepted by ASGI, closing the node even on a downstream disconnect."""

    def __init__(
        self,
        content: AsyncIterable[bytes | memoryview],
        *,
        headers: Mapping[str, str],
        media_type: str | None,
        close_upstream: Callable[[], Awaitable[None]],
        transfer: Transfer | None,
        filename: str | None = None,
        total_bytes: int | None,
        status_code: int = 200,
    ) -> None:
        super().__init__(content, headers=headers, media_type=media_type, status_code=status_code)
        self._close_upstream = close_upstream
        self._transfer = transfer
        self._total_bytes = total_bytes
        if transfer is None:
            return
        self.headers["X-Transfer-Id"] = transfer.id
        offset, total = 0, total_bytes
        # Multipart ranges carry one Content-Range per part. Count the complete response body.
        if status_code == 206 and (media_type or "").partition(";")[0].strip().lower() != "multipart/byteranges":
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", self.headers.get("content-range", ""), re.IGNORECASE)
            if not match:
                raise ValueError("Missing or invalid byte range.")
            start, end = int(match[1]), int(match[2])
            length = None if match[3] == "*" else int(match[3])
            size = end - start + 1
            if size <= 0 or (length is not None and end >= length) or total_bytes not in (None, size):
                raise ValueError("Download response contains an invalid byte range.")
            self._total_bytes = total = size
            if length == end + 1:
                offset, total = start, length
        transfer.begin(total, offset=offset, filename=filename)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        transfer = self._transfer
        sent_bytes = 0
        complete = False
        started_at = time.perf_counter()

        async def tracked_send(message: Message) -> None:
            nonlocal sent_bytes, complete
            if message["type"] != "http.response.body":
                await send(message)
                return
            body = cast(object, message.get("body", b""))
            if not isinstance(body, (bytes, memoryview)):
                raise TypeError("Download data must be bytes or a memory view.")
            size = body.nbytes if isinstance(body, memoryview) else len(body)
            next_sent = sent_bytes + size
            final = not message.get("more_body", False)
            expected = self._total_bytes
            if expected is not None and (next_sent > expected or (final and next_sent != expected)):
                raise RuntimeError("Download body does not match its declared length.")
            await send(message)
            sent_bytes = next_sent
            if transfer and size:
                transfer.advance(size)
            complete = final

        try:
            with transfer.interruptible() if transfer else nullcontext():
                await super().__call__(scope, receive, tracked_send)
        except HTTPException as error:
            if transfer is None or transfer.phase != "cancelled":
                raise
            # Response headers are committed. Abort the body rather than closing a partial file as valid.
            raise ClientDisconnect from error
        finally:
            try:
                await self._close_upstream()
            finally:
                if transfer:
                    if complete and 200 <= self.status_code < 300:
                        transfer.finish("succeeded")
                    elif self.status_code == 416:
                        transfer.finish("failed", "Requested byte range is unavailable. Restart the download.")
                    elif self.status_code >= 400:
                        transfer.finish("failed", f"Download failed (HTTP {self.status_code}).")
                    else:
                        transfer.finish("failed", "Download interrupted before the transfer finished.")
                elapsed = time.perf_counter() - started_at
                log.info(
                    "Download stream finished: transfer=%s status=%s complete=%s bytes=%s expected_bytes=%s "
                    "duration_seconds=%.3f bytes_per_second=%.0f partial=%s",
                    transfer.id if transfer else None, self.status_code, complete, sent_bytes, self._total_bytes,
                    elapsed, sent_bytes / elapsed if elapsed > 0 else 0, self.status_code == 206,
                )
