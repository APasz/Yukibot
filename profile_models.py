"""Shared contracts for Yuki's user directory and game identity review."""

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from _json_data import MAX_SAFE_INTEGER, is_dict, is_integer, is_list, parse_unsigned_int


class Power_Level(IntEnum):
    guest = 0
    visitor = 5
    user = 10
    admin = 20
    sudo = 30
    root = 40


class RoleCodec:
    _LEVEL_ALIASES: dict[str, Power_Level] = {
        **Power_Level.__members__,
        "guests": Power_Level.guest,
        "visitors": Power_Level.visitor,
        "users": Power_Level.user,
        "admins": Power_Level.admin,
        "sudoers": Power_Level.sudo,
        "roots": Power_Level.root,
    }
    _LEGACY_NUMERIC_LEVELS: dict[int, Power_Level] = {
        0: Power_Level.guest,
        1: Power_Level.user,
        2: Power_Level.sudo,
        3: Power_Level.root,
    }
    _ORDERED_LEVELS = tuple(Power_Level)
    _WRITABLE_LEVELS = tuple(level for level in Power_Level if level is not Power_Level.guest)

    @classmethod
    def parse_level(cls, value: object) -> Power_Level | None:
        if isinstance(value, str):
            value = value.strip().casefold()
            if value in cls._LEVEL_ALIASES:
                return cls._LEVEL_ALIASES[value]
        numeric = parse_unsigned_int(value)
        if numeric is None:
            return None
        try:
            return Power_Level(numeric)
        except ValueError:
            return cls._LEGACY_NUMERIC_LEVELS.get(numeric)

    @classmethod
    def _parse_roles(cls, raw: object) -> tuple[dict[int, Power_Level], tuple[str, ...]]:
        if not is_dict(raw):
            raise TypeError(f"Authority users payload must be a JSON object, got {type(raw).__name__}")

        problems: set[str] = set()
        roles: dict[int, Power_Level] = {}
        for lvl_key, ids in raw.items():
            lvl = cls.parse_level(lvl_key)
            if lvl is None:
                problems.add(f"Unknown level {lvl_key!r}: skipping group")
                continue
            if not is_list(ids):
                problems.add(f"Level {lvl_key!r} should map to a list, got {type(ids).__name__}: skipping")
                continue

            for entry in ids:
                uid = parse_unsigned_int(entry.strip() if isinstance(entry, str) else entry)
                if uid is None:
                    problems.add(f"Bad user id {entry!r} under {lvl_key!r}: skipping")
                    continue

                prev = roles.get(uid)
                if prev is not None and lvl != prev:
                    highest = max(prev, lvl)
                    problems.add(f"User {uid} listed at {prev.name} and {lvl.name}: taking highest ({highest.name})")
                    roles[uid] = highest
                else:
                    roles[uid] = lvl

        return roles, tuple(sorted(problems))

    @classmethod
    def _serializable_roles(cls, roles: dict[int, Power_Level]) -> dict[str, list[int]]:
        grouped: dict[str, list[int]] = {level.name: [] for level in cls._WRITABLE_LEVELS}
        for user_id, level in sorted(roles.items()):
            if level in cls._WRITABLE_LEVELS:
                grouped[level.name].append(user_id)
        return grouped


