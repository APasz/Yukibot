import asyncio
import logging
import math
from collections.abc import Callable
from typing import overload

from factorio_rcon import AsyncRCONClient, RCONConnectError, RCONSendError

import config
from _async_utils import run_on_loop

log = logging.getLogger(__name__)
_RETRY_DELAY_SECONDS = 3.0
_CONNECT_TIMEOUT_SECONDS = 5.0
_DEFAULT_REPLY_TIMEOUT_SECONDS = 60.0
_DEFAULT_PASSWORD_ENV = "APP_COMM_PASS"


def rcon_password(env: str = _DEFAULT_PASSWORD_ENV) -> str:
    """Use the same credential for the server launch and client login."""
    raw = config.env_opt(env) or config.env_req(_DEFAULT_PASSWORD_ENV)
    password = raw.strip("'").strip('"').strip()
    if not password:
        raise ValueError("The RCON password must not be empty.")
    return password


class RconClient:
    """Serialise commands on the app loop. The reply timeout applies once per request, including batches."""

    def __init__(
        self,
        app_alive: Callable[[], bool],
        port: int,
        pw_env: str = _DEFAULT_PASSWORD_ENV,
        /,
        host: str = "localhost",
        max_attempts: int = 30,
        label: str | None = None,
        *,
        log_payloads: bool = True,
        reply_timeout_seconds: float = _DEFAULT_REPLY_TIMEOUT_SECONDS,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("RCON max_attempts must be positive.")
        if not math.isfinite(reply_timeout_seconds) or reply_timeout_seconds <= 0:
            raise ValueError("RCON reply timeout must be finite and positive.")
        self.app_alive = app_alive

        self._host = host
        self._port = port
        self._password_env = pw_env
        self._label = label or f"{host}:{port}"
        self._log_payloads = log_payloads
        self._reply_timeout_seconds = reply_timeout_seconds
        self._password = rcon_password(pw_env)
        self._max_attempts: int = max_attempts
        self._rcon: AsyncRCONClient | None = None
        self._command_lock = asyncio.Lock()
        self._owner_loop = self._current_running_loop()
        log.info(
            "RCON client configured: label=%s host=%s port=%s password_env=%s max_attempts=%s reply_timeout_seconds=%s",
            self._label,
            self._host,
            self._port,
            self._password_env,
            self._max_attempts,
            self._reply_timeout_seconds,
        )

    @staticmethod
    def _current_running_loop() -> asyncio.AbstractEventLoop | None:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _resolve_owner_loop(self) -> asyncio.AbstractEventLoop:
        owner_loop = self._owner_loop
        if owner_loop is not None and owner_loop.is_closed():
            # A socket and a contended lock both belong to the original event loop.
            self._rcon = None
            self._command_lock = asyncio.Lock()
            owner_loop = None
        if owner_loop is None:
            owner_loop = asyncio.get_running_loop()
            self._owner_loop = owner_loop
        return owner_loop

    async def setup(self) -> None:
        async def _setup_on_owner_loop() -> None:
            async with self._command_lock:
                await self._setup_locked()

        await run_on_loop(self._resolve_owner_loop(), _setup_on_owner_loop)

    async def _connect_locked(self) -> AsyncRCONClient:
        client = AsyncRCONClient(self._host, self._port, self._password)
        try:
            async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS):
                await client.connect()
            if not self.app_alive():
                raise RuntimeError("The server stopped during RCON setup.")
        except BaseException:
            await self._close(client)
            raise
        self._rcon = client
        log.info("RCON connected: label=%s host=%s port=%s", self._label, self._host, self._port)
        return client

    async def _setup_locked(self) -> None:
        if self._rcon is not None:
            return
        log.info("RCON setup: label=%s host=%s port=%s", self._label, self._host, self._port)
        for attempt in range(1, self._max_attempts + 1):
            if not self.app_alive():
                raise RuntimeError(f"The server stopped before RCON connected for {self._label}.")
            try:
                await self._connect_locked()
                return
            except (RCONConnectError, TimeoutError) as exc:
                log.warning(
                    "RCON connection failed: label=%s attempt=%s/%s error=%s",
                    self._label, attempt, self._max_attempts, type(exc).__name__,
                )
                if attempt < self._max_attempts:
                    await asyncio.sleep(_RETRY_DELAY_SECONDS)
            except Exception as exc:
                raise RuntimeError(f"RCON setup failed for {self._label} ({type(exc).__name__})") from None
        raise RuntimeError(f"Failed to connect to RCON for {self._label} after {self._max_attempts} attempts")

    async def _recover_locked(self) -> AsyncRCONClient | None:
        """Only startup waits through retries. Live requests get one bounded connection attempt."""
        try:
            return await self._connect_locked()
        except Exception as exc:
            log.warning("RCON reconnect failed: label=%s error=%s", self._label, type(exc).__name__)
            return None

    async def teardown(self) -> None:
        async def _teardown_on_owner_loop() -> None:
            async with self._command_lock:
                await self._teardown_locked()

        await run_on_loop(self._resolve_owner_loop(), _teardown_on_owner_loop)

    async def _close(self, client: AsyncRCONClient) -> None:
        """A transport cleanup failure must not mask cancellation or expose a command."""
        try:
            async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS):
                await client.close()
        except Exception as exc:
            log.warning("RCON close failed: label=%s error=%s", self._label, type(exc).__name__)
        else:
            log.info("RCON disconnected: label=%s", self._label)

    async def _teardown_locked(self) -> None:
        client, self._rcon = self._rcon, None
        if client is not None:
            await self._close(client)

    @property
    def is_connected(self) -> bool:
        return self._rcon is not None

    @overload
    async def send(self, string: str, *, reconnect_on_failure: bool = True) -> str | None: ...
    @overload
    async def send(
        self, string: dict[str, str], *, reconnect_on_failure: bool = True
    ) -> dict[str, str | None] | None: ...

    async def send(
        self, string: str | dict[str, str], *, reconnect_on_failure: bool = True
    ) -> str | dict[str, str | None] | None:
        async def _send_on_owner_loop() -> str | dict[str, str | None] | None:
            async with self._command_lock:
                if not self.app_alive() or (self._rcon is None and not reconnect_on_failure):
                    return None
                client = self._rcon or await self._recover_locked()
                if client is None:
                    return None

                if not config.SILENT_DEBUG:
                    if self._log_payloads:
                        log.debug("Sending RCON command for %s: %s", self._label, string)
                    else:
                        count = 1 if isinstance(string, str) else len(string)
                        log.debug("Sending RCON request: label=%s commands=%d", self._label, count)
                try:
                    async with asyncio.timeout(self._reply_timeout_seconds):
                        if isinstance(string, str):
                            data = await client.send_command(string)
                            result = data.strip() if data else None
                        else:
                            data = await client.send_commands(string)
                            result = {k: v.strip() if v else None for k, v in data.items()} if data else None
                    if not config.SILENT_DEBUG:
                        if self._log_payloads:
                            log.debug("RCON result for %s: %r", self._label, result)
                        else:
                            log.debug("RCON request completed: label=%s has_result=%s", self._label, result is not None)
                    return result
                except asyncio.CancelledError:
                    # Discard an interrupted receive before another command acquires the lock.
                    await self._teardown_locked()
                    raise
                except Exception as xcp:
                    if isinstance(xcp, TimeoutError):
                        log.warning(
                            "RCON reply timed out: label=%s timeout_seconds=%s",
                            self._label, self._reply_timeout_seconds,
                        )
                    elif not self._log_payloads:
                        # A transport exception or its chained traceback can include the payload.
                        log.warning("RCON request failed: label=%s error=%s", self._label, type(xcp).__name__)
                    elif isinstance(xcp, RCONSendError):
                        log.exception("RCON Send: %s", xcp)
                    else:
                        log.warning("RCON send failed: %s | %s", xcp, type(xcp).__name__)
                    await self._teardown_locked()
                    if reconnect_on_failure and self.app_alive():
                        # The command may have arrived even if its reply was lost.
                        await self._recover_locked()
                    return None

        return await run_on_loop(self._resolve_owner_loop(), _send_on_owner_loop)


# AiviA APasz
