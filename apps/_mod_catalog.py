"""Source-neutral mod inventory primitives.

The existing :mod:`apps._mod` implementation remains the local-filesystem
source.  This module deliberately keeps source identity and inventory data
separate from that implementation so a remote source does not need to imitate
filesystem paths or placement-marker filenames.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from _async_utils import run_blocking
from apps._config import (
    ClientPackConfig,
    ClientPackPolicy,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModPlacement,
    ModPlatformMetadata,
    ModType,
)
from apps._mod_models import (
    ModAction as ModAction,
    ModReference as ModReference,
    ModSourceKind as ModSourceKind,
    ModSourceStatus as ModSourceStatus,
)
from apps._mod import Mod, Mod_Manager


@dataclass(frozen=True, slots=True)
class ModArtifact:
    """A local artifact supplied by a source, if one is available."""

    path: Path
    archive_name: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            raise TypeError("Mod artifact path must be a Path.")
        if not isinstance(self.archive_name, str) or not self.archive_name:
            raise ValueError("Mod artifact archive name must be non-empty text.")


@dataclass(frozen=True, slots=True)
class ModInventoryEntry:
    """A source-neutral snapshot rendered by mod-management clients.

    ``artifact`` is intentionally optional: remote sources can report a
    configured or mounted mod without exposing a local download path.
    """

    reference: ModReference
    available_actions: frozenset[ModAction]
    name: str
    friendly: str
    enabled: bool
    mod_type: ModType
    coremod: bool
    downloadable: bool
    download_block_reason: ModDownloadBlockReason | None
    download_block_label: str | None
    origin: str
    version: str | None
    added: datetime
    placement: ModPlacement
    server_loadable: bool
    client_pack_eligible: bool
    artifact: ModArtifact | None
    client_required: bool = False
    title_truncated: bool = False
    description: str | None = None
    notes: str | None = None
    client_path: Path | None = None
    mod_pages: tuple[ModPageLink, ...] = ()
    metadata_overrides: ModMetadataOverrides = field(default_factory=ModMetadataOverrides)
    client_pack: ClientPackConfig = field(default_factory=ClientPackConfig)
    platforms: ModPlatformMetadata = field(default_factory=ModPlatformMetadata)

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Mod inventory entry name must be non-empty.")
        if not self.friendly:
            raise ValueError("Mod inventory entry friendly name must be non-empty.")
        if any(not isinstance(action, ModAction) for action in self.available_actions):
            raise TypeError("Mod inventory entry actions must be ModAction values.")
        if not isinstance(self.client_required, bool):
            raise TypeError("Mod inventory entry client-required state must be a bool.")
        if self.enabled is not self.placement.enabled:
            raise ValueError("Mod inventory entry enabled state conflicts with placement.")
        if self.server_loadable is not self.placement.server_loadable:
            raise ValueError("Mod inventory entry server-loadable state conflicts with placement.")

    @property
    def artifact_available(self) -> bool:
        return self.artifact is not None and self.artifact.path.exists()

    @classmethod
    def from_local_mod(cls, mod: Mod) -> ModInventoryEntry:
        """Build the source-neutral view of one legacy filesystem mod."""

        artifact_path = mod.storage_path
        artifact = ModArtifact(path=artifact_path, archive_name=mod.logical_archive_name)
        return cls(
            reference=ModReference.local(mod.cfg.installation_id.hex),
            available_actions=_local_available_actions(mod),
            name=mod.name,
            friendly=mod.friendly,
            enabled=mod.cfg.enabled,
            mod_type=mod.mod_type,
            coremod=mod.is_coremod_type,
            downloadable=mod.downloadable,
            download_block_reason=mod.download_block_reason,
            download_block_label=mod.download_block_label,
            origin=mod.origin,
            version=mod.version,
            added=mod.added,
            placement=mod.cfg.placement,
            server_loadable=mod.server_loadable,
            client_pack_eligible=mod.client_pack_eligible,
            artifact=artifact,
            description=mod.description,
            notes=mod.cfg.notes,
            client_path=mod.client_path,
            mod_pages=mod.cfg.mod_pages,
            metadata_overrides=mod.cfg.metadata_overrides,
            client_pack=mod.cfg.client_pack,
            platforms=mod.cfg.platforms,
        )


def _local_available_actions(mod: Mod) -> frozenset[ModAction]:
    actions = {ModAction.UPDATE_NOTES}
    if mod.file_mutation_error is None:
        actions.add(ModAction.DELETE)
        if mod.server_loadable:
            actions.add(ModAction.DISABLE if mod.cfg.enabled else ModAction.ENABLE)
    if not mod.is_builtin:
        actions.add(ModAction.UPDATE_PROPERTIES)
        if not mod.mod_type.classification_locked:
            actions.add(ModAction.TOGGLE_COREMOD)
        if not mod.downloadable or mod.cfg.client_pack.policy is ClientPackPolicy.REQUIRED:
            actions.add(ModAction.TOGGLE_DOWNLOAD_BLOCK)
    if mod.downloadable:
        actions.add(ModAction.DOWNLOAD)
    return frozenset(actions)


class ModInventorySource(Protocol):
    """A source that contributes source-neutral entries to an app catalog."""

    @property
    def kind(self) -> ModSourceKind: ...

    @property
    def label(self) -> str: ...

    @property
    def status(self) -> ModSourceStatus: ...

    async def refresh(self) -> None: ...

    def list_entries(self) -> tuple[ModInventoryEntry, ...]: ...


class LocalModSource:
    """Adapter exposing ``Mod_Manager`` through the source-neutral catalog."""

    kind = ModSourceKind.LOCAL
    label = ModSourceKind.LOCAL.label

    def __init__(self, manager: Mod_Manager) -> None:
        self._manager = manager

    async def refresh(self) -> None:
        await self._manager.reload_mods()

    def invalidate(self) -> None:
        """Local inventory has no source-specific cache to invalidate."""

    @property
    def status(self) -> ModSourceStatus:
        return ModSourceStatus.ready(self.kind, label=self.label)

    def list_entries(self) -> tuple[ModInventoryEntry, ...]:
        return tuple(ModInventoryEntry.from_local_mod(mod) for mod in self._manager.list_mods())


class ModCatalog:
    """Aggregates inventory sources while preserving source-qualified identity."""

    def __init__(self, sources: Iterable[ModInventorySource]) -> None:
        source_values = tuple(sources)
        source_kinds = tuple(source.kind for source in source_values)
        if not source_values:
            raise ValueError("Mod catalog requires at least one source.")
        if any(not isinstance(kind, ModSourceKind) for kind in source_kinds):
            raise TypeError("Mod catalog source kinds must be ModSourceKind values.")
        if len(source_kinds) != len(set(source_kinds)):
            raise ValueError("Mod catalog source kinds must be unique.")
        self._sources = source_values
        self._source_snapshots: dict[ModSourceKind, tuple[ModInventoryEntry, ...]] = {}
        self._source_statuses: dict[ModSourceKind, ModSourceStatus] = {
            source.kind: self._status_for_source(source) for source in source_values
        }

    @property
    def sources(self) -> tuple[ModInventorySource, ...]:
        return self._sources

    @property
    def source_statuses(self) -> tuple[ModSourceStatus, ...]:
        """Return health information in configured-source order."""

        return tuple(self._source_statuses[source.kind] for source in self._sources)

    async def refresh(self) -> None:
        if len(self._sources) == 1:
            await self._refresh(self._sources[0])
            return
        # Wait for all providers before releasing the workspace lock, even when one fails.
        results = await asyncio.gather(*(self._refresh(source) for source in self._sources), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def source(self, kind: ModSourceKind) -> ModInventorySource:
        """Return one configured source by its stable kind."""

        if not isinstance(kind, ModSourceKind):
            raise TypeError("Mod catalog source kind must be a ModSourceKind.")
        for source in self._sources:
            if source.kind is kind:
                return source
        raise LookupError(f"Mod catalog has no {kind.label} source.")

    async def refresh_source(self, kind: ModSourceKind, *, invalidate: bool = False) -> None:
        """Refresh one source without touching unrelated inventory providers.

        ``invalidate`` is intentionally source-level.  It lets a source bypass
        its own TTL without introducing a catalog-wide polling policy.
        """

        source = self.source(kind)
        if invalidate:
            self._invalidate_source(source)
        await self._refresh(source)

    async def _refresh(self, source: ModInventorySource) -> None:
        await source.refresh()
        await self.capture_source(source)

    async def capture_source(self, source: ModInventorySource) -> None:
        """Snapshot current entries and status without contacting the provider."""
        if self.source(source.kind) is not source:
            raise ValueError("Cannot capture an unregistered mod source.")
        if isinstance(source, LocalModSource):
            entries = await run_blocking(self._entries_for_source, source)
        else:
            entries = self._entries_for_source(source)
        status = self._status_for_source(source)
        self._source_snapshots[source.kind] = entries
        self._source_statuses[source.kind] = status

    def list_entries(self) -> tuple[ModInventoryEntry, ...]:
        """Return entries in configured-source order and source-owned entry order."""
        if len(self._sources) == 1:
            return self._snapshot(self._sources[0])
        return tuple(entry for source in self._sources for entry in self._snapshot(source))

    def _snapshot(self, source: ModInventorySource) -> tuple[ModInventoryEntry, ...]:
        entries = self._source_snapshots.get(source.kind)
        return entries if entries is not None else self._entries_for_source(source)

    def get(self, reference: ModReference | str) -> ModInventoryEntry:
        if isinstance(reference, str):
            resolved_reference = ModReference.from_id(reference)
        elif isinstance(reference, ModReference):
            resolved_reference = reference
        else:
            raise TypeError("Mod catalog reference must be a ModReference or ID string.")
        for entry in self.list_entries():
            if entry.reference == resolved_reference:
                return entry
        raise LookupError(f"No such managed mod: {resolved_reference.id}")

    @staticmethod
    def _status_for_source(source: ModInventorySource) -> ModSourceStatus:
        status = source.status
        if status.source is not source.kind:
            raise ValueError("Mod catalog source status belongs to a different source kind.")
        return status

    @staticmethod
    def _invalidate_source(source: ModInventorySource) -> None:
        source_invalidator = getattr(source, "invalidate", None)
        if source_invalidator is None:
            return
        if not callable(source_invalidator):
            raise TypeError("Mod catalog source invalidator must be callable.")
        source_invalidator()

    def _entries_for_source(self, source: ModInventorySource) -> tuple[ModInventoryEntry, ...]:
        source_entries = source.list_entries()
        if not isinstance(source_entries, tuple):
            raise TypeError("Mod catalog sources must return entries as a tuple.")
        if source_entries is self._source_snapshots.get(source.kind):
            return source_entries
        # Source kinds are unique, so references can only collide within one snapshot.
        references: set[ModReference] = set()
        for entry in source_entries:
            if not isinstance(entry, ModInventoryEntry):
                raise TypeError("Mod catalog sources must return ModInventoryEntry values.")
            if entry.reference.source is not source.kind:
                raise ValueError("Mod catalog source returned an entry for a different source kind.")
            if entry.reference in references:
                raise ValueError("Mod catalog contains duplicate source references.")
            references.add(entry.reference)
        return source_entries


__all__ = (
    "LocalModSource",
    "ModAction",
    "ModArtifact",
    "ModCatalog",
    "ModInventoryEntry",
    "ModInventorySource",
    "ModReference",
    "ModSourceKind",
    "ModSourceStatus",
)