@dataclass(frozen=True, slots=True)
class AccessSnapshot:
    """Publish permissions, restrictions and session counters together."""

    roles: dict[int, Power_Level] = field(default_factory=dict)
    denied: frozenset[int] = frozenset()
    generations: Mapping[int, int] = field(default_factory=dict[int, int])

    def generation(self, uid: int) -> int:
        return self.generations.get(uid, 0)

    @classmethod
    def parse(cls, payload: Mapping[str, object]) -> Self:
        groups = dict(payload)
        denied = groups.pop("denied", None)
        if not is_list(denied) or not all(is_integer(uid) and uid > 0 for uid in denied):
            raise ValueError("Invalid denied user IDs.")
        generations = groups.pop("session_generations", None)
        if not is_dict(generations):
            raise ValueError("Invalid session generations.")
        parsed: dict[int, int] = {}
        for key, value in generations.items():
            uid = parse_unsigned_int(key)
            if not uid or not is_integer(value) or value < 1 or uid in parsed:
                raise ValueError("Invalid session generation.")
            parsed[uid] = value
        if groups.keys() != {level.name for level in RoleCodec._WRITABLE_LEVELS}:
            raise ValueError("Incomplete permission groups.")
        roles, problems = RoleCodec._parse_roles(groups)
        if problems or any(uid <= 0 for uid in roles):
            raise ValueError("Invalid permission groups.")
        return cls(roles, frozenset(uid for uid in denied if is_integer(uid)), parsed)


class DisplayNameOverrides(BaseModel):
    value: str | None = None


class UserNames(BaseModel):
    account: str | None = None
    global_name: str | None = None
    avatar_hash: str | None = None
    names: set[str] = Field(default_factory=set)
    nicknames: set[str] = Field(default_factory=set)
    games: dict[str, tuple[str | None, str | None]] = Field(default_factory=dict)
    platform_ids: dict[str, str] = Field(default_factory=dict)
    guild_names: dict[int, str] = Field(default_factory=dict)
    display_overrides: DisplayNameOverrides = Field(default_factory=DisplayNameOverrides)
    is_manual: bool = False

    def labels(self) -> list[str]:
        """Return distinct profile names in display order."""
        values = [
            self.display_overrides.value,
            self.global_name,
            self.account,
            *self.guild_names.values(),
            *sorted(self.nicknames),
            *(alias for alias, _ in self.games.values()),
        ]
        return list(dict.fromkeys(value for value in values if value))


class NameCodec:
    @staticmethod
    def _derived_known_names(user: UserNames) -> set[str]:
        names = {name for name in [user.account, user.global_name] if name}
        names.update(name for name in user.guild_names.values() if name)
        return names

    @classmethod
    def _normalise_user(cls, user: UserNames) -> bool:
        avatar = cls._normalised_optional_text(user.avatar_hash, label="Discord avatar hash")
        display = cls._normalised_optional_text(user.display_overrides.value, label="display override")
        names = cls._derived_known_names(user)
        changed = avatar != user.avatar_hash or display != user.display_overrides.value or names != user.names
        if not all(user.guild_names.values()):
            user.guild_names = {key: name for key, name in user.guild_names.items() if name}
            changed = True
        user.names = names
        user.avatar_hash = avatar
        user.display_overrides.value = display
        return changed

    @classmethod
    def _entries_from_serialized(cls, raw: dict[str, object]) -> dict[int, UserNames]:
        entries: dict[int, UserNames] = {}
        for key, entry in raw.items():
            uid = parse_unsigned_int(key)
            if not uid:
                raise ValueError("Invalid Discord ID in the name cache.")
            if uid in entries:
                raise ValueError("Duplicate Discord IDs in the name cache.")
            if not is_dict(entry):
                raise TypeError(f"Name cache entry for {uid} must be an object")
            names = UserNames.model_validate(entry)
            cls._normalise_user(names)
            entries[uid] = names
        return entries

    @staticmethod
    def _normalised_optional_text(value: object | None, *, label: str) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        if "\n" in text or "\r" in text:
            raise ValueError(f"{label} must be a single line")
        return text

    @staticmethod
    def _normalised_alias_scope(scope: object) -> str:
        text = str(scope).strip().lower()
        if not text:
            raise ValueError("game alias scope must not be empty")
        return text

    @classmethod
    def _normalised_game_uuid(cls, scope: object, game_uuid: object | None) -> str | None:
        scope_key = cls._normalised_alias_scope(scope)
        value = cls._normalised_optional_text(game_uuid, label=f"{scope_key} uuid")
        if value is None:
            return None
        if scope_key != "minecraft":
            return value
        compact_uuid = value.replace("-", "").lower()
        if re.fullmatch(r"[0-9a-f]{32}", compact_uuid) is None:
            raise ValueError("Enter a Minecraft UUID with 32 hexadecimal digits. Hyphens are optional.")
        return (
            f"{compact_uuid[:8]}-{compact_uuid[8:12]}-{compact_uuid[12:16]}-{compact_uuid[16:20]}-{compact_uuid[20:]}"
        )

    @staticmethod
    def _norm_steam_id(steam_id: object | None) -> str | None:
        if steam_id is None:
            return None
        value: str = str(steam_id).strip()
        if not value:
            return None
        if not value.isascii() or not value.isdigit():
            raise ValueError("Use only digits for the Steam ID.")
        return value


class ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AliasValues(ProfileModel):
    model_config = ConfigDict(strict=True)
    display_name: str
    general_aliases: list[str]
    app_aliases: dict[str, str]
    steam_id: str
    minecraft_uuid: str

    @classmethod
    def from_names(cls, names: UserNames, scopes: Iterable[str]) -> Self:
        return cls(
            display_name=names.display_overrides.value or "",
            general_aliases=sorted(names.nicknames),
            app_aliases={scope: names.games.get(scope.lower(), (None, None))[0] or "" for scope in sorted(scopes)},
            steam_id=names.platform_ids.get("steam", ""),
            minecraft_uuid=names.games.get("minecraft", (None, None))[1] or "",
        )

    def revision(self, *, generation: int = 0) -> str:
        prefix = f"{generation}:" if generation else ""
        return hashlib.sha256((prefix + self.model_dump_json()).encode()).hexdigest()


type DiscordID = Annotated[PositiveInt, Field(strict=True)]


class ProfileEdit(ProfileModel):
    actor: DiscordID
    discord_id: DiscordID
    values: AliasValues
    expected_revision: str | None
    manual_display_name: str = ""


class LinkPendingError(ValueError):
    def __init__(self) -> None:
        super().__init__("Link request sent for review. Yuki did not save your other changes.")


class ProfileConflictError(ValueError):
    def __init__(self) -> None:
        super().__init__("This profile changed since you loaded it. Select Reload profile to discard your draft.")


