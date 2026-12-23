from __future__ import annotations

import enum
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import config
from _file import atomic_write_bytes
from apps._config import ModClassificationOverride, ModPageLink, normalise_optional_friendly_name, normalise_optional_text

log = logging.getLogger(__name__)

_SHARED_MOD_METADATA_SCHEMA_VERSION = 1


class ModIdentityKind(enum.StrEnum):
    PROVIDER = "provider"
    NATIVE = "native"
    FILENAME = "filename"


class ModIdentity(BaseModel):
    kind: ModIdentityKind
    namespace: str = Field(min_length=1)
    value: str = Field(min_length=1)

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("namespace", "value", mode="before")
    @classmethod
    def validate_text(cls, raw: object) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Mod identity fields must be non-empty strings.")
        return raw.strip()

    @property
    def key(self) -> tuple[ModIdentityKind, str, str]:
        value = self.value.casefold() if self.kind is not ModIdentityKind.PROVIDER else self.value
        return (self.kind, self.namespace.casefold(), value)


class SharedModMetadata(BaseModel):
    identities: tuple[ModIdentity, ...]
    friendly_name: str | None = None
    description: str | None = None
    classification_override: ModClassificationOverride | None = None
    mod_pages: tuple[ModPageLink, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("friendly_name", mode="before")
    @classmethod
    def validate_friendly_name(cls, raw: object) -> str | None:
        return normalise_optional_friendly_name(raw)

    @field_validator("description")
    @classmethod
    def validate_description(cls, raw: str | None) -> str | None:
        return normalise_optional_text(raw)

    @model_validator(mode="after")
    def validate_identities(self) -> SharedModMetadata:
        if not self.identities:
            raise ValueError("Shared mod metadata requires at least one identity.")
        keys = tuple(identity.key for identity in self.identities)
        if len(keys) != len(set(keys)):
            raise ValueError("Shared mod metadata identities must be unique.")
        return self

    @property
    def is_empty(self) -> bool:
        return not (self.friendly_name or self.description or self.classification_override or self.mod_pages)


class SharedModMetadataDocument(BaseModel):
    scope: str = Field(min_length=1)
    mods: tuple[SharedModMetadata, ...] = ()
    schema_version: int = _SHARED_MOD_METADATA_SCHEMA_VERSION

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @model_validator(mode="after")
    def validate_document(self) -> SharedModMetadataDocument:
        if self.schema_version != _SHARED_MOD_METADATA_SCHEMA_VERSION:
            raise ValueError(f"Unsupported shared mod metadata schema version: {self.schema_version}")
        seen: set[tuple[ModIdentityKind, str, str]] = set()
        for mod in self.mods:
            overlap = seen.intersection(identity.key for identity in mod.identities)
            if overlap:
                raise ValueError("Shared mod metadata entries contain overlapping identities.")
            seen.update(identity.key for identity in mod.identities)
        return self


@dataclass(frozen=True, slots=True)
class _ModMetadataSnapshot:
    mods: tuple[SharedModMetadata, ...]
    contents: bytes | None
    dirty: bool


class ScopeModMetadataStore:
    _instances: dict[Path, ScopeModMetadataStore] = {}
    _instances_lock = threading.Lock()

    @classmethod
    def for_scope(cls, apps_dir: Path, scope: str) -> ScopeModMetadataStore:
        scope = scope.strip().casefold()
        slug = re.sub(r"[^a-z0-9_.-]+", "-", scope).strip("-.") or "unknown"
        return cls(scope=scope, path=apps_dir / f"mod-metadata;{slug}.json")

    def __new__(cls, *, scope: str, path: Path) -> ScopeModMetadataStore:
        resolved_path = path.resolve(strict=False)
        with cls._instances_lock:
            existing = cls._instances.get(resolved_path)
            if existing is not None:
                if existing.scope != scope:
                    raise ValueError(
                        f"Shared mod metadata path {resolved_path} is already assigned to scope {existing.scope!r}."
                    )
                return existing
            instance = super().__new__(cls)
            cls._instances[resolved_path] = instance
            return instance

    def __init__(self, *, scope: str, path: Path) -> None:
        if getattr(self, "_initialised", False):
            return
        self.scope = scope
        self.path = path.resolve(strict=False)
        self._lock = threading.RLock()
        self._mods: list[SharedModMetadata] = []
        self._indices: dict[tuple[ModIdentityKind, str, str], int] = {}
        self._dirty = False
        self._contents: bytes | None = None
        self.refresh()
        self._initialised = True

    def _read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def refresh(self) -> None:
        """Rebuild the identity index only when another writer changed the document."""
        with self._lock:
            contents = self._read()
            if contents == self._contents:
                return
            if self._dirty:
                raise RuntimeError("Shared mod metadata changed while edits were pending.")
            if contents is None:
                self._replace_all([])
            else:
                document = SharedModMetadataDocument.model_validate_json(contents)
                if document.scope != self.scope:
                    raise ValueError(
                        f"Shared mod metadata scope mismatch at {self.path}: {document.scope!r} != {self.scope!r}."
                    )
                self._replace_all(list(document.mods))
            self._contents = contents

    def _replace_all(self, mods: list[SharedModMetadata]) -> None:
        self._mods = mods
        self._indices = {identity.key: index for index, mod in enumerate(mods) for identity in mod.identities}

    def _store(self, current: SharedModMetadata | None, updated: SharedModMetadata | None) -> None:
        """Identity sets only grow until an entry is cleared."""
        if current == updated:
            return
        if updated is None:
            self._replace_all([mod for mod in self._mods if mod is not current])
        else:
            if current is None:
                index = len(self._mods)
                self._mods.append(updated)
            else:
                index = self._indices[current.identities[0].key]
                self._mods[index] = updated
            for identity in updated.identities:
                self._indices[identity.key] = index
        self._dirty = True

    def snapshot(self) -> _ModMetadataSnapshot:
        """Capture metadata and its persisted form before a multi-mod transaction."""
        with self._lock:
            return _ModMetadataSnapshot(tuple(self._mods), self._contents, self._dirty)

    def restore(self, snapshot: _ModMetadataSnapshot, *, identities: tuple[ModIdentity, ...]) -> None:
        """Undo this batch's identities while retaining unrelated instance edits."""
        keys = self._identity_keys(identities)
        with self._lock:
            if self._read() != self._contents:
                # A concurrent file edit won the race. Never overwrite it with a stale snapshot.
                self._dirty = False
                self.refresh()
                return
            current_unrelated = tuple(mod for mod in self._mods if not keys.intersection(identity.key for identity in mod.identities))
            original_unrelated = tuple(mod for mod in snapshot.mods if not keys.intersection(identity.key for identity in mod.identities))
            if current_unrelated != original_unrelated:
                original_related = tuple(mod for mod in snapshot.mods if keys.intersection(identity.key for identity in mod.identities))
                self._replace_all([*current_unrelated, *original_related])
                self._dirty = True
                self.save_if_dirty()
                return
            if snapshot.contents is None:
                self.path.unlink(missing_ok=True)
            elif self._contents != snapshot.contents:
                atomic_write_bytes(self.path, snapshot.contents)
            self._contents = snapshot.contents
            self._replace_all(list(snapshot.mods))
            self._dirty = snapshot.dirty

    @staticmethod
    def _identity_keys(identities: tuple[ModIdentity, ...]) -> frozenset[tuple[ModIdentityKind, str, str]]:
        if not identities:
            raise ValueError("At least one mod identity is required.")
        return frozenset(identity.key for identity in identities)

    def resolve(self, identities: tuple[ModIdentity, ...]) -> SharedModMetadata | None:
        keys = self._identity_keys(identities)
        with self._lock:
            matches = {self._indices[key] for key in keys if key in self._indices}
            if len(matches) > 1:
                raise ValueError("Mod identities resolve to multiple shared metadata entries.")
            return self._mods[matches.pop()] if matches else None

    @staticmethod
    def _merged_identities(
        current: tuple[ModIdentity, ...],
        incoming: tuple[ModIdentity, ...],
    ) -> tuple[ModIdentity, ...]:
        identities: list[ModIdentity] = list(current)
        known_keys = {identity.key for identity in identities}
        for identity in incoming:
            if identity.key in known_keys:
                continue
            identities.append(identity)
            known_keys.add(identity.key)
        return tuple(identities)

    @staticmethod
    def _merged_pages(
        current: tuple[ModPageLink, ...],
        incoming: tuple[ModPageLink, ...],
    ) -> tuple[ModPageLink, ...]:
        pages = list(current)
        known_urls = {page.url for page in pages}
        for page in incoming:
            if page.url in known_urls:
                continue
            pages.append(page)
            known_urls.add(page.url)
        return tuple(pages)

    def migrate(
        self,
        *,
        identities: tuple[ModIdentity, ...],
        friendly_name: str | None,
        description: str | None = None,
        classification_override: ModClassificationOverride | None,
        mod_pages: tuple[ModPageLink, ...],
    ) -> SharedModMetadata | None:
        with self._lock:
            current = self.resolve(identities)
            if current is None:
                candidate = SharedModMetadata(
                    identities=identities,
                    friendly_name=friendly_name,
                    description=description,
                    classification_override=classification_override,
                    mod_pages=mod_pages,
                )
                if candidate.is_empty:
                    return None
                self._store(None, candidate)
                return candidate

            merged = current.model_copy(
                update={
                    "identities": self._merged_identities(current.identities, identities),
                    "friendly_name": current.friendly_name or friendly_name,
                    "description": current.description or description,
                    "classification_override": current.classification_override or classification_override,
                    "mod_pages": self._merged_pages(current.mod_pages, mod_pages),
                }
            )
            if current.friendly_name is not None and friendly_name is not None and friendly_name != current.friendly_name:
                log.warning("Ignoring conflicting legacy shared friendly name for %s", identities[0].value)
            if (
                current.classification_override is not None
                and classification_override is not None
                and classification_override != current.classification_override
            ):
                log.warning("Ignoring conflicting legacy shared classification for %s", identities[0].value)
            self._store(current, merged)
            return merged

    def set(
        self,
        *,
        identities: tuple[ModIdentity, ...],
        friendly_name: str | None,
        description: str | None = None,
        classification_override: ModClassificationOverride | None,
        mod_pages: tuple[ModPageLink, ...],
    ) -> SharedModMetadata | None:
        with self._lock:
            current = self.resolve(identities)
            merged_identities = identities if current is None else self._merged_identities(current.identities, identities)
            updated = SharedModMetadata(
                identities=merged_identities,
                friendly_name=friendly_name,
                description=description,
                classification_override=classification_override,
                mod_pages=mod_pages,
            )
            result = None if updated.is_empty else updated
            self._store(current, result)
            return result

    def save_description(self, identities: tuple[ModIdentity, ...], description: str | None) -> None:
        """Change just the shared annotation, preserving detected and operator metadata."""
        with self._lock:
            current = self.resolve(identities)
            description = normalise_optional_text(description)
            if description == (current.description if current else None):
                return
            snapshot = self.snapshot()
            if current is None:
                updated = SharedModMetadata(identities=identities, description=description)
            else:
                updated = current.model_copy(update={
                    "identities": self._merged_identities(current.identities, identities),
                    "description": description,
                })
            self._store(current, None if updated.is_empty else updated)
            try:
                self.save_if_dirty()
            except BaseException:
                self.restore(snapshot, identities=identities)
                raise

    def save_if_dirty(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            if self._read() != self._contents:
                raise RuntimeError("Shared mod metadata changed. Refresh before retrying.")
            document = SharedModMetadataDocument(scope=self.scope, mods=tuple(self._mods))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            contents = (document.model_dump_json(indent=4) + "\n").encode(config.STR_ENCODE)
            atomic_write_bytes(self.path, contents)
            self._contents = contents
            self._dirty = False


__all__ = (
    "ModIdentity",
    "ModIdentityKind",
    "ScopeModMetadataStore",
    "SharedModMetadata",
)
