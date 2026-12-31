"""Read native access lists and plan UUID-bound changes before committing Settings."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import blake2b
from itertools import chain
from pathlib import Path
from uuid import UUID

import aiohttp
from pydantic import ConfigDict, Field, TypeAdapter

from _async_utils import run_blocking
from _file import atomic_write_files
from _minecraft_heads import minecraft_avatar_uri
from _minecraft_profiles import lookup_minecraft_profiles
from _security import Power_Level
from apps._config_files import read_config_bytes
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._player_access import (
    PLAYER_ACCESS_KEY, AccessPlayer, PlayerAccessEdit, PlayerAccessField, PlayerBan, PlayerChange,
    PlayerDisconnect, PlayerProfile, PlayerRole,
)
from apps._setting_metadata import ApplyTiming, SettingsConflictError
from apps._settings import SERVER_ACCESS_GROUP_LABEL, SettingsSnapshot, watch_settings_files
from apps._structured_settings import SettingChange, SettingShape
from apps.minecraft import (
    Minecraft, Minecraft_Settings, PlayerFiles, _load_server_properties_map, _parse_optional_server_int,
    access_command, online_mode_enabled,
)

_FILES = {
    PlayerRole.WHITELIST: "whitelist.json",
    PlayerRole.BAN: "banned-players.json",
    PlayerRole.OPERATOR: "ops.json",
}
# A partial save must not grant privileges before a ban or pardon before a revocation.
_COMMAND_ORDER = (
    (PlayerRole.BAN, True),
    (PlayerRole.WHITELIST, True),
    (PlayerRole.OPERATOR, True),
    (PlayerRole.OPERATOR, False),
    (PlayerRole.WHITELIST, False),
    (PlayerRole.BAN, False),
)
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S %z"
_DEFAULT_OPERATOR_LEVEL = 4
_PROFILE_TIMEOUT = 10
_COMMAND_BUDGET = 20
_OFFLINE = "Player Access is read-only when online-mode is off."
_CHANGED = "Player access changed. Load the latest settings before saving."
_UNAVAILABLE = "Cannot read the player lists. Check the files and reload Settings."
_CACHE_ERROR = "Cannot read usercache.json. Check the file and reload Settings."


class _Entry(PlayerProfile, PlayerBan):
    """Keep all game and mod fields when rewriting one list."""

    model_config = ConfigDict(extra="allow")
    level: int = _DEFAULT_OPERATOR_LEVEL
    bypasses_player_limit: bool = Field(default=False, alias="bypassesPlayerLimit")

    def expired(self) -> bool:
        if not self.expires or self.expires == "forever":
            return False
        return datetime.strptime(self.expires, _DATE_FORMAT) <= datetime.now(UTC)


class _CachedProfile(PlayerProfile, extra="ignore"):
    """Only the account identity is relevant from usercache.json."""


_ENTRIES = TypeAdapter(list[_Entry])
_PROFILES = TypeAdapter(list[_CachedProfile])


def _read(path: Path) -> bytes:
    try:
        return read_config_bytes(path)
    except FileNotFoundError:
        return b"[]"


def _entries(data: bytes) -> dict[UUID, _Entry]:
    rows = _ENTRIES.validate_json(data)
    result = {entry.uuid: entry for entry in rows}
    if len(result) != len(rows):
        raise ValueError("Duplicate player UUID in access list.")
    return result


def _history(root: Path) -> list[_CachedProfile]:
    try:
        return _PROFILES.validate_json(_read(root / "usercache.json"))
    except (ValueError, OSError):
        raise SettingsConflictError(_CACHE_ERROR) from None


def _online_mode(app: Minecraft, properties: dict[str, str]) -> bool:
    return online_mode_enabled(properties) and (not app.check_running() or app.online_mode)


def _discord_links(app: Minecraft) -> dict[str, int]:
    cache = app.name_cache
    return {
        uuid: user for user in tuple(cache.by_id)
        if (uuid := cache.get_game_uuid(user, app.scope))
    }


def _player(
    app: Minecraft, profile: PlayerProfile, links: Mapping[str, int], *, whitelisted: bool = False,
    operator: _Entry | None = None, ban: _Entry | None = None,
) -> AccessPlayer:
    identifier = str(profile.uuid)
    user = links.get(identifier)
    return AccessPlayer(
        uuid=profile.uuid, name=profile.name, avatar=minecraft_avatar_uri(identifier),
        discord_name=app.name_cache.cached_display_name(user, None) if user is not None else None,
        whitelisted=whitelisted,
        operator_level=operator.level if operator else None,
        ban=ban if ban and not ban.expired() else None,
    )


@dataclass(slots=True)
class _Lists:
    rows: dict[PlayerRole, dict[UUID, _Entry]]
    revision: str
    check: Callable[[], None]

    @classmethod
    def load(cls, root: Path) -> "_Lists":
        paths = {role: root / filename for role, filename in _FILES.items()}
        check = watch_settings_files(*paths.values())
        digest = blake2b(digest_size=32)
        rows: dict[PlayerRole, dict[UUID, _Entry]] = {}
        for role, path in paths.items():
            data = _read(path)
            digest.update(data)
            rows[role] = _entries(data)
        check()
        return cls(rows, digest.hexdigest(), check)

    def contains(self, role: PlayerRole, uuid: UUID) -> bool:
        row = self.rows[role].get(uuid)
        return row is not None and (role != PlayerRole.BAN or not row.expired())

    def players(self, app: Minecraft, cached: list[_CachedProfile]) -> tuple[AccessPlayer, ...]:
        profiles: dict[UUID, PlayerProfile] = {
            entry.uuid: entry for entries in self.rows.values() for entry in entries.values()
        }
        for player in chain(cached, app.session_profiles()):
            profiles[player.uuid] = player
        if not profiles:
            return ()
        links = _discord_links(app)
        return tuple(
            _player(
                app, profile, links,
                whitelisted=uuid in self.rows[PlayerRole.WHITELIST],
                operator=self.rows[PlayerRole.OPERATOR].get(uuid), ban=self.rows[PlayerRole.BAN].get(uuid),
            )
            for uuid, profile in sorted(profiles.items(), key=lambda item: item[1].name.casefold())
        )


def access_field(app: Minecraft, *, editable: bool) -> PlayerAccessField:
    revision = ""
    players: tuple[AccessPlayer, ...] = ()
    unavailable = read_only = None
    try:
        if not _online_mode(app, _load_server_properties_map(app.directory / "server.properties")):
            read_only = _OFFLINE
        lists = _Lists.load(app.directory)
        try:
            cached = _history(app.directory)
        except SettingsConflictError:
            cached = []
            read_only = _CACHE_ERROR
        players = lists.players(app, cached)
        revision = lists.revision
    except (ValueError, OSError):
        unavailable = _UNAVAILABLE
    return PlayerAccessField(
        key=PLAYER_ACCESS_KEY, label="Player Access", group_label=SERVER_ACCESS_GROUP_LABEL,
        description="Manage the whitelist, bans and operators. Save to apply changes.",
        permission_level=Power_Level.sudo.name, shape=SettingShape(kind="object", applies=ApplyTiming.IMMEDIATE),
        can_edit=editable and not (unavailable or read_only), unavailable=unavailable, read_only_reason=read_only,
        value=PlayerAccessEdit(revision=revision), players=players,
    )


async def _verified(names: set[str]) -> dict[str, PlayerProfile]:
    try:
        async with asyncio.timeout(_PROFILE_TIMEOUT):
            candidates = await lookup_minecraft_profiles(*sorted(names))
        profiles: dict[str, PlayerProfile] = {}
        for item in candidates:
            key = item.name.casefold()
            if key not in names or key in profiles:
                raise ValueError("Unexpected Minecraft profile.")
            profiles[key] = PlayerProfile(name=item.name, uuid=UUID(item.uuid))
    except (ValueError, TimeoutError, aiohttp.ClientError):
        raise ValueError("Cannot verify Minecraft usernames. Try again later.") from None
    if missing := names - profiles.keys():
        raise ValueError(f"Minecraft username not found: {min(missing)}.")
    return profiles


async def lookup_player(app: Minecraft, name: str) -> AccessPlayer:
    properties = await run_blocking(_load_server_properties_map, app.directory / "server.properties")
    if not _online_mode(app, properties):
        raise ValueError(_OFFLINE)
    key = name.casefold()
    profile = (await _verified({key}))[key]
    return _player(app, profile, await run_blocking(_discord_links, app))


def _check_cached_names(
    app: Minecraft, lists: _Lists, verified: dict[str, PlayerProfile], *, live: bool,
) -> None:
    """A live server can resolve an old cache entry even after a name changes hands."""
    cached = _history(app.directory)
    if not live:
        return
    native = chain.from_iterable(entries.values() for entries in lists.rows.values())
    for player in chain(cached, app.session_profiles(), native):
        profile = verified.get(player.name.casefold())
        if profile is not None and profile.uuid != player.uuid:
            raise SettingsConflictError(f"Minecraft has a different UUID for {player.name}. Check the server cache.")


def _disconnect_reason(change: PlayerChange) -> str | None:
    if change.role == PlayerRole.BAN:
        return "Permanent ban" if change.enabled else None
    if not change.enabled:
        return "Removed from whitelist" if change.role == PlayerRole.WHITELIST else "Operator access removed"
    return None


@dataclass(slots=True)
class PlayerAccessPlan:
    changes: tuple[PlayerChange, ...]
    lists: _Lists
    live: bool
    level: int
    confirmed: frozenset[str]
    disconnects: tuple[PlayerDisconnect, ...] = ()

    @classmethod
    async def prepare(cls, app: Minecraft, edit: PlayerAccessEdit) -> "PlayerAccessPlan":
        if not edit.changes:
            raise ValueError("Select at least one player access change.")
        if app.is_started != app.check_running():
            raise SettingsConflictError("Wait for the server to finish starting or stopping.")
        live = app.is_started
        properties = await run_blocking(_load_server_properties_map, app.directory / "server.properties")
        if not _online_mode(app, properties):
            raise ValueError(_OFFLINE)
        try:
            lists = await run_blocking(_Lists.load, app.directory)
        except (OSError, ValueError):
            raise SettingsConflictError(_UNAVAILABLE) from None
        if lists.revision != edit.revision or any(
            lists.contains(change.role, change.uuid) == change.enabled for change in edit.changes
        ):
            raise SettingsConflictError(_CHANGED)

        # Live commands target names. Never let a recycled username act on another UUID.
        names = {change.name.casefold() for change in edit.changes if live or change.enabled}
        profiles = await _verified(names) if names else {}
        changes: list[PlayerChange] = []
        for change in edit.changes:
            profile = profiles.get(change.name.casefold())
            if profile and profile.uuid != change.uuid:
                raise ValueError(f"{change.name} has a different UUID. Check the player before saving.")
            if profile and change.name != profile.name:
                change = change.model_copy(update={"name": profile.name})
            changes.append(change)
        await run_blocking(_check_cached_names, app, lists, profiles, live=live)
        if live:
            changes.sort(key=lambda change: _COMMAND_ORDER.index((change.role, change.enabled)))
        level = _DEFAULT_OPERATOR_LEVEL
        if not live and any(item.enabled and item.role == PlayerRole.OPERATOR for item in edit.changes):
            configured = _parse_optional_server_int(properties.get("op-permission-level"), key="op-permission-level")
            if configured is not None:
                if not 1 <= configured <= 4:
                    raise ValueError("Operator permission level must be between 1 and 4.")
                level = configured
        plan = cls(tuple(changes), lists, live, level, frozenset(name.casefold() for name in edit.confirmed))
        if live:
            await plan._check_disconnects(app)
        return plan

    async def _check_disconnects(self, app: Minecraft) -> None:
        reasons: dict[str, str] = {}
        for change in self.changes:
            if reason := _disconnect_reason(change):
                reasons.setdefault(change.name.casefold(), reason)
        if not reasons:
            return
        online = await app.current_player_names()
        risks = tuple(
            PlayerDisconnect(name=name, reason=reasons[name.casefold()])
            for name in sorted(online) if name.casefold() in reasons
        )
        if any(item.name.casefold() not in self.confirmed for item in risks):
            self.disconnects = risks

    def files(self, root: Path) -> dict[Path, bytes]:
        """Only touch changed lists. Existing entries retain expiry, rank and mod data."""
        for change in self.changes:
            entries = self.lists.rows[change.role]
            if not change.enabled:
                del entries[change.uuid]
                continue
            if change.role == PlayerRole.OPERATOR:
                player = _Entry(uuid=change.uuid, name=change.name, level=self.level, bypassesPlayerLimit=False)
            elif change.role == PlayerRole.BAN:
                player = _Entry(
                    uuid=change.uuid, name=change.name, created=datetime.now(UTC).strftime(_DATE_FORMAT),
                    source="Yukibot", expires="forever", reason=change.reason.strip() or "Banned by an operator.",
                )
            else:
                player = _Entry(uuid=change.uuid, name=change.name)
            entries[change.uuid] = player
        files: dict[Path, bytes] = {}
        for role in {change.role for change in self.changes}:
            data = _ENTRIES.dump_json(list(self.lists.rows[role].values()), by_alias=True, exclude_unset=True, indent=2)
            if len(data) > MAX_CONFIG_FILE_BYTES:
                raise ValueError(f"{_FILES[role]} exceeds the configuration file size limit.")
            files[root / _FILES[role]] = data
        return files

    def persist(
        self, settings: Minecraft_Settings, snapshot: SettingsSnapshot, changes: Mapping[str, SettingChange],
        include_settings: bool,
    ) -> None:
        """Check all sources under the Settings lock. Only a stopped server permits list writes."""
        self.lists.check()
        files = PlayerFiles({} if self.live else self.files(settings.pointer.parent), self.lists.check)
        if include_settings:
            settings.save_structured(changes, snapshot=snapshot, access=files)
        elif files.contents:
            atomic_write_files(files.contents, before_replace=files.check)

    async def apply_live(self, app: Minecraft) -> str | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _COMMAND_BUDGET
        for change in self.changes:
            command = access_command(change.role, enabled=change.enabled)
            if not app.is_started or loop.time() >= deadline:
                return "Player Access stopped before all commands ran. Review the remaining edits."
            name = change.name.casefold()
            if (
                _disconnect_reason(change) and name not in self.confirmed
                and name in map(str.casefold, app.connected_player_names())
            ):
                return f"{change.name} joined during the save. Review the remaining edits."
            try:
                async with asyncio.timeout_at(deadline):
                    await app.send_access_command(f"{command} {change.name} {change.reason.strip()}".rstrip())
                    if await run_blocking(_applied, app.directory, change):
                        continue
            except (OSError, RuntimeError, ValueError):
                pass
            return f"Could not verify {command} for {change.name}. Review the remaining edits."
        return None


def _applied(root: Path, change: PlayerChange) -> bool:
    row = _entries(read_config_bytes(root / _FILES[change.role])).get(change.uuid)
    if not change.enabled:
        return row is None
    if row is None or change.role != PlayerRole.BAN:
        return row is not None
    reason = change.reason.strip()
    return row.expires == "forever" and (not reason or reason == row.reason)
