"""Account-scoped file transfers owned by the Portal event loop."""

import asyncio
from collections.abc import AsyncIterator, Callable, Generator
from contextlib import contextmanager
from functools import partial
from typing import Annotated, Final, Literal
from urllib.parse import unquote
from uuid import uuid4

from anyio import CancelScope
from fastapi import HTTPException, Request
from pydantic import Field, TypeAdapter, ValidationError

from .notification_models import (
    MAX_SAFE_INTEGER, ByteCount, ByteProgress, Identifier, LocalPath, MessageText, NotificationApp, NotificationContext,
    NotificationModel, NotificationNode,
)

TRANSFER_LIMIT: Final = 3
DISPLAY_DELAY: Final = 0.5
UPDATE_INTERVAL: Final = 0.2
HEARTBEAT_SECONDS: Final = 15
# Keep a short, bounded window for tabs reconnecting after a network interruption.
_RESULT_SECONDS: Final = 120
_RESULT_LIMIT: Final = 16
_LABEL_LIMIT: Final = 256
_BYTE_COUNT = TypeAdapter(ByteCount)

type TransferPhase = Literal["preparing", "transferring", "processing", "ready", "succeeded", "failed", "cancelled"]
type TransferDirection = Literal["upload", "download"]


def _upload_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    if raw.isascii() and raw.isdecimal():
        try:
            return _BYTE_COUNT.validate_python(raw)
        except ValidationError:
            pass
    raise HTTPException(400, "Invalid Content-Length.")


class TransferStatus(NotificationModel):
    id: Identifier
    direction: TransferDirection
    label: Annotated[str, Field(min_length=1, max_length=_LABEL_LIMIT)]
    node: NotificationNode | None
    app: NotificationApp | None
    phase: TransferPhase
    progress: ByteProgress
    failure: MessageText | None
    retry_path: LocalPath | None


class TransferSnapshot(NotificationModel):
    owner_id: Identifier
    heartbeat_seconds: Annotated[int, Field(gt=0)]
    items: tuple[TransferStatus, ...]