class AccountState(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    BLOCKED = "blocked"


type GameProvider = Literal["steam", "minecraft"]


class GameAccount(ProfileModel):
    provider: GameProvider
    identifier: str

    @model_validator(mode="after")
    def validate_identifier(self) -> Self:
        normal = (
            NameCodec._norm_steam_id(self.identifier)
            if self.provider == "steam"
            else NameCodec._normalised_game_uuid(self.provider, self.identifier)
        )
        if not normal or normal != self.identifier:
            raise ValueError("Use a normalised account ID.")
        return self


class Observation(ProfileModel):
    source: Literal["discord", "login", "game"]
    discord_id: DiscordID | None = None
    account: GameAccount | None = None
    generation: int = Field(default=0, ge=0, strict=True)
    name: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def check_subject(self) -> Self:
        if self.source == "game":
            if self.account is None or self.discord_id is not None or self.generation:
                raise ValueError("Game activity requires a game account only.")
        elif self.discord_id is None or self.account is not None or self.name is not None:
            raise ValueError("Discord activity requires a Discord ID only.")
        return self


class ProfileAction(StrEnum):
    LEVEL = "level"
    NOTE = "note"
    DISABLE = "disable"
    ENABLE = "enable"
    RESET = "reset"
    APPROVE = "approve"
    REJECT = "reject"
    BLOCK = "block"
    UNBLOCK = "unblock"
    DELETE = "delete"


ACTION_LEVEL = {
    ProfileAction.LEVEL: Power_Level.admin,
    ProfileAction.NOTE: Power_Level.admin,
    ProfileAction.DISABLE: Power_Level.sudo,
    ProfileAction.ENABLE: Power_Level.sudo,
    ProfileAction.RESET: Power_Level.sudo,
    ProfileAction.APPROVE: Power_Level.sudo,
    ProfileAction.REJECT: Power_Level.sudo,
    ProfileAction.BLOCK: Power_Level.root,
    ProfileAction.UNBLOCK: Power_Level.root,
    ProfileAction.DELETE: Power_Level.root,
}


class LinkedID(ProfileModel):
    kind: Literal["discord", "platform", "game"]
    provider: str
    identifier: str


type ProfileID = Annotated[int, Field(gt=0, le=MAX_SAFE_INTEGER, strict=True)]


ADMIN_NOTE_LIMIT = 4000


class ProfileChange(ProfileModel):
    profile_id: ProfileID
    revision: int = Field(ge=0, le=MAX_SAFE_INTEGER, strict=True)
    action: ProfileAction
    level: Power_Level | None = None
    note: Annotated[str, Field(max_length=ADMIN_NOTE_LIMIT)] | None = None
    section: str | None = None
    request_id: ProfileID | None = None
    exclude: list[LinkedID] = Field(default_factory=list)

    @property
    def affects_settings(self) -> bool:
        return self.action in (ProfileAction.RESET, ProfileAction.DELETE, ProfileAction.BLOCK)

    @field_validator("level", mode="before")
    @classmethod
    def validate_level(cls, value: object) -> object:
        if value is not None and not is_integer(value):
            raise ValueError("Select a permission level.")
        return value

    @model_validator(mode="after")
    def check_action(self) -> Self:
        if self.exclude and self.action != ProfileAction.BLOCK:
            raise ValueError("Only a block can exclude IDs.")
        if self.section is not None and self.action != ProfileAction.RESET:
            raise ValueError("Only a settings reset can specify a section.")
        if self.level is not None and self.action != ProfileAction.LEVEL:
            raise ValueError("Only an access change can specify a level.")
        if self.note is not None and self.action != ProfileAction.NOTE:
            raise ValueError("Only a note update can specify a note.")
        if self.request_id is not None and self.action not in (ProfileAction.APPROVE, ProfileAction.REJECT):
            raise ValueError("Only a link review can specify a request.")
        if self.action == ProfileAction.LEVEL and self.level is None:
            raise ValueError("Select a permission level.")
        if self.action == ProfileAction.NOTE and self.note is None:
            raise ValueError("Enter a note.")
        if self.action in (ProfileAction.APPROVE, ProfileAction.REJECT) and self.request_id is None:
            raise ValueError("Select a link request.")
        return self


class LinkRequest(ProfileModel):
    request_id: int
    source_id: int
    player: str
    account: GameAccount


class ProfileHistory(ProfileModel):
    time: int
    actor: str | None
    description: str


class DirectoryEntry(ProfileModel):
    profile_id: int
    revision: int
    discord_id: str | None
    avatar_hash: str | None
    label: str
    aliases: list[str]
    accounts: list[LinkedID]
    level: Power_Level
    state: AccountState
    manual: bool
    unresolved: bool
    first_seen: int | None
    last_seen: int | None
    last_login: int | None
    last_game: int | None
    note: str
    requests: list[LinkRequest]
    actions: list[ProfileAction]


class UserDirectory(ProfileModel):
    actor_level: Power_Level
    users: list[DirectoryEntry]
    levels: dict[str, Power_Level]
    sections: list[str]


class DirectoryQuery(ProfileModel):
    actor: DiscordID
    change: ProfileChange | None = None


class HistoryQuery(ProfileModel):
    actor: DiscordID
    profile_id: ProfileID


class LinkQuery(ProfileModel):
    discord_id: DiscordID
    account: GameAccount


class LevelUpdate(ProfileModel):
    actor: DiscordID
    targets: dict[PositiveInt, Power_Level]
    expected: dict[PositiveInt, Power_Level]
    generations: dict[PositiveInt, PositiveInt] = Field(default_factory=dict)
