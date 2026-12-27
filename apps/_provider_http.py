"""Shared HTTP client lifetime and error handling for mod providers."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext

from httpx2 import AsyncClient, DecodingError, HTTPError, HTTPStatusError, InvalidURL, TimeoutException
from pydantic import ValidationError

HTTP_ERRORS = (HTTPError, InvalidURL)
PROVIDER_ERRORS = (ValueError, *HTTP_ERRORS)


def provider_session(http: AsyncClient | None = None) -> AbstractAsyncContextManager[AsyncClient]:
    """Own a client for this operation or borrow the caller's configured client."""
    return AsyncClient(timeout=30) if http is None else nullcontext(http)


@asynccontextmanager
async def provider_requests() -> AsyncGenerator[asyncio.TaskGroup]:
    """Cancel and drain related requests before reporting one failure for the provider."""
    try:
        async with asyncio.TaskGroup() as requests:
            yield requests
    except* PROVIDER_ERRORS as failures:
        raise failures.exceptions[0] from None


def provider_message(error: ValueError | HTTPError | InvalidURL) -> str:
    """Keep request URLs, headers and provider payloads out of workspace errors."""
    if isinstance(error, TimeoutException):
        return "The provider timed out."
    if isinstance(error, HTTPStatusError):
        return f"Provider returned HTTP {error.response.status_code}."
    if isinstance(error, InvalidURL):
        return "Invalid provider URL."
    if isinstance(error, (ValidationError, json.JSONDecodeError, UnicodeError, DecodingError)):
        return "Provider returned invalid metadata."
    if isinstance(error, HTTPError):
        return "The provider is offline or unreachable."
    return str(error).strip() or type(error).__name__
