"""Reviewed, reversible EOS/Steam profile migrations and deferred world ownership."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from itertools import chain
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
from typing import Literal, Self
from uuid import uuid4
import xml.etree.ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from _file import InsufficientDiskSpaceError, atomic_write_files, require_free_disk_space
from apps._config import AppVersion
from apps.sevendays.managed_mods import ManagedModDefinition, require_harmony, write_managed_mod_files
from apps.sevendays.platform_config import (
    CrossPlatform, EOS_RETIREMENT_NOTICE, NativePlatform, UnknownSevenDaysVersion,
    load_platform_config, requires_disabled_crossplatform,
)
from apps.sevendays.undead_legacy_profiles import (
    UndeadLegacyPlayerData, UndeadLegacyPlayerSection, read_undead_legacy_player_data,
)


log = logging.getLogger(__name__)
type ProfileBackend = Literal[NativePlatform.STEAM, NativePlatform.EOS]
_STEAM_ID_PATTERN = r"[0-9]{17}"
_EOS_ID_PATTERN = r"[0-9a-fA-F]{32}"
_USER_ID_PATTERNS: Mapping[ProfileBackend, re.Pattern[str]] = {
    NativePlatform.STEAM: re.compile(_STEAM_ID_PATTERN), NativePlatform.EOS: re.compile(_EOS_ID_PATTERN),
}
_IDENTIFIER = re.compile(rf"(?P<platform>Steam|EOS)_(?P<user>{_STEAM_ID_PATTERN}|{_EOS_ID_PATTERN})")
_AUTH_PAIR = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+\d+(?:\.\d+)?\s+)?"
    r"(?:INF\s+)?\[Auth\] [^\r\n:]+ authorization successful: [^\r\n]*?"
    rf"PltfmId='(Steam_{_STEAM_ID_PATTERN})', CrossId='(EOS_{_EOS_ID_PATTERN})'", re.MULTILINE,
)
_PROFILE_DATA_LIMIT = 16 * 1024 * 1024
_UL_PLAYER_FILES = ("ulmPlayer.dat", "ulmPlayer.dat.bak")
_LOG_TAIL_BYTES = 4 * 1024 * 1024
PROFILE_CATALOG_PATH = Path(".yukibot/profile-identities.json")
PROFILE_SAVE_MAPPING_NAME = ".yukibot-profile-identities.json"
PROFILE_BACKUP_PATH = Path(".yukibot/profile-migrations")
_RUNTIME_NAME = "Yukibot.Profiles.dll"
_RUNTIME_SOURCE = Path(__file__).with_name("profile_mod") / _RUNTIME_NAME
PROFILE_MIGRATION_MOD = ManagedModDefinition(
    "zzzz_Yukibot_Profiles", "Yukibot_Profiles", "Profile Migration", "1.0.0", PROFILE_CATALOG_PATH,
    "Managed in Yukibot Properties. Preserves ownership after EOS/Steam profile migration.",
    max_configuration_bytes=_PROFILE_DATA_LIMIT,
)
PROFILE_OWNERSHIP_NOTICE = (
    "Ownership transfers as chunks and entities load. Keep Yukibot Profile Migration enabled. "
    "Custom mod ownership may need repair."
)


class _ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ProfileIdentity(_ProfileModel):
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
        match = _IDENTIFIER.fullmatch(value)
        if match is None:
            raise ValueError(f"Invalid player identity: {value!r}.")
        backend = NativePlatform.STEAM if match["platform"] == NativePlatform.STEAM else NativePlatform.EOS
        return cls(backend=backend, user_id=match["user"])


class ProfileIdentityPair(_ProfileModel):
    steam: ProfileIdentity
    eos: ProfileIdentity
    active_backend: ProfileBackend

    @model_validator(mode="after")
    def validate_backends(self) -> Self:
        if self.steam.backend is not NativePlatform.STEAM or self.eos.backend is not NativePlatform.EOS:
            raise ValueError("An identity mapping requires one Steam ID and one EOS ID.")
        return self

    @property
    def active(self) -> ProfileIdentity:
        return self.steam if self.active_backend is NativePlatform.STEAM else self.eos

    @property
    def inactive(self) -> ProfileIdentity:
        return self.eos if self.active_backend is NativePlatform.STEAM else self.steam


class ProfileIdentityHistory(_ProfileModel):
    version: Literal[1] = 1
    identities: tuple[ProfileIdentityPair, ...]

    @model_validator(mode="after")
    def validate_unique_pairs(self) -> Self:
        if (
            len({pair.steam.user_id for pair in self.identities}) != len(self.identities)
            or len({pair.eos.user_id for pair in self.identities}) != len(self.identities)
        ):
            raise ValueError("Player identity mappings must be one-to-one within each save.")
        return self


class ProfileSaveMappings(ProfileIdentityHistory):
    save_id: str

    @field_validator("save_id")
    @classmethod
    def validate_save_id(cls, value: str) -> str:
        _relative_path(value, save=True)
        return value


class ProfileCatalog(_ProfileModel):
    version: Literal[1] = 1
    saves: tuple[ProfileSaveMappings, ...] = ()

    @model_validator(mode="after")
    def validate_unique_saves(self) -> Self:
        if len({save.save_id for save in self.saves}) != len(self.saves):
            raise ValueError("Profile mapping save IDs must be unique.")
        return self


class ProfileSave(_ProfileModel):
    id: str
    active: bool


class PlayerProfile(_ProfileModel):
    save_id: str
    identity: ProfileIdentity
    player_name: str
    suggested_target: ProfileIdentity | None
    file_count: int = Field(ge=1)
    ul_repair_only: bool = False


class ProfileInventory(_ProfileModel):
    saves: tuple[ProfileSave, ...]
    profiles: tuple[PlayerProfile, ...]
    current_backend: ProfileBackend
    eos_available: bool
    eos_unavailable_reason: str | None = None
    ownership_notice: str = PROFILE_OWNERSHIP_NOTICE


class ProfileSelection(_ProfileModel):
    save_id: str
    source: ProfileIdentity
    target: ProfileIdentity
    replace_existing: StrictBool = False

    @field_validator("save_id")
    @classmethod
    def validate_save_id(cls, value: str) -> str:
        return ProfileSaveMappings.validate_save_id(value)


class ProfileMigrationRequest(_ProfileModel):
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


class ProfileConflict(_ProfileModel):
    save_id: str
    target: ProfileIdentity
    file_count: int = Field(ge=1)
    sample_files: tuple[str, ...]
    replacement_allowed: bool


class ProfileMigrationPreview(_ProfileModel):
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


class ProfileMigrationExecution(_ProfileModel):
    migration: ProfileMigrationRequest
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProfileMigrationResult(_ProfileModel):
    message: str
    backup_path: str
    profile_count: int
    save_count: int
    backend_changed: bool


class _BackupFile(_ProfileModel):
    root: Literal["app", "saves"]
    path: str
    existed: bool
    sha256: str | None = None

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        _relative_path(value)
        return value

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if self.existed and (self.sha256 is None or re.fullmatch(r"[0-9a-f]{64}", self.sha256) is None):
            raise ValueError("Existing backup files require a SHA-256 digest.")
        if not self.existed and self.sha256 is not None:
            raise ValueError("An absent original file must not have a backup digest.")
        return self


class _BackupManifest(_ProfileModel):
    version: Literal[1] = 1
    state: Literal["applying", "completed", "rolled_back"]
    saves_root: Path
    files: tuple[_BackupFile, ...]
    request: ProfileMigrationRequest


def _relative_path(value: str, *, save: bool = False) -> Path:
    path = PurePosixPath(value)
    if not value or "\\" in value or path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError(f"Invalid migration path: {value!r}.")
    if save and len(path.parts) != 2:
        raise ValueError("A save ID must contain its world and save names.")
    return Path(*path.parts)


def _safe_path(root: Path, relative: str) -> Path:
    pointer = root / _relative_path(relative)
    for part in (pointer, *pointer.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError(f"Profile migration paths must not contain symbolic links: {pointer}.")
    return pointer


def _require_regular_file(pointer: Path) -> None:
    if pointer.is_symlink() or not pointer.is_file():
        raise ValueError(f"Profile data must be a regular file: {pointer}.")


def _read_profile_data(pointer: Path) -> bytes:
    _require_regular_file(pointer)
    with pointer.open("rb") as source:
        content = source.read(_PROFILE_DATA_LIMIT + 1)
    if len(content) > _PROFILE_DATA_LIMIT:
        raise ValueError(f"Profile data exceeds {_PROFILE_DATA_LIMIT:,} bytes: {pointer}.")
    return content


class _ProfileXmlBuilder(ET.TreeBuilder):
    def doctype(self, name: str, public_id: str | None, system_id: str | None) -> None:
        raise ValueError("Profile XML must not contain a DTD.")


def _read_xml(pointer: Path) -> ET.Element:
    content = _read_profile_data(pointer)
    try:
        return ET.fromstring(content, parser=ET.XMLParser(target=_ProfileXmlBuilder()))
    except (ET.ParseError, ValueError) as error:
        raise ValueError(f"Invalid profile XML: {pointer}: {error}") from error


def _read_player_records(pointer: Path) -> ET.Element:
    root = _read_xml(pointer)
    if root.tag != "persistentplayerdata":
        raise ValueError(f"Unrecognised player records: {pointer}.")
    identities: set[str] = set()
    for player in root.findall("player"):
        identity = _xml_identity(player)
        if identity is not None:
            if identity.combined in identities:
                raise ValueError(f"Duplicate player identity in {pointer}: {identity.combined}.")
            identities.add(identity.combined)
    return root


def load_profile_catalog(saves_root: Path) -> ProfileCatalog:
    """Per-save histories remain authoritative when saves are exported or moved."""
    saves_root = saves_root.resolve()
    if not saves_root.exists():
        return ProfileCatalog()
    saves: list[ProfileSaveMappings] = []
    for pointer in sorted(saves_root.glob(f"*/*/{PROFILE_SAVE_MAPPING_NAME}")):
        _safe_path(saves_root, pointer.relative_to(saves_root).as_posix())
        history = ProfileIdentityHistory.model_validate_json(_read_profile_data(pointer))
        saves.append(ProfileSaveMappings(
            save_id=pointer.parent.relative_to(saves_root).as_posix(), identities=history.identities,
        ))
    return ProfileCatalog(saves=tuple(saves))


def _xml_identity(element: ET.Element, *, prefix: str = "") -> ProfileIdentity | None:
    platform, user_id = element.get(f"{prefix}platform"), element.get(f"{prefix}userid")
    if platform not in {NativePlatform.STEAM, NativePlatform.EOS} or user_id is None:
        return None
    return ProfileIdentity.parse(f"{platform}_{user_id}")


def _profile_entries(save: Path) -> dict[ProfileIdentity, tuple[Path, ...]]:
    """Index the Player directory once, retaining the actual filename casing."""
    player = _safe_path(save, "Player")
    if not player.exists():
        return {}
    grouped: dict[str, list[Path]] = {}
    for pointer in sorted(player.iterdir()):
        identifier = pointer.name.partition(".")[0]
        if identifier.startswith(("Steam_", "EOS_")):
            grouped.setdefault(identifier, []).append(pointer)
    indexed: dict[ProfileIdentity, tuple[Path, ...]] = {}
    for identifier, entries in grouped.items():
        identity = ProfileIdentity.parse(identifier)
        combined = indexed.get(identity, ()) + tuple(entries)
        suffixes = {entry.name[len(identifier):] for entry in combined}
        if len(suffixes) != len(combined):
            raise ValueError(f"Duplicate profile files for {identity.combined}: {player}.")
        indexed[identity] = combined
    return indexed


def _identity_files(save: Path, entries: tuple[Path, ...]) -> tuple[Path, ...]:
    files: list[Path] = []
    for pointer in entries:
        candidates = chain((pointer,), pointer.rglob("*")) if pointer.is_dir() and not pointer.is_symlink() else (pointer,)
        for candidate in candidates:
            relative = candidate.relative_to(save).as_posix()
            _safe_path(save, relative)
            if candidate.is_file():
                if candidate.name.endswith(".tmp"):
                    raise ValueError(f"Unfinished player save found: {relative}. Resolve it before migrating.")
                files.append(candidate)
            elif not candidate.is_dir():
                raise ValueError(f"Unsupported profile file: {candidate}.")
    return tuple(files)


def _character_file(save: Path, entries: Sequence[Path]) -> Path | None:
    player = save / "Player"
    return next((pointer for pointer in entries if pointer.parent == player and pointer.suffix == ".ttp"), None)


def _record_pair(pairs: dict[str, set[str]], first: ProfileIdentity, second: ProfileIdentity) -> None:
    if first.backend is second.backend:
        return
    pairs.setdefault(first.combined, set()).add(second.combined)
    pairs.setdefault(second.combined, set()).add(first.combined)


def profile_inventory(
    directory: Path, saves_root: Path, save_paths: tuple[Path, ...], *, active_save: Path | None,
    version: AppVersion | None, branch_id: str | None, logs: tuple[Path, ...] = (),
) -> ProfileInventory:
    original_saves_root = saves_root.absolute()
    directory, saves_root = directory.resolve(), saves_root.resolve()
    platform = load_platform_config(directory)
    if platform.native_platform is not NativePlatform.STEAM:
        raise ValueError("Profile migration requires the server's native platform to be Steam.")
    try:
        eos_available = not requires_disabled_crossplatform(version, branch_id=branch_id, directory=directory)
        eos_unavailable_reason = None if eos_available else EOS_RETIREMENT_NOTICE
    except UnknownSevenDaysVersion:
        eos_available = False
        eos_unavailable_reason = "EOS is unavailable until the installed game version is known."
    catalog = load_profile_catalog(saves_root)
    histories = {save.save_id: save.identities for save in catalog.saves}
    pairs: dict[str, set[str]] = {}
    for save in catalog.saves:
        for pair in save.identities:
            _record_pair(pairs, pair.steam, pair.eos)
    saves: list[ProfileSave] = []
    profiles: list[PlayerProfile] = []
    for save_path in save_paths:
        relative = save_path.absolute().relative_to(original_saves_root).as_posix()
        _relative_path(relative, save=True)
        save = _safe_path(saves_root, relative)
        if not save.is_dir():
            continue
        saves.append(ProfileSave(id=relative, active=active_save is not None and save == active_save.resolve()))
        names: dict[str, str] = {}
        players_xml = _safe_path(save, "players.xml")
        if players_xml.exists():
            root = _read_player_records(players_xml)
            for player in root.findall("player"):
                identity = _xml_identity(player)
                if identity is not None:
                    names[identity.combined] = player.get("playername", identity.combined)
                    native = _xml_identity(player, prefix="native")
                    if native is not None:
                        _record_pair(pairs, identity, native)
        character_ids: set[str] = set()
        for identity, entries in _profile_entries(save).items():
            pointer = _character_file(save, entries)
            if pointer is None:
                continue
            character_ids.add(identity.combined)
            files = _identity_files(save, entries)
            with pointer.open("rb") as source:
                if source.read(4) != b"ttp\0":
                    raise ValueError(f"Invalid player character file: {relative}/Player/{pointer.name}.")
            meta = next((entry for entry in entries if entry.name.endswith(".ttp.meta")), None)
            if meta is not None:
                metadata = _read_xml(meta)
                native_id = metadata.get("nativeid")
                if native_id is not None and native_id.startswith(("Steam_", "EOS_")):
                    _record_pair(pairs, identity, ProfileIdentity.parse(native_id))
                names.setdefault(identity.combined, metadata.get("name", identity.combined))
            profiles.append(PlayerProfile(
                save_id=relative, identity=identity, player_name=names.get(identity.combined, identity.combined),
                suggested_target=None, file_count=len(files),
            ))
        repairs = tuple(
            pair for pair in histories.get(relative, ())
            if pair.active.combined in character_ids
            and pair.inactive.combined not in character_ids
        )
        if repairs:
            ul_ids: list[set[str]] = []
            for filename in _UL_PLAYER_FILES:
                pointer = _safe_path(save, filename)
                if pointer.exists():
                    _content, sections = _read_ul_player_file(pointer)
                    ul_ids.append({
                        identity_key[0].combined for section in sections for key in section.records
                        if (identity_key := _ul_player_key(key)) is not None
                    })
            for pair in repairs:
                source = pair.inactive
                file_count = sum(source.combined in identities for identities in ul_ids)
                if file_count:
                    profiles.append(PlayerProfile(
                        save_id=relative, identity=source,
                        player_name=names.get(pair.active.combined, pair.active.combined),
                        suggested_target=pair.active, file_count=file_count, ul_repair_only=True,
                    ))
    if any(profile.identity.combined not in pairs for profile in profiles):
        for pointer in logs[:8]:
            if pointer.is_symlink() or not pointer.is_file():
                continue
            with pointer.open("rb") as source:
                source.seek(max(0, pointer.stat().st_size - _LOG_TAIL_BYTES))
                content = source.read(_LOG_TAIL_BYTES).decode("utf-8", errors="replace")
            for match in _AUTH_PAIR.finditer(content):
                _record_pair(pairs, ProfileIdentity.parse(match[1]), ProfileIdentity.parse(match[2]))
    resolved_profiles: list[PlayerProfile] = []
    for profile in profiles:
        if profile.ul_repair_only:
            resolved_profiles.append(profile)
            continue
        targets = pairs.get(profile.identity.combined, set())
        target = ProfileIdentity.parse(next(iter(targets))) if len(targets) == 1 else None
        resolved_profiles.append(profile.model_copy(update={"suggested_target": target}))
    return ProfileInventory(
        saves=tuple(saves), profiles=tuple(resolved_profiles), eos_available=eos_available,
        current_backend=NativePlatform.EOS if platform.crossplatform is CrossPlatform.EOS else NativePlatform.STEAM,
        eos_unavailable_reason=eos_unavailable_reason,
    )


@dataclass(frozen=True, slots=True)
class _FileChange:
    source: Path | None = None
    content: bytes | None = None


@dataclass(slots=True)
class _MigrationPlan:
    changes: dict[Path, _FileChange] = field(default_factory=dict)
    observed: set[Path] = field(default_factory=set)
    conflicts: list[ProfileConflict] = field(default_factory=list)
    backend_changed: bool = False
    ul_repair_count: int = 0

    def write(self, path: Path, *, source: Path | None = None, content: bytes | None = None) -> None:
        if path in self.changes:
            raise ValueError(f"Overlapping migration outputs: {path}.")
        if source is not None and content is not None:
            raise ValueError("A migration output requires either a source file or literal contents.")
        self.changes[path] = _FileChange(source=source, content=content)
        self.observed.add(path)
        if source is not None:
            self.observed.add(source)


def _xml_bytes(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _remap_player_records(root: ET.Element, selections: tuple[ProfileSelection, ...]) -> bytes:
    mappings = {selection.source.combined: selection.target for selection in selections}
    replaced_targets = {selection.target.combined for selection in selections if selection.replace_existing}
    for player in tuple(root.findall("player")):
        identity = _xml_identity(player)
        if identity is not None and identity.combined in replaced_targets:
            root.remove(player)
    for element in root.iter():
        identity = _xml_identity(element)
        if identity is None or identity.combined not in mappings:
            continue
        replacement = mappings[identity.combined]
        element.set("platform", replacement.backend.value)
        element.set("userid", replacement.user_id)
        if element.tag == "player":
            steam = identity if identity.backend is NativePlatform.STEAM else replacement
            element.set("nativeplatform", NativePlatform.STEAM.value)
            element.set("nativeuserid", steam.user_id)
    return _xml_bytes(root)


def _remap_server_admin(root: ET.Element, selections: Sequence[ProfileSelection]) -> bytes | None:
    mappings = {selection.source.combined: selection.target for selection in selections}
    changed = False
    for parent in root.iter():
        indexed: dict[tuple[str, ProfileIdentity], list[ET.Element]] = {}
        for element in parent:
            identity = _xml_identity(element)
            if identity is not None:
                indexed.setdefault((element.tag, identity), []).append(element)
        for element in tuple(parent):
            identity = _xml_identity(element)
            if identity is None or identity.combined not in mappings:
                continue
            target = mappings[identity.combined]
            changed = True
            duplicates = indexed.get((element.tag, target), [])
            other_attributes = {key: value for key, value in element.attrib.items() if key not in {"platform", "userid"}}
            for duplicate in duplicates:
                duplicate_attributes = {key: value for key, value in duplicate.attrib.items() if key not in {"platform", "userid"}}
                if other_attributes != duplicate_attributes or list(element) or list(duplicate):
                    raise ValueError("Conflicting admin, whitelist or ban entries require manual reconciliation in serveradmin.xml.")
            if duplicates:
                parent.remove(element)
            else:
                element.set("platform", target.backend.value)
                element.set("userid", target.user_id)
                indexed.setdefault((element.tag, target), []).append(element)
    return _xml_bytes(root) if changed else None


def _updated_catalog(catalog: ProfileCatalog, selections_by_save: Mapping[str, Sequence[ProfileSelection]]) -> ProfileCatalog:
    saves = {save.save_id: save for save in catalog.saves}
    for save_id, selections in selections_by_save.items():
        previous = saves.get(save_id)
        current = {pair.steam: pair for pair in previous.identities} if previous is not None else {}
        steam_by_eos = {pair.eos: pair.steam for pair in current.values()}
        for selection in selections:
            steam = selection.source if selection.source.backend is NativePlatform.STEAM else selection.target
            eos = selection.source if selection.source.backend is NativePlatform.EOS else selection.target
            existing = current.get(steam)
            if (existing is not None and existing.eos != eos) or steam_by_eos.get(eos, steam) != steam:
                raise ValueError("The selected identity conflicts with a previously recorded Steam/EOS mapping.")
            current[steam] = ProfileIdentityPair(steam=steam, eos=eos, active_backend=selection.target.backend)
            steam_by_eos[eos] = steam
        saves[save_id] = ProfileSaveMappings(save_id=save_id, identities=tuple(current.values()))
    return ProfileCatalog(saves=tuple(saves[key] for key in sorted(saves)))


def _ul_player_key(key: str) -> tuple[ProfileIdentity, str] | None:
    """UL retains older account_name keys alongside its current account keys."""
    parts = key.split("_", 2)
    identifier = _IDENTIFIER.fullmatch("_".join(parts[:2]))
    if identifier is None:
        return None
    suffix = "_" + parts[2] if len(parts) == 3 else ""
    return ProfileIdentity.parse(identifier[0]), suffix


def _read_ul_player_file(pointer: Path) -> tuple[bytes, UndeadLegacyPlayerData]:
    try:
        content = _read_profile_data(pointer)
        return content, read_undead_legacy_player_data(content)
    except ValueError as error:
        raise ValueError(f"Cannot migrate {pointer}: {error}") from error


def _remap_ul_player_data(
    sections: UndeadLegacyPlayerData, selections: Sequence[ProfileSelection], *,
    repair_sources: frozenset[str] | None = None,
) -> tuple[bytes, frozenset[str]]:
    mappings = {selection.source.combined: selection.target.combined for selection in selections}
    output: list[bytes] = []
    conflicts: set[str] = set()
    for section in sections:
        keys = {key: _ul_player_key(key) for key in section.records}
        identities = {identity_key[0].combined for identity_key in keys.values() if identity_key is not None}
        targets = {
            selection.target.combined for selection in selections
            if repair_sources is None or selection.source.combined not in repair_sources or selection.source.combined in identities
        }
        conflicts.update(targets & identities)
        records: dict[str, bytes] = {}
        for key, payload in section.records.items():
            identity_key = keys[key]
            if identity_key is not None:
                identity, suffix = identity_key
                if identity.combined in targets:
                    continue
                if identity.combined in mappings:
                    key = mappings[identity.combined] + suffix
            if key in records:
                raise ValueError(f"Conflicting Undead Legacy player-data key: {key!r}.")
            records[key] = payload
        output.append(UndeadLegacyPlayerSection(version=section.version, records=records).to_bytes())
    return b"".join(output), frozenset(conflicts)


def _build_plan(
    directory: Path, saves_root: Path, inventory: ProfileInventory, request: ProfileMigrationRequest,
) -> _MigrationPlan:
    if request.target_backend is NativePlatform.EOS and not inventory.eos_available:
        raise ValueError(f"Cannot migrate to EOS for this game version. {inventory.eos_unavailable_reason or 'EOS compatibility is unknown.'}")
    available = {(profile.save_id, profile.identity.combined): profile for profile in inventory.profiles}
    selections_by_save: dict[str, list[ProfileSelection]] = {}
    for selection in request.profiles:
        profile = available.get((selection.save_id, selection.source.combined))
        if profile is None:
            raise ValueError(f"Source profile is no longer available: {selection.save_id}/{selection.source.combined}.")
        if profile.ul_repair_only and selection.target != profile.suggested_target:
            raise ValueError("UL repairs must use the destination in the retained migration history.")
        selections_by_save.setdefault(selection.save_id, []).append(selection)
    character_selections: list[ProfileSelection] = []
    plan = _MigrationPlan()
    for save_id, selections in selections_by_save.items():
        save = _safe_path(saves_root, save_id)
        repair_sources = frozenset(
            selection.source.combined for selection in selections
            if available[(save_id, selection.source.combined)].ul_repair_only
        )
        plan.ul_repair_count += len(repair_sources)
        selected_characters = tuple(selection for selection in selections if selection.source.combined not in repair_sources)
        character_selections.extend(selected_characters)
        players_xml = _safe_path(save, "players.xml")
        plan.observed.add(players_xml)
        root = _read_player_records(players_xml) if players_xml.exists() else None
        record_ids: set[str] = {
            identity.combined for player in root.findall("player") if (identity := _xml_identity(player)) is not None
        } if root is not None else set()
        entries = _profile_entries(save)
        ul_conflicts: dict[str, list[str]] = {}
        for filename in _UL_PLAYER_FILES:
            pointer = _safe_path(save, filename)
            plan.observed.add(pointer)
            if not pointer.exists():
                continue
            original, sections = _read_ul_player_file(pointer)
            content, conflicts = _remap_ul_player_data(sections, selections, repair_sources=repair_sources)
            if len(content) > _PROFILE_DATA_LIMIT:
                raise ValueError(f"Migrated Undead Legacy player data exceeds {_PROFILE_DATA_LIMIT:,} bytes: {pointer}.")
            if content != original:
                plan.write(pointer, content=content)
            for identity in conflicts:
                ul_conflicts.setdefault(identity, []).append(filename)
        for selection in selections:
            source_files = _identity_files(save, entries.get(selection.source, ()))
            if selection.source.combined in repair_sources:
                character = _character_file(save, entries.get(selection.target, ()))
                if source_files or character is None:
                    raise ValueError("The migrated character changed. Review a fresh inventory before repairing UL data.")
                _require_regular_file(character)
                # Map tiles and other companions are untouched by a UL repair.
                plan.observed.add(character)
                target_files: tuple[Path, ...] = ()
                target_record_exists = False
            else:
                if _character_file(save, source_files) is None:
                    raise ValueError(f"Source character is no longer available: {selection.source.combined}.")
                target_files = _identity_files(save, entries.get(selection.target, ()))
                target_record_exists = selection.target.combined in record_ids
            conflict_paths = [path.relative_to(save).as_posix() for path in target_files]
            if target_record_exists:
                conflict_paths.append("players.xml")
            conflict_paths.extend(ul_conflicts.get(selection.target.combined, ()))
            if conflict_paths:
                plan.conflicts.append(ProfileConflict(
                    save_id=save_id, target=selection.target,
                    file_count=len(conflict_paths), sample_files=tuple(conflict_paths[:5]),
                    replacement_allowed=selection.replace_existing,
                ))
            for pointer in target_files:
                plan.write(pointer)
            for source in source_files:
                relative = source.relative_to(save / "Player")
                first = selection.target.combined + relative.parts[0][len(selection.source.combined):]
                target = _safe_path(save, (Path("Player") / first / Path(*relative.parts[1:])).as_posix())
                plan.changes.pop(target, None)
                plan.write(target, source=source)
                plan.write(source)
        if root is not None and selected_characters:
            plan.write(players_xml, content=_remap_player_records(root, selected_characters))
    server_admin = _safe_path(saves_root, "serveradmin.xml")
    plan.observed.add(server_admin)
    if server_admin.exists() and character_selections:
        updated = _remap_server_admin(_read_xml(server_admin), character_selections)
        if updated is not None:
            plan.write(server_admin, content=updated)
    catalog = _updated_catalog(load_profile_catalog(saves_root), selections_by_save)
    for save in catalog.saves:
        pointer = _safe_path(saves_root, f"{save.save_id}/{PROFILE_SAVE_MAPPING_NAME}")
        plan.observed.add(pointer)
        if save.save_id in selections_by_save:
            history = ProfileIdentityHistory(identities=save.identities)
            plan.write(pointer, content=(history.model_dump_json(indent=2) + "\n").encode("utf-8"))
    for pointer, content in profile_mod_files(directory, saves_root, catalog).items():
        plan.write(pointer, content=content)
    plan.observed.add(_safe_path(directory, PROFILE_CATALOG_PATH.as_posix()))
    platform = load_platform_config(directory)
    platform_path = _safe_path(directory, "platform.cfg")
    plan.observed.add(platform_path)
    if request.switch_backend:
        target = CrossPlatform.EOS if request.target_backend is NativePlatform.EOS else CrossPlatform.NONE
        content = platform.with_crossplatform(target).encode("utf-8")
        if content != platform.content.encode("utf-8"):
            plan.write(platform_path, content=content)
            plan.backend_changed = True
    return plan


def _file_digest(path: Path) -> str:
    _require_regular_file(path)
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _fingerprint(plan: _MigrationPlan, request: ProfileMigrationRequest) -> str:
    digest = hashlib.sha256(request.model_dump_json().encode("utf-8"))
    for path in sorted(plan.observed):
        digest.update(str(path).encode("utf-8") + b"\0")
        if path.exists():
            digest.update(_file_digest(path).encode("ascii"))
        else:
            digest.update(b"absent")
        change = plan.changes.get(path)
        if change is not None and change.content is not None:
            digest.update(hashlib.sha256(change.content).digest())
    return digest.hexdigest()


def preview_profile_migration(
    directory: Path, saves_root: Path, inventory: ProfileInventory, request: ProfileMigrationRequest,
) -> ProfileMigrationPreview:
    plan = _build_plan(directory.resolve(), saves_root.resolve(), inventory, request)
    return ProfileMigrationPreview(
        revision=_fingerprint(plan, request), profile_count=len(request.profiles),
        save_count=len({profile.save_id for profile in request.profiles}), changed_file_count=len(plan.changes),
        conflicts=tuple(plan.conflicts), backend_changed=plan.backend_changed,
    )


def _replace_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".yukibot-profile-", dir=target.parent)
    staging = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as output, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, output, length=1024 * 1024)
            output.flush()
        shutil.copystat(source, staging)
        _sync_file(staging)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)


def _sync_file(pointer: Path) -> None:
    with pointer.open("rb") as source:
        os.fsync(source.fileno())


def _sync_directory(pointer: Path) -> None:
    descriptor = os.open(pointer, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_parents(paths: tuple[Path, ...], directory: Path, saves_root: Path) -> None:
    parents: set[Path] = set()
    for path in paths:
        root = directory if path.is_relative_to(directory) else saves_root
        pointer = path.parent
        while pointer.is_relative_to(root):
            if pointer.is_dir():
                parents.add(pointer)
            if pointer == root:
                break
            pointer = pointer.parent
    for pointer in sorted(parents, key=lambda value: len(value.parts), reverse=True):
        _sync_directory(pointer)


def _write_backup_manifest(backup: Path, record: _BackupManifest, *, pending: bool = False) -> None:
    content = record.model_dump_json(indent=2).encode("utf-8")
    if len(content) > _PROFILE_DATA_LIMIT:
        raise ValueError("Profile migration recovery manifest is too large; select fewer profiles or saves.")
    outputs = {backup / "manifest.json": content}
    if pending:
        outputs[backup / "pending"] = b""
    atomic_write_files(outputs)
    for pointer in outputs:
        _sync_file(pointer)
    _sync_directory(backup)


def _cleanup_staged_files(backup: Path) -> bool:
    try:
        shutil.rmtree(backup / "staged")
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("Could not remove profile migration staging files: %s", backup, exc_info=True)
        return False
    return True


def _finish_backup_cleanup(backup: Path) -> None:
    if not _cleanup_staged_files(backup):
        return
    try:
        (backup / "pending").unlink(missing_ok=True)
        _sync_directory(backup)
    except OSError:
        log.warning("Could not clear completed profile migration marker: %s", backup, exc_info=True)


def execute_profile_migration(
    directory: Path, saves_root: Path, inventory: ProfileInventory, execution: ProfileMigrationExecution,
) -> ProfileMigrationResult:
    directory, saves_root = directory.resolve(), saves_root.resolve()
    request = execution.migration
    plan = _build_plan(directory, saves_root, inventory, request)
    if _fingerprint(plan, request) != execution.revision:
        raise ValueError("The profiles or configuration changed after preview. Review a fresh preview before migrating.")
    if any(not conflict.replacement_allowed for conflict in plan.conflicts):
        raise ValueError("Review and explicitly allow replacement of each existing destination profile.")
    original_size = sum(path.stat().st_size for path in plan.changes if path.exists())
    output_sizes = {
        path: len(change.content) if change.content is not None else change.source.stat().st_size if change.source is not None else 0
        for path, change in plan.changes.items()
    }
    separate_saves_disk = directory.stat().st_dev != saves_root.stat().st_dev
    app_outputs = [size for path, size in output_sizes.items() if not separate_saves_disk or not path.is_relative_to(saves_root)]
    save_outputs = [size for path, size in output_sizes.items() if separate_saves_disk and path.is_relative_to(saves_root)]
    staged_size = sum(len(change.content) for change in plan.changes.values() if change.content is not None)
    # Destination files can be written before the old profiles are removed.
    try:
        require_free_disk_space(directory, original_size + staged_size + sum(app_outputs) + max(app_outputs, default=0))
        if separate_saves_disk:
            require_free_disk_space(saves_root, sum(save_outputs) + max(save_outputs, default=0))
    except InsufficientDiskSpaceError as error:
        raise InsufficientDiskSpaceError("Insufficient disk space for migration and its backup.") from error
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = _safe_path(directory, (PROFILE_BACKUP_PATH / f"{stamp}-{uuid4().hex}").as_posix())
    backup.mkdir(parents=True)
    originals, staged = backup / "original", backup / "staged"
    originals.mkdir()
    staged.mkdir()
    manifest: list[_BackupFile] = []
    paths = sorted(plan.changes)
    indices = {path: str(index) for index, path in enumerate(paths)}
    finalised = False
    try:
        for index, pointer in enumerate(paths):
            root = directory if pointer.is_relative_to(directory) else saves_root
            relative = pointer.relative_to(root).as_posix()
            _safe_path(root, relative)
            exists = pointer.exists()
            checksum: str | None = None
            if exists:
                shutil.copy2(pointer, originals / str(index))
                checksum = _file_digest(originals / str(index))
                if checksum != _file_digest(pointer):
                    raise ValueError(f"Migration input changed while backing up: {pointer}.")
            manifest.append(_BackupFile(root="app" if root == directory else "saves", path=relative, existed=exists, sha256=checksum))
        for index, pointer in enumerate(paths):
            change = plan.changes[pointer]
            if change.content is not None:
                output = staged / str(index)
                output.write_bytes(change.content)
                original = originals / str(index)
                if original.exists():
                    output.chmod(stat.S_IMODE(original.stat().st_mode))
        for pointer in (*originals.iterdir(), *staged.iterdir()):
            _sync_file(pointer)
        if _fingerprint(plan, request) != execution.revision:
            raise ValueError("Migration files changed while preparing the backup. Review a fresh preview.")
        record = _BackupManifest(state="applying", saves_root=saves_root, files=tuple(manifest), request=request)
        _write_backup_manifest(backup, record, pending=True)
        _sync_parents(tuple(originals.iterdir()) + tuple(staged.iterdir()), directory, saves_root)
        try:
            for index, pointer in enumerate(paths):
                change = plan.changes[pointer]
                if change.source is not None:
                    _replace_file(originals / indices[change.source], pointer)
                elif change.content is not None:
                    _replace_file(staged / str(index), pointer)
                else:
                    pointer.unlink(missing_ok=True)
            _sync_parents(tuple(paths), directory, saves_root)
        except BaseException:
            _restore_migration(directory, saves_root, backup, record.files)
            record = record.model_copy(update={"state": "rolled_back"})
            _write_backup_manifest(backup, record)
            finalised = True
            raise
        record = record.model_copy(update={"state": "completed"})
        _write_backup_manifest(backup, record)
        finalised = True
    except BaseException as error:
        raise RuntimeError(f"Profile migration failed. Backup retained at {backup}: {error}") from error
    finally:
        if finalised:
            _finish_backup_cleanup(backup)
        else:
            _cleanup_staged_files(backup)
    character_count = len(request.profiles) - plan.ul_repair_count
    save_count = len({profile.save_id for profile in request.profiles})
    actions: list[str] = []
    if character_count:
        actions.append(f"Migrated {character_count} profile{'s' if character_count != 1 else ''}")
    if plan.ul_repair_count:
        action = "repaired" if actions else "Repaired"
        actions.append(f"{action} UL data for {plan.ul_repair_count} profile{'s' if plan.ul_repair_count != 1 else ''}")
    return ProfileMigrationResult(
        message=f"{' and '.join(actions)} in {save_count} save{'s' if save_count != 1 else ''}.",
        backup_path=str(backup), profile_count=len(request.profiles),
        save_count=save_count, backend_changed=plan.backend_changed,
    )


def _restore_migration(directory: Path, saves_root: Path, backup: Path, files: tuple[_BackupFile, ...]) -> None:
    destinations = tuple(_safe_path(directory if entry.root == "app" else saves_root, entry.path) for entry in files)
    for pointer in destinations:
        if pointer.exists() and not pointer.is_file():
            raise ValueError(f"Recovery destination must be a regular file: {pointer}.")
    for index, entry in enumerate(files):
        if entry.existed:
            original = _safe_path(backup, f"original/{index}")
            if _file_digest(original) != entry.sha256:
                raise ValueError(f"Profile migration backup is damaged: {original}.")
    for index, (entry, pointer) in enumerate(zip(files, destinations, strict=True)):
        if entry.existed:
            _replace_file(backup / "original" / str(index), pointer)
        else:
            pointer.unlink(missing_ok=True)
    _sync_parents(destinations, directory, saves_root)


def recover_profile_migrations(directory: Path, saves_root: Path) -> None:
    """Roll back a process interruption before another launch or migration."""
    directory, saves_root = directory.resolve(), saves_root.resolve()
    backups = _safe_path(directory, PROFILE_BACKUP_PATH.as_posix())
    if not backups.exists():
        return
    for pending in sorted(backups.glob("*/pending")):
        backup = pending.parent
        if backup.is_symlink() or not backup.is_dir():
            raise ValueError("Profile migration backups must be regular directories.")
        manifest = _safe_path(backup, "manifest.json")
        if not manifest.exists():
            raise ValueError(f"Interrupted profile migration has no recovery manifest: {backup}.")
        record = _BackupManifest.model_validate_json(_read_profile_data(manifest))
        _safe_path(backup, "pending")
        if record.state == "applying":
            if record.saves_root != saves_root and any(entry.root == "saves" for entry in record.files):
                raise ValueError(f"Restore the original save directory before recovery: {record.saves_root}.")
            _restore_migration(directory, saves_root, backup, record.files)
            record = record.model_copy(update={"state": "rolled_back"})
            _write_backup_manifest(backup, record)
            log.warning("Recovered interrupted profile migration from %s", backup)
        _finish_backup_cleanup(backup)


def profile_mod_files(directory: Path, saves_root: Path, catalog: ProfileCatalog) -> dict[Path, bytes]:
    info = PROFILE_MIGRATION_MOD.path(directory, PROFILE_MIGRATION_MOD.relative_directory / "ModInfo.xml")
    configuration = PROFILE_MIGRATION_MOD.path(directory, PROFILE_CATALOG_PATH)
    if not catalog.saves and not info.exists() and not configuration.exists():
        return {}
    require_harmony(directory, feature="Profile migration")
    root = ET.Element("profile-migrations", version="1")
    for save in catalog.saves:
        _safe_path(saves_root.resolve(), save.save_id)
        node = ET.SubElement(root, "save", id=save.save_id)
        for identity in save.identities:
            ET.SubElement(
                node, "identity", steam=identity.steam.combined, eos=identity.eos.combined,
                active=identity.active.combined,
            )
    return PROFILE_MIGRATION_MOD.files(
        directory, configuration=(catalog.model_dump_json(indent=2) + "\n").encode("utf-8"), patches={},
        extra_files={_RUNTIME_NAME: _RUNTIME_SOURCE.read_bytes(), "Profiles.xml": ET.tostring(root, encoding="utf-8")},
    )


def sync_profile_migration_mod(directory: Path, saves_root: Path) -> None:
    recover_profile_migrations(directory, saves_root)
    write_managed_mod_files(profile_mod_files(directory, saves_root, load_profile_catalog(saves_root)))
