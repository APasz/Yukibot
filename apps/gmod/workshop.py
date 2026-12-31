"""Steam Workshop inventory for Garry's Mod.

The source reports configured Workshop content without trying to subscribe,
download, alter collections, or otherwise manage Steam state. GMod owns the
small set of source-backed configuration mutations separately.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from itertools import batched
from typing import Final, Protocol, cast

import aiohttp

from _json_data import is_mapping
from apps._config import ClientPackConfig, ModPageLink, ModPlacement, ModType
from apps._mod_catalog import (
    ModAction,
    ModInventoryEntry,
    ModReference,
    ModSourceKind,
    ModSourceStatus,
)
from apps._workshop_models import WorkshopState, workshop_id, workshop_url

_STEAM_COLLECTION_DETAILS_URL: Final[str] = (
    "https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/"
)
_STEAM_PUBLISHED_FILE_DETAILS_URL: Final[str] = (
    "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
)
_STEAM_WORKSHOP_BATCH_SIZE: Final[int] = 100
_STEAM_WORKSHOP_REFRESH_TIMEOUT_SECONDS: Final[float] = 12.0
_STEAM_WORKSHOP_CONNECT_TIMEOUT_SECONDS: Final[float] = 4.0
_STEAM_WORKSHOP_READ_TIMEOUT_SECONDS: Final[float] = 8.0
_STEAM_WORKSHOP_METADATA_CACHE_TTL_SECONDS: Final[float] = 10 * 60
_STEAM_WORKSHOP_FAILURE_CACHE_TTL_SECONDS: Final[float] = 30.0


class GmodWorkshopSettings(Protocol):
    """The persisted GMod settings consumed by the read-only source."""

    @property
    def workshop_collection_id(self) -> str | None: ...

    @property
    def workshop_auto_update(self) -> bool: ...

    @property
    def client_content_workshop_ids(self) -> tuple[str, ...]: ...


class _WorkshopSessionFactory(Protocol):
    def __call__(self, *, timeout: aiohttp.ClientTimeout) -> aiohttp.ClientSession: ...


class _SteamWorkshopResponseError(ValueError):
    """A malformed or unavailable public Steam response."""


class _RefreshFailure(Enum):
    COLLECTION = "collection is unavailable."
    ITEMS = "unavailable."


@dataclass(frozen=True, slots=True)
class _WorkshopItemMetadata:
    item_id: str
    title: str
    description: str | None
    added: datetime
    revision: str | None


def _inventory_ids(members: tuple[str, ...], clients: tuple[str, ...]) -> tuple[str, ...]:
    """Keep collection order followed by client-only items in delivery order."""
    if not members:
        return clients
    if not clients:
        return members
    return tuple(dict.fromkeys((*members, *clients)))


class GmodWorkshopSource:
    """Resolve configured GMod Workshop content through public Steam endpoints."""

    kind = ModSourceKind.STEAM_WORKSHOP
    label = ModSourceKind.STEAM_WORKSHOP.label

    def __init__(
        self,
        *,
        settings: Callable[[], GmodWorkshopSettings],
        session_factory: _WorkshopSessionFactory = aiohttp.ClientSession,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._monotonic = monotonic
        self._entries: tuple[ModInventoryEntry, ...] = ()
        self._metadata: dict[str, _WorkshopItemMetadata] = {}
        self._unavailable: set[str] = set()
        self._members: tuple[str, ...] = ()
        self._refresh_at = 0.0
        self._failure: _RefreshFailure | None = None
        self._status = ModSourceStatus.ready(self.kind)

    @property
    def status(self) -> ModSourceStatus:
        return self._status

    @property
    def source_state(self) -> WorkshopState:
        """Combine persisted delivery settings with membership for the selected collection."""
        settings = self._settings()
        collection_id = settings.workshop_collection_id
        previous = self._status.workshop
        if previous and previous.collection_id != collection_id:
            previous = None
        ids = settings.client_content_workshop_ids
        auto_update = settings.workshop_auto_update
        if previous and previous.client_content_ids == ids and previous.auto_update is auto_update:
            return previous
        return WorkshopState(
            collection_id=collection_id,
            collection_title=previous.collection_title if previous else None,
            auto_update=auto_update,
            server_mounted_count=len(self._members) if previous else 0,
            client_content_ids=tuple(item for item in ids if item != collection_id),
        )

    def list_entries(self) -> tuple[ModInventoryEntry, ...]:
        return self._entries

    def server_mounted_item_ids(self) -> tuple[str, ...]:
        state = self._status.workshop
        if state is None or state.collection_id != self._settings().workshop_collection_id:
            return ()
        return self._members

    def is_server_mounted_item(self, item_id: str) -> bool:
        return workshop_id(item_id) in self.server_mounted_item_ids()

    def invalidate(self) -> None:
        """Bypass both the successful refresh interval and failure backoff."""
        self._refresh_at = 0.0

    def reconcile(self) -> None:
        """Project local edits immediately, even when Steam is offline."""
        self._reconcile(self.source_state)

    def _reconcile(self, state: WorkshopState) -> None:
        previous = self._status.workshop
        if state == previous:
            return
        if previous is None or state.collection_id != previous.collection_id:
            self._members = ()
            self._failure = None
            self.invalidate()
        elif state.client_content_ids == previous.client_content_ids:
            # A next-start flag cannot change any row, including offline placeholders.
            self._status = self._status.model_copy(update={"workshop": state})
            return
        self._publish(state)

    def _publish(self, state: WorkshopState, updates: Mapping[str, _WorkshopItemMetadata] | None = None) -> None:
        """Reuse unchanged rows, including stable timestamps for offline placeholders."""
        mounted = set(self._members)
        required = set(state.client_content_ids)
        active = mounted | required
        previous = {row.name: row for row in self._entries}
        if updates:
            for item_id, metadata in updates.items():
                if self._metadata.get(item_id) != metadata:
                    previous.pop(item_id, None)
                    self._metadata[item_id] = metadata
        for removed in self._metadata.keys() - active:
            del self._metadata[removed]
        self._unavailable.intersection_update(active)
        if not active and state.collection_id is None:
            self._failure = None
            self.invalidate()
        missing = self._unavailable | (active - self._metadata.keys())
        cached_members = self._failure is _RefreshFailure.COLLECTION and bool(mounted)
        cached_metadata = not self._unavailable.isdisjoint(self._metadata)
        warning = f"{self.label} {self._failure.value}" if self._failure else None
        if not warning and missing:
            label = "item" if len(missing) == 1 else "items"
            warning = f"{self.label} metadata is unavailable for {len(missing)} configured {label}."
        self._status = ModSourceStatus(
            source=self.kind, label=self.label, healthy=warning is None, warning=warning,
            using_cached_entries=cached_members or cached_metadata, workshop=state,
        )
        entries: list[ModInventoryEntry] = []
        for item_id in _inventory_ids(self._members, state.client_content_ids):
            row = previous.get(item_id)
            server = item_id in mounted
            client = item_id in required
            if row is None or row.server_loadable != server or row.client_required != client:
                metadata = self._metadata.get(item_id) or self._placeholder_metadata(item_id, row.added if row else None)
                row = self._entry_for_item(metadata=metadata, mounted=server, required=client)
            entries.append(row)
        if len(entries) != len(self._entries) or any(a is not b for a, b in zip(entries, self._entries)):
            self._entries = tuple(entries)

    async def refresh(self) -> None:
        """Resolve membership on expiry. Between refreshes fetch only newly added IDs."""
        state = self.source_state
        collection_id = state.collection_id
        previous = self._status.workshop
        changed = previous is None or previous.collection_id != collection_id
        full = changed or self._monotonic() >= self._refresh_at
        if (collection_id is None and not state.client_content_ids) or (not full and self._failure):
            self._reconcile(state)
            return

        members = () if changed else self._members
        title = state.collection_title
        ids: tuple[str, ...] = ()
        if not full:
            ids = tuple(
                item for item in state.client_content_ids if item not in self._metadata and item not in self._unavailable
            )
            if not ids:
                self._reconcile(state)
                return

        timeout = aiohttp.ClientTimeout(
            total=_STEAM_WORKSHOP_REFRESH_TIMEOUT_SECONDS,
            connect=_STEAM_WORKSHOP_CONNECT_TIMEOUT_SECONDS,
            sock_read=_STEAM_WORKSHOP_READ_TIMEOUT_SECONDS,
        )
        failure = None
        updates: dict[str, _WorkshopItemMetadata] = {}
        try:
            # Keep all batches within the Portal's catalogue deadline.
            async with asyncio.timeout(timeout.total), self._session_factory(timeout=timeout) as session:
                if full:
                    if collection_id is not None:
                        try:
                            members, resolved_title = await self._collection_details(session, collection_id)
                            title = resolved_title or title
                        except _SteamWorkshopResponseError:
                            # Private or malformed collections don't prevent looking up explicit items.
                            failure = _RefreshFailure.COLLECTION
                    ids = _inventory_ids(members, state.client_content_ids)
                    if collection_id is not None and not failure:
                        ids = (*ids, collection_id)
                for batch in batched(ids, _STEAM_WORKSHOP_BATCH_SIZE):
                    updates.update(await self._item_metadata(session, batch))
        except (_SteamWorkshopResponseError, aiohttp.ClientError, OSError):
            if failure is None:
                failure = _RefreshFailure.COLLECTION if collection_id and not ids else _RefreshFailure.ITEMS

        # A settings reload can change the collection while Steam requests are in flight.
        current = self.source_state
        if current.collection_id != collection_id:
            self._reconcile(current)
            return
        self._failure = failure
        if failure:
            self._refresh_at = self._monotonic() + _STEAM_WORKSHOP_FAILURE_CACHE_TTL_SECONDS
        elif full:
            self._refresh_at = self._monotonic() + _STEAM_WORKSHOP_METADATA_CACHE_TTL_SECONDS

        if full and not ids:
            # A transport failure can precede the first metadata request.
            ids = _inventory_ids(members, state.client_content_ids)
        self._unavailable.update(ids)
        self._unavailable.difference_update(updates)
        if collection_id is not None and (collection := updates.pop(collection_id, None)):
            title = collection.title
        self._members = members
        state = current.model_copy(update={"collection_title": title, "server_mounted_count": len(members)})
        self._publish(state, updates)

    def _placeholder_metadata(self, item_id: str, previous: datetime | None) -> _WorkshopItemMetadata:
        return _WorkshopItemMetadata(
            item_id=item_id,
            title=f"Workshop item {item_id}",
            description="Steam Workshop metadata is currently unavailable.",
            added=previous or self._now(),
            revision=None,
        )

    async def _collection_details(
        self,
        session: aiohttp.ClientSession,
        collection_id: str,
    ) -> tuple[tuple[str, ...], str | None]:
        payload = await self._post_json(
            session,
            _STEAM_COLLECTION_DETAILS_URL,
            {
                "collectioncount": "1",
                "publishedfileids[0]": collection_id,
            },
        )
        response = self._response_mapping(payload)
        raw_collections = response.get("collectiondetails")
        collections = self._mapping_sequence(raw_collections, label="collection details")
        collection = next(
            (
                item
                for item in collections
                if self._optional_workshop_id(item.get("publishedfileid")) == collection_id
            ),
            None,
        )
        if collection is None or not self._succeeded(collection):
            raise _SteamWorkshopResponseError("Configured collection is unavailable.")
        raw_title = collection.get("title")
        title = raw_title.strip() if isinstance(raw_title, str) else None
        children = self._mapping_sequence(collection.get("children"), label="collection children")
        members: dict[str, None] = {}
        for child in children:
            item_id = self._optional_workshop_id(child.get("publishedfileid"))
            if item_id is None:
                raise _SteamWorkshopResponseError("Collection contains an invalid item ID.")
            if item_id != collection_id:
                members[item_id] = None
        return tuple(members), title or None

    async def _item_metadata(
        self,
        session: aiohttp.ClientSession,
        batch: tuple[str, ...],
    ) -> dict[str, _WorkshopItemMetadata]:
        payload = await self._post_json(
            session,
            _STEAM_PUBLISHED_FILE_DETAILS_URL,
            {
                "itemcount": str(len(batch)),
                **{f"publishedfileids[{index}]": item_id for index, item_id in enumerate(batch)},
            },
        )
        response = self._response_mapping(payload)
        details = self._mapping_sequence(response.get("publishedfiledetails"), label="published file details")
        requested = set(batch)
        result: dict[str, _WorkshopItemMetadata] = {}
        for detail in details:
            item_id = self._optional_workshop_id(detail.get("publishedfileid"))
            if item_id is None or item_id not in requested or item_id in result:
                continue
            metadata = self._metadata_from_detail(detail=detail, item_id=item_id)
            if metadata is not None:
                result[item_id] = metadata
        return result

    @staticmethod
    async def _post_json(
        session: aiohttp.ClientSession,
        url: str,
        data: Mapping[str, str],
    ) -> object:
        async with session.post(url, data=data) as response:
            response.raise_for_status()
            try:
                return cast(object, await response.json(content_type=None))
            except ValueError as xcp:
                raise _SteamWorkshopResponseError("Steam response is not valid JSON.") from xcp

    def _metadata_from_detail(
        self,
        *,
        detail: Mapping[str, object],
        item_id: str,
    ) -> _WorkshopItemMetadata | None:
        if not self._succeeded(detail):
            return None
        raw_title = detail.get("title")
        if not isinstance(raw_title, str) or not (title := raw_title.strip()):
            return None
        raw_description = detail.get("description")
        description = raw_description.strip() if isinstance(raw_description, str) else None
        added = self._item_timestamp(item_id, detail.get("time_created"), detail.get("time_updated"))
        revision = self._revision(detail.get("revision_change_number"))
        return _WorkshopItemMetadata(
            item_id=item_id,
            title=title,
            description=description or None,
            added=added,
            revision=revision,
        )

    def _entry_for_item(
        self,
        *,
        metadata: _WorkshopItemMetadata,
        mounted: bool,
        required: bool,
    ) -> ModInventoryEntry:
        placement = ModPlacement.SERVER_ENABLED if mounted else ModPlacement.CLIENT_ONLY
        action = ModAction.UPDATE_CLIENT_REQUIRED if mounted else ModAction.DELETE
        return ModInventoryEntry(
            reference=ModReference(source=self.kind, source_key=metadata.item_id),
            available_actions=frozenset({action}),
            name=metadata.item_id,
            friendly=metadata.title,
            enabled=placement.enabled,
            mod_type=ModType.REGULAR if mounted else ModType.CLIENT,
            coremod=False,
            downloadable=False,
            # Workshop metadata describes configured remote content.  It does
            # not expose a local archive, but that is not a policy block.
            download_block_reason=None,
            download_block_label=None,
            origin=self.label,
            version=metadata.revision,
            added=metadata.added,
            placement=placement,
            server_loadable=placement.server_loadable,
            client_pack_eligible=False,
            artifact=None,
            client_required=required,
            description=metadata.description,
            mod_pages=(ModPageLink(name="Workshop", url=workshop_url(metadata.item_id)),),
            # Workshop content is delivered independently of the generic
            # client-pack configuration.
            client_pack=ClientPackConfig(included_in_client=False),
        )

    @staticmethod
    def _response_mapping(payload: object) -> Mapping[object, object]:
        if not is_mapping(payload):
            raise _SteamWorkshopResponseError("Steam response is not an object.")
        response = payload.get("response")
        if not is_mapping(response):
            raise _SteamWorkshopResponseError("Steam response payload is missing.")
        return response

    @staticmethod
    def _mapping_sequence(raw: object, *, label: str) -> Sequence[Mapping[str, object]]:
        if isinstance(raw, str | bytes) or not isinstance(raw, Sequence):
            raise _SteamWorkshopResponseError(f"Steam {label} are invalid.")
        if not all(isinstance(item, Mapping) for item in raw):
            raise _SteamWorkshopResponseError(f"Steam {label} are invalid.")
        return cast(Sequence[Mapping[str, object]], raw)

    @staticmethod
    def _succeeded(payload: Mapping[str, object]) -> bool:
        result = payload.get("result")
        return type(result) is int and result == 1

    @staticmethod
    def _optional_workshop_id(raw: object) -> str | None:
        if isinstance(raw, int) and not isinstance(raw, bool):
            raw = str(raw)
        if not isinstance(raw, str):
            return None
        try:
            return workshop_id(raw)
        except ValueError:
            return None

    def _item_timestamp(self, item_id: str, *raw_values: object) -> datetime:
        for raw_value in raw_values:
            if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value < 0:
                continue
            try:
                return datetime.fromtimestamp(raw_value, timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
        previous = self._metadata.get(item_id)
        return previous.added if previous else self._now()

    @staticmethod
    def _revision(raw: object) -> str | None:
        revision = GmodWorkshopSource._optional_workshop_id(raw)
        return None if revision is None else f"Steam revision {revision}"


__all__ = (
    "GmodWorkshopSettings",
    "GmodWorkshopSource",
)
