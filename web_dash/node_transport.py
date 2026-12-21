"""HTTP transport policy and lifecycle for Portal node requests."""

from __future__ import annotations

from math import isfinite
from typing import Literal, Protocol

from pydantic import ValidationError

from apps._setting_metadata import SETTING_ISSUES, SettingIssue
from http_sessions import ThreadLocalHttpSessions

from .backend import ModWebDashboardBackend
from .constants import (
    _REMOTE_NODE_CIRCUIT_BREAK_SECONDS,
    _REMOTE_NODE_GET_MAX_ATTEMPTS,
    _REMOTE_NODE_GET_RETRY_DELAY_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    _REMOTE_NODE_STREAM_CHUNK_SIZE_BYTES,
    _REMOTE_NODE_TOKEN_TTL_SECONDS,
    log,
)
from .download_progress import (
    DOWNLOAD_TRANSFER_QUERY_PARAMETER,
    DownloadStreamingResponse,
)
from .json_helpers import _json_object, _json_request_object
from .runtime_imports import (
    AbstractEventLoop,
    AsyncIterator,
    Mapping,
    ModWebUser,
    NodeAccessGrant,
    NodeApiScope,
    Request,
    StarletteResponse,
    aiohttp,
    asyncio,
    cast,
    config,
    issue_node_token,
    json,
    requests,
    threading,
    time,
    urlencode,
)
from .types import ModWebNodeLink, RemoteNodeCircuitOpenError, RemoteNodeCircuitState
from .utils import _http_exception

_DEVELOPMENT_UNAUTHENTICATED_NODE_TOKEN = "development-unauthenticated"


class NodeHttpContext(Protocol):
    async def _remote_http_client(
        self, *, websocket: bool = False
    ) -> aiohttp.ClientSession: ...

    def _remote_token(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
    ) -> str: ...

    @staticmethod
    def _remote_node_monitor_token(*, node: ModWebNodeLink) -> str: ...

    @staticmethod
    def _portal_app_install_recovery_token(*, node: ModWebNodeLink) -> str: ...

    @staticmethod
    def _absolute_node_api_base_url(api_base_url: str) -> str: ...


class NodeHttpError(RuntimeError):
    def __init__(
        self, *, url: str, status_code: int, detail: str, issues: tuple[SettingIssue, ...] = (),
    ) -> None:
        self.issues = issues
        self.url = url
        self.status_code = status_code
        self.detail = detail
        super().__init__(
            f"Remote node rejected the request: url={url} status={status_code} detail={detail}"
        )

    @classmethod
    async def from_response(cls, url: str, response: aiohttp.ClientResponse) -> NodeHttpError:
        message, issues = await cls.response_error(response)
        return cls(url=url, status_code=response.status, detail=message, issues=issues)

    @staticmethod
    async def response_error(response: aiohttp.ClientResponse) -> tuple[str, tuple[SettingIssue, ...]]:
        text = await response.text()
        try:
            payload: object = cast(object, json.loads(text))
        except ValueError:
            payload = None
        detail = cast(Mapping[object, object], payload).get("detail") if isinstance(payload, Mapping) else None
        if response.status == 400 and isinstance(detail, list):
            try:
                issues = SETTING_ISSUES.validate_python(detail)
            except ValidationError:
                return "Invalid request.", ()
            return issues[0].msg, issues
        message = detail if isinstance(detail, str) and detail else text or response.reason or ""
        return message, ()


def _remote_map_unavailable_error(
    *,
    node: ModWebNodeLink,
    error: Exception,
    automatic_retry: bool,
) -> Exception:
    timed_out = isinstance(error, asyncio.TimeoutError)
    reason = "did not respond in time" if timed_out else "is temporarily unavailable"
    recovery = (
        "The map will retry automatically."
        if automatic_retry
        else "Refresh the map to check whether the change was applied before trying again."
    )
    return _http_exception(
        504 if timed_out else 503, f"{node.label} {reason}. {recovery}"
    )


