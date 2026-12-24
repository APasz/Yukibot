"""Persist shared map annotations independently of the game's terrain and saves."""

from __future__ import annotations

import os
import stat
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, model_validator

from _audit import audit_log
from _file import FileStamp, atomic_write_bytes, has_linked_component
from _security import MAP_READ_ACCESS, MAP_WRITE_ACCESS, Access_Control, Power_Level
from apps._app import App
from apps._map_models import (
    AnnotationRevision, MapAnnotation, MapAnnotationDraft, MapAnnotationEdit, MapAnnotationList,
    MapAnnotationRecord, MapAnnotationSelection, MapProvider, MapText,
)

_MAX_STORE_BYTES = 16 * 1024 * 1024
type AnnotationChange = MapAnnotationDraft | MapAnnotationEdit | MapAnnotationSelection


@dataclass(frozen=True, slots=True)
class _Actor:
    user_id: int
    level: Power_Level

    @property
    def can_create(self) -> bool:
        return self.level >= MAP_WRITE_ACCESS

    def can_modify(self, creator: int | None) -> bool:
        return self.level >= Power_Level.admin or (self.can_create and creator == self.user_id)


class InvalidAnnotationStore(ValueError):
    """The persisted annotations must be repaired before they can be changed."""


class _StoredAnnotation(MapAnnotationRecord):
    world_name: MapText
    revision: AnnotationRevision = 1
    created_by_user_id: Annotated[StrictInt, Field(ge=0)] | None = None
    created_by_name: MapText | None = None

    def public(self, actor: _Actor) -> MapAnnotation:
        return MapAnnotation(
            annotation_id=self.annotation_id, revision=self.revision, shape=self.shape, label=self.label,
            color_hex=self.color_hex, points=self.points, created_at_unix_ms=self.created_at_unix_ms,
            created_by_name=self.created_by_name, can_modify=actor.can_modify(self.created_by_user_id),
        )


