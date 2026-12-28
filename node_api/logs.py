"""Bounded reads of live files, including ZIP downloads without a staging copy."""

from __future__ import annotations

import gzip
import io
import zlib
from collections.abc import Buffer, Callable, Generator, Iterator, Sequence
from time import localtime
from typing import Annotated, BinaryIO
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send

from apps._logs import LOG_PREVIEW_BYTES, InstanceLog, LogPreview
from logging_support import LogTail, read_log_tail

type LogId = Annotated[str, Field(pattern="^[a-f0-9]{24}$")]
_CHUNK = 256 * 1024
_MAX_INFLATED = 32 * 1024**2
_LOG_CHANGED = "A log changed. Refresh the list."
_ZIP_FIRST_DATE = (1980, 1, 1, 0, 0, 0)
_ZIP_LAST_DATE = (2107, 12, 31, 23, 59, 58)


class LogArchive(BaseModel):
    ids: Annotated[list[LogId], Field(min_length=1)] | None


def select_logs(
    files: Sequence[InstanceLog], ids: list[str] | None
) -> list[InstanceLog]:
    if ids is None:
        if not files:
            raise HTTPException(404, "There are no logs to download.")
        return list(files)
    available = {item.info.id: item for item in files}
    try:
        return [available[key] for key in dict.fromkeys(ids)]
    except KeyError:
        raise HTTPException(
            409, "A log is no longer available. Refresh the list."
        ) from None


def _open(item: InstanceLog) -> BinaryIO:
    try:
        return item.open()
    except OSError:
        raise HTTPException(409, _LOG_CHANGED) from None


def preview_log(item: InstanceLog, lines: int) -> LogPreview:
    with _open(item) as handle:
        if item.info.name.endswith(".gz"):
            data = b""
            inflated = 0
            try:
                with gzip.GzipFile(fileobj=handle) as stream:
                    while chunk := stream.read(LOG_PREVIEW_BYTES):
                        inflated += len(chunk)
                        if inflated > _MAX_INFLATED:
                            raise HTTPException(
                                413,
                                "This archive is too large to preview. Download the file instead.",
                            )
                        data = (
                            chunk
                            if len(chunk) == LOG_PREVIEW_BYTES
                            else (data + chunk)[-LOG_PREVIEW_BYTES:]
                        )
            except OSError, EOFError, zlib.error:
                raise HTTPException(409, "Unable to read the compressed log.") from None
            tail = LogTail.from_bytes(data, max_lines=lines, truncated=inflated > len(data))
        else:
            try:
                tail = read_log_tail(handle, end=item.info.size, max_lines=lines, max_bytes=LOG_PREVIEW_BYTES)
            except OSError:
                raise HTTPException(409, _LOG_CHANGED) from None
    return LogPreview(lines=tail.lines, truncated=tail.truncated)


def _chunks(handle: BinaryIO, size: int) -> Iterator[bytes]:
    """Snapshot the length so the download cannot follow a growing log forever."""
    while size:
        chunk = handle.read(min(size, _CHUNK))
        if not chunk:
            raise OSError("Log truncated during download.")
        size -= len(chunk)
        yield chunk


class _ZipBuffer(io.RawIOBase):
    """An unseekable sink makes ZipFile write incremental data descriptors."""

    def __init__(self) -> None:
        super().__init__()
        self.pending = bytearray()

    def write(self, data: Buffer, /) -> int:
        view = memoryview(data)
        self.pending.extend(view)
        return view.nbytes

    def drain(self) -> bytes:
        data = bytes(self.pending)
        self.pending.clear()
        return data


def archive_chunks(files: Sequence[InstanceLog]) -> Generator[bytes]:
    buffer = _ZipBuffer()
    warnings: list[str] = []
    used: set[str] = set()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        for item in files:
            info = item.info
            name = f"{info.source}/{info.name}"
            if name.casefold() in used:
                name = f"{info.source}/{info.id}-{info.name}"
            used.add(name.casefold())
            try:
                with item.open() as source:
                    date = min(
                        _ZIP_LAST_DATE,
                        max(_ZIP_FIRST_DATE, localtime(info.modified)[:6]),
                    )
                    member = ZipInfo(name, date)
                    member.compress_type = (
                        ZIP_STORED if name.endswith(".gz") else ZIP_DEFLATED
                    )
                    member.compress_level = 1
                    with archive.open(member, "w", force_zip64=True) as target:
                        for chunk in _chunks(source, info.size):
                            target.write(chunk)
                            if buffer.pending:
                                yield buffer.drain()
            except OSError:
                warnings.append(
                    f"{name} was missing or changed during download. Refresh and retry."
                )
            if buffer.pending:
                yield buffer.drain()
        if warnings:
            archive.writestr("incomplete.txt", "\n".join(warnings))
    yield buffer.drain()


def _attachment(name: str) -> dict[str, str]:
    return {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }


class _LogDownload(StreamingResponse):
    """Release the file even if sending headers or a chunk is interrupted."""

    def __init__(
        self,
        content: Iterator[bytes],
        *,
        headers: dict[str, str],
        media_type: str,
        close: Callable[[], None],
    ) -> None:
        super().__init__(content, headers=headers, media_type=media_type)
        self._close = close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close()


def download_log(item: InstanceLog) -> StreamingResponse:
    headers = _attachment(item.info.name)
    headers["Content-Length"] = str(item.info.size)
    handle = _open(item)
    return _LogDownload(
        _chunks(handle, item.info.size),
        headers=headers,
        media_type="application/octet-stream",
        close=handle.close,
    )


def download_archive(app_name: str, files: Sequence[InstanceLog]) -> StreamingResponse:
    chunks = archive_chunks(files)
    return _LogDownload(
        chunks,
        headers=_attachment(f"{app_name}-logs.zip"),
        media_type="application/zip",
        close=chunks.close,
    )
