"""Shared 7D2D profile contracts. Importable without loading the game adapter."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)


class NativePlatform(StrEnum):
    STEAM = "Steam"
    EOS = "EOS"
    LAN = "LAN"
    XBL = "XBL"
    PSN = "PSN"


type ProfileBackend = Literal[NativePlatform.STEAM, NativePlatform.EOS]
STEAM_ID_PATTERN = r"[0-9]{17}"
EOS_ID_PATTERN = r"[0-9a-fA-F]{32}"
_USER_ID_PATTERNS: Mapping[ProfileBackend, re.Pattern[str]] = {
    NativePlatform.STEAM: re.compile(STEAM_ID_PATTERN),
    NativePlatform.EOS: re.compile(EOS_ID_PATTERN),
}
PROFILE_IDENTIFIER = re.compile(rf"(?P<platform>Steam|EOS)_(?P<user>{STEAM_ID_PATTERN}|{EOS_ID_PATTERN})")

PROFILE_OWNERSHIP_NOTICE = (
    "Ownership transfers as chunks and entities load. Keep Yukibot Profile Migration enabled. "
    "Custom mod ownership may need repair."
)


class ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ProfileIdentity(ProfileModel):
    backend: ProfileBackend
    user_id: str

    @model_validator(mode="after")
    def validate_user_id(self) -> Self:
        if _USER_ID_PATTERNS[self.backend].fullmatch(self.user_id) is None:
            raise ValueError(f"Invalid {self.backend} player ID.")
        return self

    @field_validator("user_id", mode="before")
    @classmethod
    def normalise_user_id(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def combined(self) -> str:
        return f"{self.backend}_{self.user_id}"

    @classmethod
    def parse(cls, value: str) -> Self:
        match = PROFILE_IDENTIFIER.fullmatch(value)
        if match is None:
            raise ValueError(f"Invalid player identity: {value!r}.")
        backend = NativePlatform.STEAM if match["platform"] == NativePlatform.STEAM else NativePlatform.EOS
        return cls(backend=backend, user_id=match["user"])


def _validate_save_id(value: str) -> str:
    migration_relative_path(value, save=True)
    return value


# Whitespace is part of the filesystem identity, including in backup manifests.
type MigrationPath = Annotated[str, StringConstraints(strip_whitespace=False)]
type ProfileSaveId = Annotated[MigrationPath, AfterValidator(_validate_save_id)]


class ProfileSave(ProfileModel):
    id: ProfileSaveId
    active: bool


class PlayerProfile(ProfileModel):
    save_id: ProfileSaveId
    identity: ProfileIdentity
    player_name: str
    suggested_target: ProfileIdentity | None
    file_count: int = Field(ge=1)
    ul_repair_only: bool = False


class ProfileInventory(ProfileModel):
    saves: tuple[ProfileSave, ...]
    profiles: tuple[PlayerProfile, ...]
    current_backend: ProfileBackend
    eos_available: bool
    eos_unavailable_reason: str | None = None
    ownership_notice: str = PROFILE_OWNERSHIP_NOTICE


class ProfileSelection(ProfileModel):
    save_id: ProfileSaveId
    source: ProfileIdentity
    target: ProfileIdentity
    replace_existing: StrictBool = False


class ProfileMigrationRequest(ProfileModel):
    target_backend: ProfileBackend
    profiles: tuple[ProfileSelection, ...] = Field(min_length=1, max_length=4096)
    switch_backend: StrictBool = True

    @model_validator(mode="after")
    def validate_selections(self) -> Self:
        sources: set[tuple[str, str]] = set()
        targets: set[tuple[str, str]] = set()
        pairs: dict[str, str] = {}
        for profile in self.profiles:
            if profile.source.backend is self.target_backend or profile.target.backend is not self.target_backend:
                raise ValueError("Every selected profile must migrate to the selected backend.")
            source_key = profile.save_id, profile.source.combined
            target_key = profile.save_id, profile.target.combined
            if source_key in sources or target_key in targets:
                raise ValueError("Each source and destination profile must be unique within its save.")
            if pairs.setdefault(profile.source.combined, profile.target.combined) != profile.target.combined:
                raise ValueError("The same player must have the same destination identity across saves.")
            sources.add(source_key)
            targets.add(target_key)
        return self


class ProfileConflict(ProfileModel):
    save_id: ProfileSaveId
    target: ProfileIdentity
    file_count: int = Field(ge=1)
    sample_files: tuple[str, ...]
    replacement_allowed: bool


class ProfileMigrationPreview(ProfileModel):
    revision: str
    profile_count: int
    save_count: int
    changed_file_count: int
    conflicts: tuple[ProfileConflict, ...]
    backend_changed: bool
    ownership_notice: str = PROFILE_OWNERSHIP_NOTICE

    @property
    def ready(self) -> bool:
        return all(conflict.replacement_allowed for conflict in self.conflicts)


class ProfileMigrationExecution(ProfileModel):
    migration: ProfileMigrationRequest
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProfileMigrationResult(ProfileModel):
    message: str
    backup_path: str
    profile_count: int
    save_count: int
    backend_changed: bool


def migration_relative_path(value: str, *, save: bool = False) -> Path:
    path = PurePosixPath(value)
    if (
        not value
        or "\0" in value
        or "\\" in value
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError(f"Invalid migration path: {value!r}.")
    if save and len(path.parts) != 2:
        raise ValueError("A save ID must contain its world and save names.")
    return Path(*path.parts)