class Transfer:
    """One HTTP request, including preparation and any processing before its reply."""

    def __init__(
        self, *, direction: TransferDirection, label: str, node: str | None, app: str | None,
        changed: Callable[[], None], advanced: Callable[[], None], finished: Callable[[Transfer], None],
        retry_path: str | None = None, transfer_id: str | None = None,
    ) -> None:
        self.id = transfer_id or uuid4().hex
        self.direction: TransferDirection = direction
        self.label = label
        self.node = node
        self.app = app
        self.phase: TransferPhase = "preparing"
        self.transferred = 0
        self.total: int | None = None
        self._failure: str | None = None
        self._retry_path = retry_path
        self._changed = changed
        self._advanced = advanced
        self._finished = finished
        self._scope: CancelScope | None = None
        self.visible = transfer_id is not None
        self._delay = None if self.visible else asyncio.get_running_loop().call_later(DISPLAY_DELAY, self._show)

    def _show(self) -> None:
        self.visible = True
        self._changed()

    def status(self) -> TransferStatus:
        return TransferStatus(
            id=self.id, direction=self.direction, label=self.label, node=self.node, app=self.app,
            phase=self.phase, progress=ByteProgress(transferred=self.transferred, total=self.total), failure=self._failure,
            retry_path=self._retry_path if self.phase == "failed" else None,
        )

    def begin(self, total: int | None, *, offset: int = 0, filename: str | None = None) -> None:
        _BYTE_COUNT.validate_python(offset, strict=True)
        if total is not None:
            _BYTE_COUNT.validate_python(total, strict=True)
        if self.phase != "preparing" or (total is not None and offset > total):
            raise ValueError("Invalid transfer start.")
        if filename and filename.strip():
            self.label = filename.strip()[:_LABEL_LIMIT]
        self.phase = "transferring"
        self.total = total
        self.transferred = offset
        if self.visible:
            self._changed()

    def advance(self, size: int) -> None:
        if self.phase != "transferring" or type(size) is not int or size < 0:
            raise ValueError("Invalid transfer progress.")
        transferred = self.transferred + size
        if transferred > (self.total if self.total is not None else MAX_SAFE_INTEGER):
            raise ValueError("Transfer exceeded its byte limit.")
        self.transferred = transferred
        if self.visible:
            self._advanced()

    async def receive(self, request: Request, max_bytes: int | None) -> AsyncIterator[bytes]:
        """Pass through multipart or raw bytes without buffering or parsing the payload."""
        async for chunk in request.stream():
            if chunk:
                received = self.transferred + len(chunk)
                if max_bytes is not None and received > max_bytes:
                    raise HTTPException(413, f"Uploads must not exceed {max_bytes} bytes.")
                if self.total is not None and received > self.total:
                    raise HTTPException(400, "Upload exceeds Content-Length.")
                self.advance(len(chunk))
                # Once the last byte is forwarded, a node may commit immediately.
                if self.transferred == self.total:
                    self._processing()
                yield chunk
        if self.total is not None and self.transferred != self.total:
            raise HTTPException(400, "Incomplete upload.")
        if not self.transferred:
            raise HTTPException(422, "Choose a non-empty file.")
        if self.total is None:
            self._processing()

    def _processing(self) -> None:
        self.phase = "processing"
        if self.visible:
            self._changed()

    @contextmanager
    def interruptible(self) -> Generator[None]:
        """Cancel only the transfer work, leaving the caller's cleanup outside the scope."""
        with CancelScope() as scope:
            self._scope = scope
            try:
                yield
            finally:
                self._scope = None
        if scope.cancel_called:
            self.finish("cancelled")
            raise HTTPException(409, "Transfer cancelled.")

    @property
    def cancelling(self) -> bool:
        return self._scope is not None and self._scope.cancel_called

    def cancel(self) -> None:
        if self.phase not in ("preparing", "transferring") or self._scope is None or self._scope.cancel_called:
            raise HTTPException(409, "This transfer can no longer be cancelled.")
        self._scope.cancel()

    def finish(self, phase: Literal["ready", "succeeded", "failed", "cancelled"], failure: str | None = None) -> None:
        if self.phase not in ("preparing", "transferring", "processing"):
            return
        if self._delay is not None:
            self._delay.cancel()
        self.phase = phase
        self._failure = failure
        self.visible = self.visible or phase in ("failed", "cancelled")
        self._finished(self)


