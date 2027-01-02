"""Isolated name caches and relay identities."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import identity
from identity import Name_Cache


def make_name_cache(pointer: Path) -> Name_Cache:
    """Build a fresh instance even when the singleton factory is patched."""
    cache = object.__new__(Name_Cache)
    cache.pointer = pointer
    cache.by_id = {}
    cache.by_alias = {}
    cache.by_platform_id = {}
    return cache


@contextmanager
def isolated_name_cache(tmp_path: Path) -> Generator[Name_Cache]:
    """Exercise normal name resolution without reading or migrating the user's cache."""
    cache = make_name_cache(tmp_path / "discord_names.json")
    with patch.object(identity, "Name_Cache", return_value=cache):
        yield cache


class RelayNamesStub:
    def __init__(
        self,
        *,
        parsed_text: str | None = None,
        parsed_mentions: set[int] | None = None,
        relay_display_name: str | None = None,
        discord_fallback_name: str | None = None,
    ) -> None:
        self.names: list[object] = []
        self.parse_mention_calls: list[tuple[str, str | None, tuple[object, ...], object | None]] = []
        self.relay_display_name_calls: list[
            tuple[object, str, str | None, tuple[object, ...], object | None, object | None]
        ] = []
        self._parsed_text = parsed_text
        self._parsed_mentions = set() if parsed_mentions is None else set(parsed_mentions)
        self._relay_display_name = relay_display_name
        self._discord_fallback_name = discord_fallback_name

    def parse_mentions(
        self,
        text: str,
        *,
        scope: str | None = None,
        platforms: tuple[object, ...] = (),
        preferred_platform: object | None = None,
    ) -> tuple[str, set[int]]:
        self.parse_mention_calls.append((text, scope, platforms, preferred_platform))
        return self._parsed_text or text, set(self._parsed_mentions)

    def sync_members(self, members: list[object]) -> int:
        self.names.extend(members)
        return len(members)

    def set_names(self, user: object) -> None:
        self.names.append(user)

    def cached_display_name(
        self,
        user_id: object,
        fallback: str,
        *,
        preferred_guild_id: object | None = None,
    ) -> str:
        del user_id, preferred_guild_id
        return fallback

    def discord_display_name(
        self,
        user_id: object,
        fallback: str,
        *,
        fallback_display_name: str | None = None,
    ) -> str:
        del user_id
        return fallback_display_name or fallback

    def discord_identity_label(self, global_name: str | None, username: str | None) -> str | None:
        return global_name or username

    def relay_display_name(
        self,
        user_id: object,
        fallback: str,
        *,
        scope: str | None = None,
        platforms: tuple[object, ...] = (),
        preferred_platform: object | None = None,
        preferred_guild_id: object | None = None,
    ) -> str:
        self.relay_display_name_calls.append(
            (user_id, fallback, scope, platforms, preferred_platform, preferred_guild_id)
        )
        return self._relay_display_name or fallback

    def discord_fallback_name(
        self,
        user_id: object,
        fallback: str,
        *,
        scope: str | None = None,
        fallback_display_name: str | None = None,
    ) -> str:
        del user_id, scope
        return self._discord_fallback_name or fallback_display_name or fallback