class NodeHttpTransport:
    """Own reusable connections and policy; domain readers only consume JSON."""

    def __init__(
        self, *, context: NodeHttpContext, backend: ModWebDashboardBackend
    ) -> None:
        self._context = context
        self._backend = backend
        self._remote_http_session: aiohttp.ClientSession | None = None
        self._remote_websocket_session: aiohttp.ClientSession | None = None
        self._remote_http_session_loop: AbstractEventLoop | None = None
        self._remote_sync_http_sessions = ThreadLocalHttpSessions()
        self._remote_node_circuit_lock = threading.Lock()
        self._remote_node_circuits: dict[str, RemoteNodeCircuitState] = {}

    def sync_client(self) -> requests.Session:
        return self._remote_sync_http_sessions.session()

    async def http_client(self, *, websocket: bool = False) -> aiohttp.ClientSession:
        current_loop = asyncio.get_running_loop()
        if (
            self._remote_http_session_loop is not None
            and self._remote_http_session_loop is not current_loop
        ):
            await self.close()
        session = (
            self._remote_websocket_session if websocket else self._remote_http_session
        )
        if session is None or session.closed:
            session = aiohttp.ClientSession(
                timeout=self.client_timeout(
                    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS, streaming=websocket
                ),
                connector=aiohttp.TCPConnector(
                    limit=100, limit_per_host=20, ttl_dns_cache=300
                ),
            )
            if websocket:
                self._remote_websocket_session = session
            else:
                self._remote_http_session = session
            self._remote_http_session_loop = current_loop
        return session

    async def close(self) -> None:
        owner_loop = self._remote_http_session_loop
        if (
            owner_loop is not None
            and owner_loop is not asyncio.get_running_loop()
            and owner_loop.is_running()
        ):
            raise RuntimeError(
                "Remote HTTP clients belong to another running event loop."
            )
        http_session = self._remote_http_session
        websocket_session = self._remote_websocket_session
        self._remote_http_session = None
        self._remote_websocket_session = None
        self._remote_http_session_loop = None
        try:
            self._remote_sync_http_sessions.close()
        finally:
            try:
                if http_session is not None and not http_session.closed:
                    await http_session.close()
            finally:
                if websocket_session is not None and not websocket_session.closed:
                    await websocket_session.close()

    async def request_json(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser | None,
        method: Literal["GET", "PUT", "POST", "DELETE"] = "GET",
        json_payload: Mapping[str, object] | None = None,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        passthrough_errors: bool = False,
    ) -> dict[str, object]:
        if method == "GET":
            self.raise_if_circuit_open(node)
        if user is None:
            if method != "GET" or app_name is not None:
                raise ValueError("Portal background requests must be node-level reads.")
            if scopes == (NodeApiScope.APPS_READ,):
                token = self._context._remote_node_monitor_token(node=node)
            elif scopes == (NodeApiScope.OPERATIONS_READ,):
                token = self._context._portal_app_install_recovery_token(node=node)
            else:
                raise ValueError(
                    "Portal background requests have unsupported node API scopes."
                )
        else:
            token = self._context._remote_token(
                node=node, app_name=app_name, scopes=scopes, user=user
            )
        node_api_base_url = self._context._absolute_node_api_base_url(node.api_base_url)
        url: str = f"{node_api_base_url.rstrip('/')}/{path.lstrip('/')}"
        session = await self._context._remote_http_client()
        request_timeout = self.client_timeout(timeout)
        max_attempts = _REMOTE_NODE_GET_MAX_ATTEMPTS if method == "GET" else 1
        for attempt in range(1, max_attempts + 1):
            try:
                if method == "GET":
                    response_context = session.get(
                        url,
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=request_timeout,
                    )
                else:
                    response_context = session.request(
                        method,
                        url,
                        headers={"Authorization": f"Bearer {token}"},
                        json=_json_request_object(json_payload),
                        timeout=request_timeout,
                    )
                async with response_context as response:
                    if response.status >= 400:
                        raise await NodeHttpError.from_response(url, response)
                    try:
                        payload: object = cast(object, await response.json())
                    except (
                        aiohttp.ContentTypeError,
                        ValueError,
                        json.JSONDecodeError,
                    ) as xcp:
                        raise RuntimeError(
                            "Remote node returned invalid JSON."
                        ) from xcp
                if method == "GET":
                    self.record_success(node)
                return _json_object(payload, context="Remote node response")
            except (aiohttp.ClientError, asyncio.TimeoutError) as xcp:
                if attempt >= max_attempts:
                    if method == "GET":
                        self.record_failure(node)
                    if passthrough_errors:
                        raise _remote_map_unavailable_error(
                            node=node,
                            error=xcp,
                            automatic_retry=method == "GET",
                        ) from xcp
                    raise RuntimeError(
                        f"Remote node request failed: url={url} error={type(xcp).__name__}: {xcp}"
                    ) from xcp
                log.warning(
                    "Remote node GET failed; retrying: url=%s attempt=%s/%s error=%s: %s",
                    url,
                    attempt,
                    max_attempts,
                    type(xcp).__name__,
                    xcp,
                )
                await asyncio.sleep(_REMOTE_NODE_GET_RETRY_DELAY_SECONDS)
            except NodeHttpError as xcp:
                if method == "GET" and xcp.status_code in {500, 502, 503, 504}:
                    self.record_failure(node)
                if passthrough_errors:
                    raise _http_exception(xcp.status_code, xcp.detail) from xcp
                raise
        raise RuntimeError("Remote node request attempts were unexpectedly exhausted.")

    def raise_if_circuit_open(self, node: ModWebNodeLink) -> None:
        now = time.monotonic()
        key = node.node_name.casefold()
        with self._remote_node_circuit_lock:
            state = self._remote_node_circuits.get(key)
            if state is None or state.retry_after_seconds <= now:
                return
            raise RemoteNodeCircuitOpenError(
                node_name=node.node_name,
                retry_after_seconds=state.retry_after_seconds - now,
            )

    def record_success(self, node: ModWebNodeLink) -> None:
        key = node.node_name.casefold()
        with self._remote_node_circuit_lock:
            self._remote_node_circuits.pop(key, None)

    def record_failure(self, node: ModWebNodeLink) -> None:
        key = node.node_name.casefold()
        with self._remote_node_circuit_lock:
            self._remote_node_circuits[key] = RemoteNodeCircuitState(
                retry_after_seconds=time.monotonic()
                + _REMOTE_NODE_CIRCUIT_BREAK_SECONDS,
            )

    async def request_bytes(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> tuple[bytes, str | None, tuple[tuple[str, str], ...]]:
        token: str = self._context._remote_token(
            node=node, app_name=app_name, scopes=scopes, user=user
        )
        node_api_base_url = self._context._absolute_node_api_base_url(node.api_base_url)
        url: str = f"{node_api_base_url.rstrip('/')}/{path.lstrip('/')}"
        try:
            session = await self._context._remote_http_client()
            async with session.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self.client_timeout(timeout),
            ) as response:
                if response.status >= 400:
                    raise RuntimeError(
                        f"Remote node rejected the request: url={url} status={response.status} "
                        f"detail={await self.response_detail(response)}"
                    )
                content = await response.read()
                media_type = response.headers.get("Content-Type")
                forwarded_headers = tuple(
                    (header_name, header_value)
                    for header_name in (
                        "Cache-Control",
                        "ETag",
                        "Last-Modified",
                        "Expires",
                    )
                    if (header_value := response.headers.get(header_name))
                )
                return content, media_type, forwarded_headers
        except (aiohttp.ClientError, asyncio.TimeoutError) as xcp:
            raise RuntimeError(
                f"Remote node request failed: url={url} error={type(xcp).__name__}: {xcp}"
            ) from xcp

    async def stream_response(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
        query: Mapping[str, object] | None = None,
        json_payload: Mapping[str, object] | None = None,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        request: Request | None = None,
        passthrough_errors: bool = False,
    ) -> StarletteResponse:
        transfer_id: int | None = None
        range_requested = request is not None and "range" in request.headers
        raw_transfer_id = (
            None
            if request is None
            else request.query_params.get(DOWNLOAD_TRANSFER_QUERY_PARAMETER)
        )
        if raw_transfer_id is not None:
            try:
                requested_transfer_id = int(raw_transfer_id)
            except ValueError as xcp:
                raise _http_exception(
                    400, "Invalid download transfer identifier."
                ) from xcp
            if self._backend.claim_download_transfer(
                transfer_id=requested_transfer_id,
                user_id=user.discord_id,
                resume=range_requested,
            ):
                transfer_id = requested_transfer_id

        try:
            token = self._context._remote_token(
                node=node, app_name=app_name, scopes=scopes, user=user
            )
            node_api_base_url = self._context._absolute_node_api_base_url(
                node.api_base_url
            )
            url = f"{node_api_base_url.rstrip('/')}/{path.lstrip('/')}"
            if query:
                url = f"{url}?{urlencode(query, doseq=True)}"
            session = await self._context._remote_http_client()
            upstream_headers = {
                "Authorization": f"Bearer {token}",
                "Accept-Encoding": "identity",
            }
            if request is not None:
                for header in (
                    "Range",
                    "If-Range",
                    "If-None-Match",
                    "If-Modified-Since",
                ):
                    if (value := request.headers.get(header)) is not None:
                        upstream_headers[header] = value
            timeout_config = self.client_timeout(timeout, streaming=True)
            if json_payload is None:
                response_context = session.get(
                    url, headers=upstream_headers, timeout=timeout_config, auto_decompress=False
                )
            else:
                response_context = session.post(
                    url, json=json_payload, headers=upstream_headers, timeout=timeout_config, auto_decompress=False
                )
            request_started_at = time.perf_counter()
            try:
                response: aiohttp.ClientResponse = await response_context.__aenter__()
            except (aiohttp.ClientError, asyncio.TimeoutError) as xcp:
                if passthrough_errors:
                    raise _remote_map_unavailable_error(
                        node=node, error=xcp, automatic_retry=True
                    ) from xcp
                raise RuntimeError(
                    f"Remote node request failed: url={url} error={type(xcp).__name__}: {xcp}"
                ) from xcp
            if request is not None:
                log.info(
                    "Remote download response: node=%s app=%s status=%s partial_requested=%s bytes=%s headers_seconds=%.3f",
                    node.node_name,
                    app_name,
                    response.status,
                    range_requested,
                    response.content_length,
                    time.perf_counter() - request_started_at,
                )

            upstream_closed = False

            async def close_upstream() -> None:
                nonlocal upstream_closed
                if not upstream_closed:
                    upstream_closed = True
                    await response_context.__aexit__(None, None, None)

            try:
                if (
                    response.status >= 400
                    and response.status != 416
                    and not passthrough_errors
                ):
                    raise await NodeHttpError.from_response(url, response)
                forwarded_headers = {
                    header_name: header_value
                    for header_name in (
                        "Cache-Control",
                        "Content-Disposition",
                        "X-Content-Type-Options",
                        "Content-Length",
                        "Content-Encoding",
                        "ETag",
                        "Expires",
                        "Last-Modified",
                        "Accept-Ranges",
                        "Content-Range",
                        "X-Yukibot-Map-Source",
                        "X-Yukibot-Map-Cache-Updated-At",
                    )
                    if (header_value := response.headers.get(header_name))
                }
                forwarded_headers["Referrer-Policy"] = "no-referrer"
                if response.status == 304:
                    await close_upstream()
                    if transfer_id is not None:
                        self._backend.complete_transfer(
                            transfer_id=transfer_id,
                            detail_text="Download is already cached.",
                        )
                    return StarletteResponse(status_code=304, headers=forwarded_headers)

                async def stream_body() -> AsyncIterator[bytes]:
                    async for chunk in response.content.iter_chunked(
                        _REMOTE_NODE_STREAM_CHUNK_SIZE_BYTES
                    ):
                        if chunk:
                            yield chunk

                download_response = DownloadStreamingResponse(
                    stream_body(),
                    media_type=response.headers.get("Content-Type"),
                    headers=forwarded_headers,
                    close_upstream=close_upstream,
                    backend=self._backend,
                    transfer_id=transfer_id,
                    total_bytes=response.content_length,
                    status_code=response.status,
                )
                if transfer_id is not None:
                    self._backend.update_transfer_progress(
                        transfer_id=transfer_id,
                        progress_percent=download_response.initial_progress_percent,
                        detail_text="Resuming download…"
                        if response.status == 206
                        else "Sending download…",
                    )
                return download_response
            except BaseException:
                await close_upstream()
                raise
        except BaseException as xcp:
            if transfer_id is not None:
                detail = (
                    "Download preparation was cancelled."
                    if isinstance(xcp, asyncio.CancelledError)
                    else "Could not prepare the download. Try downloading again."
                )
                self._backend.fail_transfer(transfer_id=transfer_id, detail_text=detail)
            raise

    @staticmethod
    def client_timeout(
        timeout: float | tuple[float, float],
        *,
        streaming: bool = False,
    ) -> aiohttp.ClientTimeout:
        """Bound complete API requests while allowing active transfers to continue."""
        if isinstance(timeout, tuple):
            connect_timeout, read_timeout = timeout
            total_timeout = connect_timeout + read_timeout
        else:
            connect_timeout = read_timeout = total_timeout = timeout
        if not all(
            isfinite(value) and value > 0
            for value in (connect_timeout, read_timeout, total_timeout)
        ):
            raise ValueError("Remote request timeouts must be positive finite numbers.")
        return aiohttp.ClientTimeout(
            total=None if streaming else total_timeout,
            connect=connect_timeout,
            sock_connect=connect_timeout,
            sock_read=read_timeout,
        )

    @staticmethod
    async def response_detail(response: aiohttp.ClientResponse) -> str:
        message, _ = await NodeHttpError.response_error(response)
        return message

    def user_token(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
    ) -> str:
        secret: str | None = config.MOD_WEB_SERVER.token_secret
        if secret is None:
            if config.INDEV or config.ALLOW_UNAUTH_NODE_API:
                return _DEVELOPMENT_UNAUTHENTICATED_NODE_TOKEN
            raise RuntimeError(
                "NODE_API_TOKEN_SECRET is required to proxy remote nodes."
            )
        return issue_node_token(
            secret=secret,
            grant=NodeAccessGrant(
                subject=f"web:{user.discord_id}",
                node=node.node_name,
                app=app_name,
                scopes=frozenset[NodeApiScope](scopes),
                expires_at=int(time.time()) + _REMOTE_NODE_TOKEN_TTL_SECONDS,
            ),
        )

    @staticmethod
    def monitor_token(*, node: ModWebNodeLink) -> str:
        """Issue the narrow read-only token used by Portal's node monitor."""

        secret: str | None = config.MOD_WEB_SERVER.token_secret
        if secret is None:
            raise RuntimeError(
                "NODE_API_TOKEN_SECRET is required to monitor remote nodes."
            )
        return issue_node_token(
            secret=secret,
            grant=NodeAccessGrant(
                subject="portal:node-monitor",
                node=node.node_name,
                app=None,
                scopes=frozenset({NodeApiScope.APPS_READ}),
                expires_at=int(time.time()) + _REMOTE_NODE_TOKEN_TTL_SECONDS,
            ),
        )

    @staticmethod
    def recovery_token(*, node: ModWebNodeLink) -> str:
        """Issue the least-privilege token for Portal app-install recovery."""

        secret: str | None = config.MOD_WEB_SERVER.token_secret
        if secret is None:
            if config.INDEV or config.ALLOW_UNAUTH_NODE_API:
                return _DEVELOPMENT_UNAUTHENTICATED_NODE_TOKEN
            raise RuntimeError(
                "NODE_API_TOKEN_SECRET is required to recover Portal app installs."
            )
        return issue_node_token(
            secret=secret,
            grant=NodeAccessGrant(
                subject="portal:app-install-recovery",
                node=node.node_name,
                app=None,
                scopes=frozenset({NodeApiScope.OPERATIONS_READ}),
                expires_at=int(time.time()) + _REMOTE_NODE_TOKEN_TTL_SECONDS,
            ),
        )

    @staticmethod
    def sync_response_detail(response: requests.Response) -> str:
        try:
            payload: object = cast(object, response.json())
        except ValueError:
            return response.text or response.reason
        if isinstance(payload, Mapping):
            detail: object | None = cast(Mapping[object, object], payload).get("detail")
            if isinstance(detail, str) and detail:
                return detail
        return response.text or response.reason