class TransferRegistry:
    """Reserve one slot per request and coalesce changes independently for each subscriber."""

    def __init__(self) -> None:
        self._active: dict[int, dict[str, Transfer]] = {}
        self._recent: dict[int, dict[str, tuple[TransferStatus, asyncio.TimerHandle]]] = {}
        self._listeners: dict[int, set[asyncio.Event]] = {}
        self._pending: dict[int, asyncio.TimerHandle] = {}

    def _progress(self, owner: int) -> None:
        """Send the latest counts together, even if the stream stalls after this chunk."""
        if owner in self._listeners and owner not in self._pending:
            self._pending[owner] = asyncio.get_running_loop().call_later(UPDATE_INTERVAL, self._notify, owner)

    def _notify(self, owner: int) -> None:
        self._cancel_pending(owner)
        for event in self._listeners.get(owner, ()):
            event.set()

    def _cancel_pending(self, owner: int) -> None:
        if pending := self._pending.pop(owner, None):
            pending.cancel()

    def _finish(self, owner: int, transfer: Transfer) -> None:
        active = self._active[owner]
        del active[transfer.id]
        if not active:
            del self._active[owner]
        if not transfer.visible:
            return
        recent = self._recent.setdefault(owner, {})
        if len(recent) >= _RESULT_LIMIT:
            _, timer = recent.pop(next(iter(recent)))
            timer.cancel()
        recent[transfer.id] = (
            transfer.status(),
            asyncio.get_running_loop().call_later(_RESULT_SECONDS, self._expire, owner, transfer.id),
        )
        self._notify(owner)

    def _expire(self, owner: int, transfer_id: str) -> None:
        recent = self._recent[owner]
        _, timer = recent.pop(transfer_id)
        timer.cancel()
        if not recent:
            del self._recent[owner]

    def _start(
        self, owner: int, direction: TransferDirection, label: str, node: str | None, app: str | None,
        *, retry_path: str | None = None, resume: str | None = None,
    ) -> Transfer:
        if len(self._active.get(owner, ())) >= TRANSFER_LIMIT:
            raise HTTPException(429, f"At most {TRANSFER_LIMIT} transfers can run at once.")
        try:
            NotificationContext(node=node, app=app)
        except ValidationError as error:
            raise HTTPException(400, "Invalid node or app name.") from error
        if resume is not None:
            active = self._active.get(owner, {}).get(resume)
            retained = self._recent.get(owner, {}).get(resume)
            previous = retained[0] if retained else None
            if (active and active.cancelling) or (previous and previous.phase == "cancelled"):
                raise HTTPException(409, "Transfer cancelled.")
            if (previous and previous.direction == "download" and previous.phase == "failed"
                    and previous.node == node and previous.app == app):
                self._expire(owner, previous.id)
            else:
                resume = None
        transfer = Transfer(
            direction=direction, label=label.strip()[:_LABEL_LIMIT] or "Files", node=node, app=app, retry_path=retry_path,
            changed=partial(self._notify, owner), advanced=partial(self._progress, owner),
            finished=partial(self._finish, owner),
            transfer_id=resume,
        )
        self._active.setdefault(owner, {})[transfer.id] = transfer
        if transfer.visible:
            self._notify(owner)
        return transfer

    def download(
        self, owner: int, *, node: str, app: str | None, label: str, retry_path: str | None, resume: str | None = None,
    ) -> Transfer:
        return self._start(owner, "download", label, node, app, retry_path=retry_path, resume=resume)

    @contextmanager
    def upload(
        self, request: Request, owner: int, *, node: str | None = None, app: str | None = None,
        filename: str | None = None, review: bool = False, max_bytes: int | None = None,
    ) -> Generator[tuple[Transfer, AsyncIterator[bytes]]]:
        total = _upload_length(request)
        if max_bytes is not None and total is not None and total > max_bytes:
            raise HTTPException(413, f"Uploads must not exceed {max_bytes} bytes.")
        name = filename or unquote(request.headers.get("x-upload-label", ""))
        transfer = self._start(owner, "upload", name, node, app)
        try:
            transfer.begin(total)
            with transfer.interruptible():
                yield transfer, transfer.receive(request, max_bytes)
            if transfer.phase == "failed":
                return
            if transfer.phase != "processing":
                raise HTTPException(502, "The upload was not fully received.")
            transfer.finish("ready" if review else "succeeded")
        except BaseException:
            transfer.finish("failed", "Upload failed. Check the upload form before retrying.")
            raise

    def cancel(self, owner: int, transfer_id: str) -> None:
        transfer = self._active.get(owner, {}).get(transfer_id)
        if transfer is None:
            raise HTTPException(404, "Transfer is no longer active.")
        transfer.cancel()

    def latest_result(self, owner: int) -> TransferStatus | None:
        """The immutable result itself distinguishes two completions of a resumed request."""
        recent = self._recent.get(owner)
        return next(reversed(recent.values()))[0] if recent else None

    def snapshot(self, owner: int, *, include_recent: bool = True) -> TransferSnapshot:
        active = (item.status() for item in self._active.get(owner, {}).values() if item.visible)
        recent = self._recent.get(owner, {}).values() if include_recent else ()
        return TransferSnapshot(
            owner_id=str(owner), heartbeat_seconds=HEARTBEAT_SECONDS,
            items=(*(status for status, _ in recent), *active),
        )

    @contextmanager
    def subscribe(self, owner: int) -> Generator[asyncio.Event]:
        changed = asyncio.Event()
        listeners = self._listeners.setdefault(owner, set())
        listeners.add(changed)
        changed.set()
        try:
            yield changed
        finally:
            listeners.remove(changed)
            if not listeners:
                del self._listeners[owner]
                self._cancel_pending(owner)
