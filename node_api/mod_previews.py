"""Bounded, editor-owned reviews for Mods workspace operations."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from weakref import ref

from fastapi import HTTPException

from apps._app import App

STALE_CATALOGUE = "The mod catalogue changed. Review the latest inventory before retrying."
_PREVIEW_LIFETIME = timedelta(minutes=15)


def preview_expiry(remaining: timedelta | None = None) -> datetime:
    lifetime = _PREVIEW_LIFETIME if remaining is None else min(_PREVIEW_LIFETIME, remaining)
    return datetime.now(UTC) + lifetime


@dataclass(frozen=True, slots=True)
class ModPreview:
    app: ref[App]
    actor: int
    revision: str
    expires: datetime


def retain_preview[T: ModPreview](cache: dict[str, T], item: T, *, limit: int) -> str:
    now = datetime.now(UTC)
    for key, previous in tuple(cache.items()):
        if previous.expires <= now or previous.app() is None:
            del cache[key]
    if len(cache) >= limit:
        del cache[next(iter(cache))]
    key = token_hex(16)
    cache[key] = item
    return key


def require_preview[T: ModPreview](cache: dict[str, T], key: str, app: App, actor: int, revision: str) -> T:
    """Leave consumption until the caller has checked the operation-specific selection."""
    item = cache.get(key)
    if not item or item.app() is not app or item.actor != actor or item.expires <= datetime.now(UTC):
        raise HTTPException(412, "Preview unavailable. Review the mod selection again.")
    if item.revision != revision:
        raise HTTPException(412, STALE_CATALOGUE)
    return item
