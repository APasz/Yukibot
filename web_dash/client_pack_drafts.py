from __future__ import annotations

from pathlib import Path
from typing import cast
from uuid import uuid4

from diskcache import Cache

from cache_safety import prepare_disk_cache_directory
from web_api.mod_models import DraftRevision, ModPackDraft

type ClientPackDraftKey = tuple[str, str, str]


class ClientPackDraftStore:
    """Persistent shared client-pack changelog drafts owned by the dashboard."""

    def __init__(self, directory: Path | None) -> None:
        self._cache = Cache(directory=prepare_disk_cache_directory(directory))

    @staticmethod
    def _key(node_name: str, app_name: str) -> ClientPackDraftKey:
        return (
            "client_pack_changelog",
            node_name.strip().casefold(),
            app_name.strip().casefold(),
        )

    def get(self, node_name: str, app_name: str) -> ModPackDraft:
        # Tags keep the existing cache keys and raw text values readable across upgrades.
        value, tag = cast(tuple[object, object], self._cache.get(self._key(node_name, app_name), tag=True))
        if value is None:
            return ModPackDraft(revision=None, changelog="")
        return ModPackDraft.model_validate({"revision": "legacy" if tag is None else tag, "changelog": value})

    def save(self, node_name: str, app_name: str, draft: ModPackDraft) -> ModPackDraft | None:
        """Return None if another editor has already changed this revision."""
        with self._cache.transact(retry=True):
            if self.get(node_name, app_name).revision != draft.revision:
                return None
            saved = ModPackDraft(revision=uuid4().hex, changelog=draft.changelog)
            if not self._cache.set(self._key(node_name, app_name), saved.changelog, tag=saved.revision):
                raise RuntimeError("Failed to persist the client-pack changelog draft.")
            return saved

    def clear(self, node_name: str, app_name: str, revision: DraftRevision) -> bool:
        """Publishing may take minutes. Keep any draft saved during that time."""
        with self._cache.transact(retry=True):
            if self.get(node_name, app_name).revision != revision:
                return False
            return self._cache.delete(self._key(node_name, app_name))

    def close(self) -> None:
        self._cache.close()


__all__ = ("ClientPackDraftStore",)
