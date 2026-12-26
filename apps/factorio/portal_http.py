"""Shared pacing for Mod Portal metadata, retries and authenticated downloads."""

import asyncio
import logging
import math
from email.utils import parsedate_to_datetime
from threading import Lock
from time import monotonic, time

import httpx
from modmux.modmux_errors import RateLimited

log = logging.getLogger(__name__)

USER_AGENT = "Yukibot (unofficial Factorio mod manager)"
BUSY_MESSAGE = "The Mod Portal is busy. Try again later."
MAX_CONCURRENT_LOOKUPS = 4
_METADATA_TIMEOUT = httpx.Timeout(connect=30, read=300, write=30, pool=30)
_DISABLED_TIMEOUT = httpx.Timeout(None).as_dict()
_REQUEST_INTERVAL = 0.5
_INITIAL_BACKOFF = 30.0
_MAX_BACKOFF = 300.0


def _retry_seconds(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - time()
        except (ValueError, OverflowError, OSError):
            return 0.0
    return delay if math.isfinite(delay) and delay > 0 else 0.0


class PortalRequests:
    """Space request starts across clients and event loops in this process."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_start = 0.0
        self._blocked_until = 0.0
        self._backoff = _INITIAL_BACKOFF

    async def acquire(self) -> None:
        while True:
            with self._lock:
                now = monotonic()
                if now < self._blocked_until:
                    raise RateLimited(BUSY_MESSAGE)
                remaining = self._next_start - now
                if remaining <= 0:
                    self._next_start = now + _REQUEST_INTERVAL
                    return
            # A concurrent response can extend the cooldown while this request waits.
            await asyncio.sleep(remaining)

    def observe(self, status: int, retry_after: str | None) -> None:
        if status in (429, 503):
            delay = _retry_seconds(retry_after)
            with self._lock:
                now = monotonic()
                if now >= self._blocked_until:
                    delay = max(delay, self._backoff)
                    self._backoff = min(self._backoff * 2, _MAX_BACKOFF)
                self._blocked_until = max(self._blocked_until, now + delay)
                remaining = self._blocked_until - now
            log.warning("Mod Portal returned HTTP %d. Pausing requests for %.1f seconds.", status, remaining)
            # Stop the provider's per-request retry loop for this batch.
            raise RateLimited(BUSY_MESSAGE)
        if 200 <= status < 300:
            with self._lock:
                if monotonic() >= self._blocked_until:
                    self._backoff = _INITIAL_BACKOFF

    async def _request(self, request: httpx.Request) -> None:
        # ModMux passes timeout=None, which overrides HTTPX's client defaults.
        if request.extensions.get("timeout") == _DISABLED_TIMEOUT:
            request.extensions["timeout"] = _METADATA_TIMEOUT.as_dict()
        await self.acquire()

    async def _response(self, response: httpx.Response) -> None:
        self.observe(response.status_code, response.headers.get("Retry-After"))

    def client(self, *, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=transport,
            headers={"User-Agent": USER_AGENT},
            timeout=_METADATA_TIMEOUT,
            event_hooks={"request": [self._request], "response": [self._response]},
        )


portal_requests = PortalRequests()