class _Document(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: Annotated[StrictInt, Field(ge=1, le=2)]
    annotations: tuple[_StoredAnnotation, ...]

    @model_validator(mode="after")
    def validate_records(self) -> Self:
        if len({a.annotation_id for a in self.annotations}) != len(self.annotations):
            raise ValueError("Duplicate map annotation IDs.")
        return self


_DOCUMENT = TypeAdapter(_Document)


class _AnnotationStore:
    """One lock per app. Immutable snapshots can be projected outside the lock."""

    def __init__(self, app: App) -> None:
        self.root = app.directory
        self.path = app.map_annotations_path
        self.lock = threading.Lock()
        self._signature: FileStamp | None = None
        self._records: tuple[_StoredAnnotation, ...] = ()

    def _stat(self) -> FileStamp | None:
        if has_linked_component(self.root, self.path):
            raise InvalidAnnotationStore("The map annotation store cannot contain links.")
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise InvalidAnnotationStore("The annotation store must be a regular file.")
        return FileStamp.from_stat(info)

    def _load(self, signature: FileStamp) -> tuple[_StoredAnnotation, ...]:
        if signature.size > _MAX_STORE_BYTES:
            raise InvalidAnnotationStore("Map annotation store exceeds the size limit.")
        with self.path.open("rb") as stream:
            data = stream.read(signature.size)
            if len(data) != signature.size or FileStamp.from_stat(os.fstat(stream.fileno())) != signature:
                raise HTTPException(412, "Map annotations changed. Refresh the map and try again.")
        try:
            document = _DOCUMENT.validate_json(data)
        except ValueError as error:
            raise InvalidAnnotationStore("Invalid annotation data.") from error
        if document.version == 2 and any("revision" not in a.model_fields_set for a in document.annotations):
            raise InvalidAnnotationStore("Missing annotation revision.")
        return document.annotations

    def read(self) -> tuple[_StoredAnnotation, ...]:
        signature = self._stat()
        if signature != self._signature:
            self._records = () if signature is None else self._load(signature)
            self._signature = signature
        return self._records

    def write(self, records: list[_StoredAnnotation], provider: MapProvider, world_name: str) -> None:
        def recheck() -> None:
            provider.validate_world(world_name)
            if self._stat() != self._signature:
                raise HTTPException(412, "Map annotations changed. Refresh the map and try again.")

        document = _Document(version=2, annotations=tuple(records))
        data = _DOCUMENT.dump_json(document)
        if len(data) > _MAX_STORE_BYTES:
            raise HTTPException(413, "Map annotation storage is full.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(self.path, data, private=True, before_replace=recheck)
        # Re-read the published file on the next request, including any external replacement.
        self._signature = None
        self._records = ()


class NodeMapService:
    def __init__(self, require_acl: Callable[[], Access_Control]) -> None:
        self._require_acl = require_acl
        self._lock = threading.Lock()
        self._stores: dict[Path, _AnnotationStore] = {}

    def close(self) -> None:
        with self._lock:
            self._stores.clear()

    def _store(self, app: App) -> _AnnotationStore:
        path = app.map_annotations_path
        with self._lock:
            if path not in self._stores:
                self._stores[path] = _AnnotationStore(app)
            return self._stores[path]

    def _actor(self, user_id: int) -> _Actor:
        level = self._require_acl().level_of(user_id)
        if level < MAP_READ_ACCESS:
            raise HTTPException(403, "Visitor access is required to view map annotations.")
        return _Actor(user_id, level)

    @staticmethod
    def provider(app: App) -> MapProvider:
        provider = app.map_provider
        if provider is None:
            raise HTTPException(404, "This app does not provide a map.")
        return provider

    def annotations(self, app: App, world_name: str, user_id: int) -> MapAnnotationList:
        store = self._store(app)
        with store.lock:
            self.provider(app).validate_world(world_name)
            actor = self._actor(user_id)
            records = store.read()
        return MapAnnotationList(
            can_create=actor.can_create,
            annotations=tuple(record.public(actor) for record in records if record.world_name == world_name),
        )

    def change_annotation(
        self, app: App, world_name: str, user_id: int, change: AnnotationChange, *,
        annotation_id: str | None = None, creator_name: str | None = None,
    ) -> MapAnnotation:
        provider = self.provider(app)
        store = self._store(app)
        with store.lock:
            provider.validate_world(world_name)
            actor = self._actor(user_id)
            if not actor.can_create:
                raise HTTPException(403, "User access is required to change map annotations.")
            records = list(store.read())
            if isinstance(change, MapAnnotationDraft):
                action = "create"
                record = _StoredAnnotation(
                    annotation_id=uuid.uuid4().hex, world_name=world_name, revision=1,
                    created_at_unix_ms=time.time_ns() // 1_000_000, created_by_user_id=user_id,
                    created_by_name=creator_name, shape=change.shape, label=change.label,
                    color_hex=change.color_hex, points=change.points,
                )
                records.append(record)
            else:
                index = next((
                    i for i, item in enumerate(records)
                    if item.annotation_id == annotation_id and item.world_name == world_name
                ), None)
                if index is None:
                    raise HTTPException(404, "Map annotation not found.")
                record = records[index]
                if not actor.can_modify(record.created_by_user_id):
                    raise HTTPException(403, "Only the creator or an admin can change this annotation.")
                if record.revision != change.revision:
                    raise HTTPException(412, "This annotation changed. Refresh the map and try again.")
                if isinstance(change, MapAnnotationEdit):
                    action = "edit"
                    draft = change.draft
                    record = record.model_copy(update={
                        "shape": draft.shape, "label": draft.label, "color_hex": draft.color_hex,
                        "points": draft.points, "revision": record.revision + 1,
                    })
                    records[index] = record
                else:
                    action = "delete"
                    records.pop(index)
            result = record.public(actor)
            store.write(records, provider, world_name)
            audit_log(
                f"map.annotation.{action}", app=app.name, world=world_name, actor=user_id,
                annotation_id=record.annotation_id, revision=record.revision,
            )
            return result
