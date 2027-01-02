from __future__ import annotations

import enum
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import wraps
from threading import Lock, RLock
from typing import overload

import hikari
from hikari.snowflakes import Snowflake

import authority_service
import config
from _authority import AuthorityResource, NameMutationKind, read_json_object, write_json_object
from _errors import require_type
from _json_data import is_dict, is_integer, is_list
from config import Singleton
from profile_models import DisplayNameOverrides as DisplayNameOverrides
from profile_models import GameAccount, GameProvider, LinkQuery, NameCodec, ProfileEdit
from profile_models import UserNames as UserNames

log = logging.getLogger("system")


class NameResolutionStatus(enum.StrEnum):
    UNIQUE = enum.auto()
    AMBIGUOUS = enum.auto()
    NOT_FOUND = enum.auto()


@dataclass(frozen=True, slots=True)
class NameResolutionResult:
    status: NameResolutionStatus
    user_id: int | None = None
    candidate_ids: tuple[int, ...] = ()


class PersonaSurface(enum.StrEnum):
    APP = "app"
    DISCORD = "discord"
    WEB = "web"


@dataclass(frozen=True, slots=True)
class Persona:
    discord_id: hikari.Snowflake | None
    discord_username: str | None
    discord_global: str | None
    discord_nicks: dict[hikari.Snowflake, str]
    scopes: dict[str, str]
    display_override: str | None
    aliases: tuple[str, ...]


# Authority workers, Discord events and profile actions share one mutable name index.
name_cache_lock = RLock()
# Serialize downloads with queue delivery without holding the name index during HTTP.
_name_sync_lock = Lock()


def _name_write[**P, T](operation: Callable[P, T]) -> Callable[P, T]:
    @wraps(operation)
    def serialised(*args: P.args, **kwargs: P.kwargs) -> T:
        with name_cache_lock:
            return operation(*args, **kwargs)
    return serialised


class Name_Cache(NameCodec, metaclass=Singleton):
    def __init__(self):
        self.pointer = config.DISCORD_NAMES
        if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
            self.pointer = authority_service.authority_cache_path(AuthorityResource.NAMES)
        self.by_id: dict[int, UserNames] = {}
        self.by_alias: dict[str, set[int]] = {}
        self.by_platform_id: dict[str, dict[str, int]] = {}
        self._read()

    def _get_or_create_user(self, user_id: int) -> UserNames:
        user = self.by_id.get(user_id)
        if user is None:
            # A concurrent writer may have created the entry since the lookup.
            user = self.by_id.setdefault(user_id, UserNames())
        return user

    @_name_write
    def reload_profiles(self) -> None:
        db = authority_service.profile_store
        if db is None:
            raise RuntimeError("Local profile storage is unavailable.")
        entries = db.names()
        for entry in entries.values():
            self._normalise_user(entry)
        self.by_id = entries
        self._rebuild_aliases()

    @_name_write
    def sync_profile_id(self, user_id: int) -> None:
        """Reconcile a single account with the local profile store."""
        db = authority_service.profile_store
        if db is None:
            return
        previous = self.by_id.get(user_id)
        current = db.profile_names(user_id)
        if current is not None:
            self._normalise_user(current)
        if current == previous:
            return
        if current is None:
            del self.by_id[user_id]
        else:
            self.by_id[user_id] = current
        # Logins, preferences and grants can add an empty profile with nothing to index.
        if any(
            entry and (entry.names or entry.nicknames or entry.display_overrides.value or entry.platform_ids)
            for entry in (previous, current)
        ):
            self._rebuild_aliases()

    def _read(self) -> None:
        if authority_service.profile_store:
            self.reload_profiles()
            return
        remote = config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE
        if remote and self.refresh_from_authority():
            return
        path = config.DISCORD_NAMES if remote and not self.pointer.exists() else self.pointer
        if not remote and not path.exists():
            self._dump()
            return
        try:
            self.by_id = self._entries_from_serialized(read_json_object(path))
        except (TypeError, ValueError, OSError):
            if not remote:
                raise
            log.exception("No valid name snapshot is available. Starting with an empty cache.")
            self.by_id = {}
        self._rebuild_aliases()

    @_name_write
    def serializable(self, user_ids: set[int] | None = None) -> dict[str, object]:
        source = (
            self.by_id.items()
            if user_ids is None
            else ((uid, self.by_id[uid]) for uid in user_ids if uid in self.by_id)
        )
        return {str(uid): entry.model_dump(mode="json", exclude={"names"}) for uid, entry in source}

    def _save(self, *user_ids: int) -> None:
        if db := authority_service.profile_store:
            try:
                db.save_names((uid, self.by_id[uid]) for uid in user_ids)
            except Exception:
                self.reload_profiles()
                raise
            return
        self._dump()

    def _dump(self) -> None:
        write_json_object(self.pointer, self.serializable())

    def _queue_remote_mutation(self, kind: NameMutationKind, **payload: object) -> None:
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
            return
        event: dict[str, object] = {"kind": kind.value}
        if authority_service.check_link:
            uid = payload.get("user_id")
            if not is_integer(uid) or uid <= 0:
                raise ValueError("A name update requires a positive Discord ID.")
            event["timestamp_ns"] = time.time_ns()
            event["generation"] = authority_service.access.generation(uid)
        event.update(payload)
        authority_service.queue_remote_name_mutation(event)

    def refresh_from_authority(self) -> bool:
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
            return False
        pending = authority_service.authority_pending_names_path()
        with _name_sync_lock:
            if pending.exists():
                log.warning("Name authority refresh deferred while mutations remain queued")
                return False
            try:
                raw = authority_service.fetch_remote_payload(AuthorityResource.NAMES)
                entries = self._entries_from_serialized(raw)
            except (TypeError, ValueError, OSError, RuntimeError):
                log.warning("Cannot refresh names. Keeping the current cache.", exc_info=True)
                return False
            with name_cache_lock:
                if pending.exists():
                    return False
                try:
                    write_json_object(self.pointer, raw)
                except OSError:
                    log.warning("Cannot cache names. Using the current response.", exc_info=True)
                self.by_id = entries
                self._rebuild_aliases()
            return True

    def flush_pending_mutations(self) -> int:
        with _name_sync_lock:
            return authority_service.flush_remote_name_mutations()

    def _sync_known_names(self, user: UserNames) -> None:
        user.names = self._derived_known_names(user)

    def _retain_known_names(self, user: UserNames, names: Iterable[object]) -> None:
        allowed = {text for name in names if (text := str(name))}
        if user.global_name not in allowed:
            user.global_name = None
        user.guild_names = {key: name for key, name in user.guild_names.items() if name in allowed}
        self._sync_known_names(user)

    @classmethod
    def _persona_from_entry(cls, user_id: int, user: UserNames) -> Persona:
        scope_aliases = {
            scope.casefold(): alias
            for scope, alias_data in user.games.items()
            if (alias := cls._normalised_optional_text(alias_data[0], label=f"{scope} alias")) is not None
        }
        return Persona(
            discord_id=hikari.Snowflake(user_id),
            discord_username=user.account,
            discord_global=user.global_name,
            discord_nicks={
                hikari.Snowflake(guild_id): nickname
                for guild_id, nickname in user.guild_names.items()
                if nickname
            },
            scopes=scope_aliases,
            display_override=user.display_overrides.value,
            aliases=tuple(alias for alias in cls._sorted_name_values(user.nicknames) if alias),
        )

    def persona(self, user_id: int) -> Persona | None:
        user = self.by_id.get(user_id)
        if user is None:
            return None
        return self._persona_from_entry(user_id, user)

    @classmethod
    def _normalised_alias_mapping[K](cls, game_aliases: Mapping[K, object] | None) -> dict[str, str | None]:
        if game_aliases is None:
            return {}
        aliases: dict[str, str | None] = {}
        for scope, alias in game_aliases.items():
            scope_key = cls._normalised_alias_scope(scope)
            aliases[scope_key] = cls._normalised_optional_text(alias, label=f"{scope_key} alias")
        return aliases

    def _normalised_general_aliases(self, user_id: int, values: Iterable[str]) -> set[str]:
        previous = self.by_id.get(user_id)
        aliases: set[str] = set()
        for value in values:
            alias = self._normalised_optional_text(value, label="general alias")
            if alias is None:
                raise ValueError("General aliases must not be empty.")
            # Discord identity updates can make an existing alias ambiguous.
            if previous is None or alias not in previous.nicknames:
                self._assert_unique_general_alias(user_id, alias)
            aliases.add(alias)
        return aliases

    @staticmethod
    def _alias_conflict_error(alias: str, *, scope: str | None = None) -> ValueError:
        if scope is None:
            return ValueError(f"General alias `{alias}` is already used by another user.")
        return ValueError(f"{scope.title()} alias `{alias}` is already used by another user.")

    @staticmethod
    def _platform_id_conflict_error(platform: str, platform_id: str) -> ValueError:
        label = "Steam ID" if platform == "steam" else f"{platform.title()} ID"
        return ValueError(f"{label} `{platform_id}` is already linked to another user.")

    @staticmethod
    def _game_uuid_conflict_error(scope: str, game_uuid: str) -> ValueError:
        return ValueError(f"{scope.title()} UUID `{game_uuid}` is already used by another user.")

    def _assert_unique_general_alias(self, user_id: int, alias: str) -> None:
        conflicting_ids = self.by_alias.get(alias.lower(), set()) - {user_id}
        if conflicting_ids:
            raise self._alias_conflict_error(alias)

    def _assert_unique_game_alias(self, user_id: int, scope: str, alias: str) -> None:
        normalised_scope = self._normalised_alias_scope(scope)
        conflicting_ids = self._resolve_game_alias_ids(alias, normalised_scope) - {user_id}
        if conflicting_ids:
            raise self._alias_conflict_error(alias, scope=normalised_scope)

    @staticmethod
    def _check_link(user_id: int, provider: GameProvider, identifier: str, edit: ProfileEdit | None) -> None:
        if authority_service.check_link:
            query = LinkQuery(discord_id=user_id, account=GameAccount(provider=provider, identifier=identifier))
            authority_service.check_link(query, edit)

    def _assert_unique_platform_id(self, user_id: int, platform: str, platform_id: str, *, edit: ProfileEdit | None = None) -> None:
        if platform == "steam" and self.get_platform_id(user_id, platform) != platform_id:
            self._check_link(user_id, "steam", platform_id, edit)
        conflicting_user_id = self.by_platform_id.get(platform, {}).get(platform_id)
        if conflicting_user_id is not None and conflicting_user_id != user_id:
            raise self._platform_id_conflict_error(platform, platform_id)

    def _assert_unique_game_uuid(self, user_id: int, scope: str, game_uuid: str, *, edit: ProfileEdit | None = None) -> None:
        if scope == "minecraft" and self.get_game_uuid(user_id, scope) != game_uuid:
            self._check_link(user_id, "minecraft", game_uuid, edit)
        conflicting_ids = self._resolve_game_uuid_ids(game_uuid, scope) - {user_id}
        if conflicting_ids:
            raise self._game_uuid_conflict_error(scope, game_uuid)

    @staticmethod
    def _set_names_payload(
        user_id: int,
        user: UserNames,
        *,
        guild_id: hikari.Snowflakeish | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "user_id": user_id,
            "account": user.account,
            "global_name": user.global_name,
            "avatar_hash": user.avatar_hash,
        }
        if guild_id is not None:
            scoped_guild_id = int(guild_id)
            payload["guild_id"] = scoped_guild_id
            payload["guild_name"] = user.guild_names.get(scoped_guild_id)
        return payload

    def _persist_identity_change(
        self,
        user_id: int,
        user: UserNames,
        *,
        guild_id: hikari.Snowflakeish | None = None,
    ) -> None:
        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.SET_NAMES,
            **self._set_names_payload(user_id, user, guild_id=guild_id),
        )

    def _apply_discord_identity(self, user: UserNames, discord_user: hikari.User | hikari.Member) -> bool:
        avatar = self._normalised_optional_text(discord_user.avatar_hash, label="Discord avatar hash")
        changed = (
            user.account != discord_user.username
            or user.global_name != discord_user.global_name
            or user.avatar_hash != avatar
        )
        if isinstance(discord_user, hikari.Member):
            guild_id = int(discord_user.guild_id)
            nickname = discord_user.nickname or None
            if user.guild_names.get(guild_id) != nickname:
                changed = True
                if nickname is None:
                    user.guild_names.pop(guild_id, None)
                else:
                    user.guild_names[guild_id] = nickname
        if changed:
            user.account = discord_user.username
            user.global_name = discord_user.global_name
            user.avatar_hash = avatar
            self._sync_known_names(user)
        return changed

    @_name_write
    def sync_members(self, members: Iterable[hikari.Member | hikari.User]) -> int:
        changed_members: list[hikari.Member | hikari.User] = []
        for member in members:
            user_id = int(member.id)
            if user_id in authority_service.access.denied:
                continue
            user = self._get_or_create_user(user_id)
            if self._apply_discord_identity(user, member):
                changed_members.append(member)

        if not changed_members:
            return 0

        self._rebuild_aliases()
        self._save(*(int(member.id) for member in changed_members))
        for member in changed_members:
            user_id = int(member.id)
            self._queue_remote_mutation(
                NameMutationKind.SET_NAMES,
                **self._set_names_payload(
                    user_id, self.by_id[user_id], guild_id=member.guild_id if isinstance(member, hikari.Member) else None
                ),
            )
        return len(changed_members)

    def sync_cached_members(self, cache: hikari.api.Cache) -> int:
        members: list[hikari.Member] = []
        for guild_members in cache.get_members_view().values():
            members.extend(guild_members.values())
        return self.sync_members(members)

    @_name_write
    def remove_guild_name(self, user_id: int, guild_id: hikari.Snowflakeish) -> bool:
        user = self.by_id.get(user_id)
        if user is None:
            return False

        before = user.model_dump(mode="json")
        user.guild_names.pop(int(guild_id), None)
        self._sync_known_names(user)
        if user.model_dump(mode="json") == before:
            return False

        self._persist_identity_change(user_id, user, guild_id=guild_id)
        return True

    @_name_write
    def upsert_manual_user(
        self,
        user_id: int,
        *,
        display_name: object | None = None,
        account: object | None = None,
        nicknames: Iterable[object] = (),
        game_aliases: Mapping[str, object | None] | None = None,
    ) -> bool:
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        nickname_values = tuple(nicknames)
        alias_updates = self._normalised_alias_mapping(game_aliases)
        normalised_nicknames: list[str] = []
        for nickname in nickname_values:
            alias = self._normalised_optional_text(nickname, label="nickname")
            if alias is not None:
                self._assert_unique_general_alias(user_id, alias)
                normalised_nicknames.append(alias)
        for scope, alias in alias_updates.items():
            if alias is not None:
                self._assert_unique_game_alias(user_id, scope, alias)

        account_name = self._normalised_optional_text(account, label="account")
        display = self._normalised_optional_text(display_name, label="display_name")
        user = self._get_or_create_user(user_id)
        before = user.model_dump(mode="json")
        user.is_manual = True

        if account_name is not None:
            user.account = account_name
        if display is not None:
            user.global_name = display

        for alias in normalised_nicknames:
            user.nicknames.add(alias)

        for scope, alias in alias_updates.items():
            if alias is None:
                user.games.pop(scope, None)
            else:
                user.games[scope] = (alias, user.games.get(scope, (None, None))[1])

        self._sync_known_names(user)
        if user.model_dump(mode="json") == before:
            return False

        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.UPSERT_MANUAL_USER,
            user_id=user_id,
            display_name=display,
            account=account_name,
            nicknames=normalised_nicknames,
            game_aliases=alias_updates,
        )
        return True

    def is_manual_user(self, user_id: int) -> bool:
        user = self.by_id.get(user_id)
        return user.is_manual if user is not None else False

    def get_display_override(self, user_id: int) -> str | None:
        user = self.by_id.get(user_id)
        if user is None:
            return None
        return user.display_overrides.value

    @_name_write
    def set_display_override(self, user_id: int, display_name: object | None) -> bool:
        value = self._normalised_optional_text(display_name, label="display override")
        if value == self.get_display_override(user_id):
            return False
        user = self._get_or_create_user(user_id)
        user.display_overrides.value = value
        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.SET_DISPLAY_OVERRIDE,
            user_id=user_id,
            display_name=value,
        )
        return True

    @_name_write
    def save_alias_profile(
        self,
        user_id: int,
        *,
        display_name: str,
        general_aliases: Iterable[str],
        app_aliases: Mapping[str, str],
        steam_id: str,
        minecraft_uuid: str,
        create_manual: bool = False,
        manual_display_name: str = "",
        edit: ProfileEdit | None = None,
    ) -> bool:
        """Validate the complete edit before applying any persistent mutations."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        previous = self.by_id.get(user_id)
        if create_manual and previous is not None:
            raise ValueError("User is already cached; select them from the user list instead.")
        display = self._normalised_optional_text(display_name, label="display name")
        manual_name = self._normalised_optional_text(manual_display_name, label="manual display name")
        nicknames = self._normalised_general_aliases(user_id, general_aliases)
        aliases = self._normalised_alias_mapping(app_aliases)
        for scope, alias in aliases.items():
            if alias is not None and alias != self.get_game_alias(user_id, scope):
                self._assert_unique_game_alias(user_id, scope, alias)
        steam = self._norm_steam_id(steam_id)
        uuid = self._normalised_game_uuid("minecraft", minecraft_uuid)
        if steam is not None:
            self._assert_unique_platform_id(user_id, "steam", steam, edit=edit)
        if uuid is not None:
            self._assert_unique_game_uuid(user_id, "minecraft", uuid, edit=edit)

        if edit is not None:
            db = authority_service.profile_store
            if db is None:
                raise RuntimeError("Profile edits require the authority.")
            entry = previous.model_copy(deep=True) if previous else UserNames()
            if create_manual:
                entry.is_manual = True
                entry.global_name = manual_name
            entry.display_overrides.value = display
            entry.nicknames = nicknames
            for scope, alias in aliases.items():
                account = uuid if scope == "minecraft" else entry.games.get(scope, (None, None))[1]
                if alias or account:
                    entry.games[scope] = (alias, account)
                else:
                    entry.games.pop(scope, None)
            if steam:
                entry.platform_ids["steam"] = steam
            else:
                entry.platform_ids.pop("steam", None)
            self._sync_known_names(entry)
            db.save_names([(user_id, entry)], edit)
            self.by_id[user_id] = entry
            self._rebuild_aliases()
            return previous != entry

        before = None if previous is None else previous.model_dump(mode="json")
        if create_manual:
            self.upsert_manual_user(user_id, display_name=manual_name)
        self.set_display_override(user_id, display)
        self.set_general_aliases(user_id, nicknames)
        for scope, alias in aliases.items():
            if alias is None:
                if self.get_game_alias(user_id, scope):
                    self.remove_game_alias(user_id, scope, preserve_uuid=True)
            elif alias != self.get_game_alias(user_id, scope):
                self.set_game_alias(user_id, scope, alias)
        self.set_platform_id(user_id, "steam", steam)
        self.set_game_uuid(user_id, "minecraft", uuid)
        current = self.by_id.get(user_id)
        return before != (None if current is None else current.model_dump(mode="json"))

    @_name_write
    def set_general_aliases(self, user_id: int, values: Iterable[str]) -> bool:
        """Replace the nickname set with one index rebuild and cache write."""
        aliases = self._normalised_general_aliases(user_id, values)
        user = self.by_id.get(user_id)
        previous = user.nicknames if user is not None else set[str]()
        if previous == aliases:
            return False
        if user is None:
            user = self._get_or_create_user(user_id)
        user.nicknames = aliases
        self._rebuild_aliases()
        self._save(user_id)
        for alias in sorted(previous - aliases):
            self._queue_remote_mutation(NameMutationKind.REMOVE_NAME, user_id=user_id, name=alias)
        for alias in sorted(aliases - previous):
            self._queue_remote_mutation(NameMutationKind.ADD_NAME, user_id=user_id, name=alias, is_name=False)
        return True

    @_name_write
    def apply_mutation_event(self, event: dict[str, object]) -> bool:
        raw_kind = event.get("kind")
        if not isinstance(raw_kind, str):
            raise ValueError("Name mutation event must include string kind")
        kind = NameMutationKind(raw_kind)
        raw_user_id = event.get("user_id")
        if not is_integer(raw_user_id) or raw_user_id <= 0:
            raise ValueError("Name mutation event must include integer user_id")
        if db := authority_service.profile_store:
            stamp = event.get("timestamp_ns", 0)
            generation = event.get("generation", 0)
            if not is_integer(stamp) or not is_integer(generation):
                raise ValueError("Invalid name update metadata.")
            if not db.accepts_event(raw_user_id, stamp, generation):
                return False
        previous = self.by_id.get(raw_user_id)
        user = previous.model_copy(deep=True) if previous else UserNames()
        if kind is NameMutationKind.ADD_NAME:
            name = self._normalised_optional_text(event.get("name"), label="nickname")
            if name is None:
                raise ValueError("add_name mutation nickname must not be empty")
            is_name = bool(event.get("is_name", True))
            if not is_name:
                self._assert_unique_general_alias(raw_user_id, name)
                user.nicknames.add(name)
        elif kind is NameMutationKind.CLEAN_NAMES:
            names = event.get("names")
            if not is_list(names):
                raise ValueError("clean_names mutation requires names list")
            self._retain_known_names(user, names)
        elif kind is NameMutationKind.SET_DISPLAY_OVERRIDE:
            display_name = self._normalised_optional_text(
                event.get("display_name"),
                label="display override",
            )
            user.display_overrides.value = display_name
        elif kind is NameMutationKind.REMOVE_GAME_ALIAS:
            user.games.pop(str(event["scope"]).lower(), None)
        elif kind is NameMutationKind.REMOVE_NAME:
            user.nicknames.discard(str(event["name"]))
        elif kind is NameMutationKind.SET_GAME_ALIAS:
            scope = self._normalised_alias_scope(event.get("scope"))
            alias = self._normalised_optional_text(event.get("alias"), label=f"{scope} alias")
            if alias is None:
                raise ValueError("set_game_alias mutation alias must not be empty")
            self._assert_unique_game_alias(raw_user_id, scope, alias)
            user.games[scope] = (alias, user.games.get(scope, (None, None))[1])
        elif kind is NameMutationKind.SET_GAME_UUID:
            scope = self._normalised_alias_scope(event.get("scope"))
            uuid = self._normalised_game_uuid(scope, event.get("uuid"))
            if uuid is not None:
                self._assert_unique_game_uuid(raw_user_id, scope, uuid)
            name, _ = user.games.get(scope, (None, None))
            if name is None and uuid is None:
                user.games.pop(scope, None)
            else:
                user.games[scope] = (name, uuid)
        elif kind is NameMutationKind.SET_NAMES:
            account_in_event = "account" in event
            global_name_in_event = "global_name" in event
            avatar_hash_in_event = "avatar_hash" in event
            raw_account = event.get("account")
            if account_in_event:
                user.account = str(raw_account) if raw_account is not None else None
            raw_global_name = event.get("global_name")
            if global_name_in_event:
                user.global_name = str(raw_global_name) if raw_global_name is not None else None
            if avatar_hash_in_event:
                user.avatar_hash = self._normalised_optional_text(
                    event.get("avatar_hash"),
                    label="Discord avatar hash",
                )
            raw_guild_id = event.get("guild_id")
            raw_guild_names = event.get("guild_names")
            if raw_guild_id is not None and raw_guild_names is not None:
                raise ValueError("set_names mutation can't include both guild_id and guild_names")
            if raw_guild_names is not None:
                if not is_dict(raw_guild_names):
                    raise ValueError("set_names mutation guild_names must be an object")
                guild_names: dict[int, str] = {}
                for guild_id, name in raw_guild_names.items():
                    if not isinstance(guild_id, (str, int)):
                        raise ValueError("set_names mutation guild_names requires integer guild IDs")
                    if text := str(name):
                        guild_names[int(guild_id)] = text
                user.guild_names = guild_names
            elif raw_guild_id is not None:
                if not isinstance(raw_guild_id, int):
                    raise ValueError("set_names mutation guild_id must be an integer")
                raw_guild_name = event.get("guild_name")
                if raw_guild_name is None:
                    user.guild_names.pop(raw_guild_id, None)
                else:
                    guild_name = str(raw_guild_name)
                    if guild_name:
                        user.guild_names[raw_guild_id] = guild_name
                    else:
                        user.guild_names.pop(raw_guild_id, None)
            elif "guild_name" in event:
                raise ValueError("set_names mutation guild_name requires guild_id")
            legacy_names = event.get("names")
            if legacy_names is not None and not is_list(legacy_names):
                raise ValueError("set_names mutation names must be a list when provided")
            if account_in_event or global_name_in_event or raw_guild_names is not None or raw_guild_id is not None:
                self._sync_known_names(user)
            elif legacy_names is not None:
                self._retain_known_names(user, legacy_names)
        elif kind is NameMutationKind.SET_PLATFORM_ID:
            platform: str = self._norm_platform_key(event.get("platform"))
            platform_id: object | None = event.get("platform_id")
            value: str | None = (
                self._norm_steam_id(platform_id) if platform == "steam" else self._norm_platform_id(platform_id)
            )
            if value is None:
                user.platform_ids.pop(platform, None)
            else:
                self._assert_unique_platform_id(raw_user_id, platform, value)
                user.platform_ids[platform] = value
        elif kind is NameMutationKind.UPSERT_MANUAL_USER:
            user.is_manual = True
            account: str | None = self._normalised_optional_text(event.get("account"), label="account")
            display_name: str | None = self._normalised_optional_text(event.get("display_name"), label="display_name")
            if account is not None:
                user.account = account
            if display_name is not None:
                user.global_name = display_name

            raw_nicknames: object = event.get("nicknames", ())
            if not is_list(raw_nicknames):
                raise ValueError("upsert_manual_user mutation nicknames must be a list")
            for raw_nickname in raw_nicknames:
                nickname = self._normalised_optional_text(raw_nickname, label="nickname")
                if nickname is not None:
                    self._assert_unique_general_alias(raw_user_id, nickname)
                    user.nicknames.add(nickname)

            raw_game_aliases: object = event.get("game_aliases", {})
            if not is_dict(raw_game_aliases):
                raise ValueError("upsert_manual_user mutation game_aliases must be an object")
            for scope, alias in self._normalised_alias_mapping(raw_game_aliases).items():
                if alias is None:
                    user.games.pop(scope, None)
                else:
                    self._assert_unique_game_alias(raw_user_id, scope, alias)
                    user.games[scope] = (alias, user.games.get(scope, (None, None))[1])
            self._sync_known_names(user)

        changed = user != (previous or UserNames())
        if changed:
            self.by_id[raw_user_id] = user
            self._rebuild_aliases()
            self._save(raw_user_id)
        return changed

    @_name_write
    def add_name(self, user_id: int, name: str, is_name: bool = True):
        if is_name:
            raise ValueError("Known names are derived from Discord identity and cannot be added directly.")
        alias: str | None = self._normalised_optional_text(name, label="general alias")
        if alias is None:
            raise ValueError("general alias must not be empty")
        self._assert_unique_general_alias(user_id, alias)
        user: UserNames = self._get_or_create_user(user_id)
        if alias not in user.nicknames:
            user.nicknames.add(alias)
            self._rebuild_aliases()
            self._save(user_id)
            self._queue_remote_mutation(NameMutationKind.ADD_NAME, user_id=user_id, name=alias, is_name=False)

    @_name_write
    def set_names(self, user: hikari.User | hikari.Member) -> None:
        if not user:
            return  # pyright: ignore[reportUnreachable]
        user_id: int = int(user.id)
        if user_id in authority_service.access.denied:
            return
        entry = self._get_or_create_user(user_id)
        if not self._apply_discord_identity(entry, user):
            return

        guild_id: Snowflake | None = user.guild_id if isinstance(user, hikari.Member) else None
        self._persist_identity_change(user_id, entry, guild_id=guild_id)

    @_name_write
    def remove_game_alias(self, user_id: int, scope: str, *, preserve_uuid: bool = False) -> None:
        user: UserNames | None = self.by_id.get(user_id)
        scope_key = self._normalised_alias_scope(scope)
        if user is None or scope_key not in user.games:
            return
        _, uuid = user.games[scope_key]
        if preserve_uuid and uuid is not None:
            user.games[scope_key] = (None, uuid)
        else:
            user.games.pop(scope_key)
        self._save(user_id)
        self._queue_remote_mutation(NameMutationKind.REMOVE_GAME_ALIAS, user_id=user_id, scope=scope_key)
        if preserve_uuid and uuid is not None:
            # Older authorities remove the entire game profile; restore its account link.
            self._queue_remote_mutation(NameMutationKind.SET_GAME_UUID, user_id=user_id, scope=scope_key, uuid=uuid)

    @_name_write
    def remove_name(self, user_id: int, name: str) -> None:
        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return
        user.nicknames.discard(name)
        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(NameMutationKind.REMOVE_NAME, user_id=user_id, name=name)

    @_name_write
    def set_game_alias(self, user_id: int, scope: str, alias: str) -> None:
        normalised_scope: str = self._normalised_alias_scope(scope)
        normalised_alias: str | None = self._normalised_optional_text(alias, label=f"{normalised_scope} alias")
        if normalised_alias is None:
            raise ValueError("game alias must not be empty")
        self._assert_unique_game_alias(user_id, normalised_scope, normalised_alias)
        user: UserNames = self._get_or_create_user(user_id)
        user.games[normalised_scope] = (normalised_alias, user.games.get(normalised_scope, (None, None))[1])
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.SET_GAME_ALIAS,
            user_id=user_id,
            scope=normalised_scope,
            alias=normalised_alias,
        )

    @staticmethod
    def _norm_platform_key(platform: object | None) -> str:
        value: str = str(platform).strip().lower() if platform is not None else ""
        if not value:
            raise ValueError("platform can't be empty")
        return value

    @staticmethod
    def _norm_platform_id(platform_id: object | None) -> str | None:
        if platform_id is None:
            return None
        value: str = str(platform_id).strip()
        if not value:
            return None
        return value

    @_name_write
    def set_platform_id(self, user_id: int, platform: object, platform_id: object | None) -> bool:
        platform_key = self._norm_platform_key(platform)
        user = self.by_id.get(user_id)
        raw_current = user.platform_ids.get(platform_key) if user is not None else None
        value = self._norm_steam_id(platform_id) if platform_key == "steam" else self._norm_platform_id(platform_id)
        current = self._norm_platform_id(raw_current)
        if current == value:
            return False

        if value is not None:
            self._assert_unique_platform_id(user_id, platform_key, value)
        if user is None:
            user = self._get_or_create_user(user_id)
        if value is None:
            user.platform_ids.pop(platform_key, None)
        else:
            user.platform_ids[platform_key] = value

        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.SET_PLATFORM_ID,
            user_id=user_id,
            platform=platform_key,
            platform_id=value,
        )
        return True

    def get_platform_id(self, user_id: int, platform: object) -> str | None:
        try:
            platform_key = self._norm_platform_key(platform)
        except ValueError:
            return None

        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return None

        value = self._norm_platform_id(user.platform_ids.get(platform_key))
        if value is not None and platform_key == "steam":
            try:
                value = self._norm_steam_id(value)
            except ValueError:
                value = None
        return value

    def resolve_platform_to_id(self, platform: object, platform_id: object | None) -> int | None:
        try:
            platform_key: str = self._norm_platform_key(platform)
        except ValueError:
            return None
        resolved_platform_id: str | None
        if platform_key == "steam":
            try:
                resolved_platform_id = self._norm_steam_id(platform_id)
            except ValueError:
                return None
        else:
            resolved_platform_id = self._norm_platform_id(platform_id)
        if not resolved_platform_id:
            return None
        return self.by_platform_id.get(platform_key, {}).get(resolved_platform_id)

    def list_platform_ids(self, user_id: int) -> dict[str, str]:
        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return {}

        out: dict[str, str] = {}
        for platform, raw_id in user.platform_ids.items():
            try:
                platform_key: str = self._norm_platform_key(platform)
            except ValueError:
                continue
            resolved_platform_id: str | None
            if platform_key == "steam":
                try:
                    resolved_platform_id = self._norm_steam_id(raw_id)
                except ValueError:
                    continue
            else:
                resolved_platform_id = self._norm_platform_id(raw_id)
            if resolved_platform_id:
                out[platform_key] = resolved_platform_id

        return dict[str, str](sorted(out.items()))

    @_name_write
    def set_game_uuid(self, user_id: int, scope: str, uuid: object | None) -> bool:
        scope_key = self._normalised_alias_scope(scope)
        value = self._normalised_game_uuid(scope_key, uuid)
        user = self.by_id.get(user_id)
        existing = user.games.get(scope_key, (None, None)) if user is not None else (None, None)
        if existing[1] == value:
            return False
        if value is not None:
            self._assert_unique_game_uuid(user_id, scope_key, value)
        if user is None:
            user = self._get_or_create_user(user_id)
        name, _ = existing
        if name is None and value is None:
            user.games.pop(scope_key, None)
        else:
            user.games[scope_key] = (name, value)
        self._save(user_id)
        self._queue_remote_mutation(NameMutationKind.SET_GAME_UUID, user_id=user_id, scope=scope_key, uuid=value)
        return True

    @_name_write
    def set_game_profile(self, user_id: int, scope: object, alias: object, uuid: object | None = None) -> bool:
        scope_key = self._normalised_alias_scope(scope)
        alias_value = self._normalised_optional_text(alias, label=f"{scope_key} alias")
        if alias_value is None:
            raise ValueError("game alias must not be empty")
        uuid_value = self._normalised_game_uuid(scope_key, uuid)
        self._assert_unique_game_alias(user_id, scope_key, alias_value)
        if uuid_value is not None:
            self._assert_unique_game_uuid(user_id, scope_key, uuid_value)
        user: UserNames = self._get_or_create_user(user_id)
        current_value = user.games.get(scope_key)
        next_value = (alias_value, uuid_value)
        if current_value == next_value:
            return False
        user.games[scope_key] = next_value
        self._save(user_id)
        self._queue_remote_mutation(
            NameMutationKind.SET_GAME_ALIAS,
            user_id=user_id,
            scope=scope_key,
            alias=alias_value,
        )
        self._queue_remote_mutation(
            NameMutationKind.SET_GAME_UUID,
            user_id=user_id,
            scope=scope_key,
            uuid=uuid_value,
        )
        return True

    def get_game_alias(self, user_id: int, scope: str) -> str | None:
        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return None
        alias_data: tuple[str | None, str | None] | None = user.games.get(scope.lower())
        return alias_data[0] if alias_data else None

    def get_game_uuid(self, user_id: int, scope: str) -> str | None:
        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return None
        alias_data: tuple[str | None, str | None] | None = user.games.get(scope.lower())
        return alias_data[1] if alias_data else None

    def resolve_game_alias_to_id(self, alias: str, scope: str) -> int | None:
        scope_key = self._normalised_alias_scope(scope)
        alias_value = self._normalised_optional_text(alias, label=f"{scope_key} alias")
        if alias_value is None:
            return None
        result = self._resolve_candidate_result(
            self._resolve_game_alias_ids(alias_value, scope_key),
            alias_value,
            prefer_global_name=False,
        )
        return result.user_id

    def relay_mention_name(
        self,
        user_id: int,
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
        default: str = "user",
    ) -> str:
        del preferred_guild_id
        persona = self.persona(user_id)
        if persona is None:
            return default
        resolved = self._resolve_surface_name(
            persona,
            surface=PersonaSurface.APP,
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
            default=default,
        )
        return resolved if resolved is not None else default

    @overload
    def relay_display_name(
        self,
        user_id: int,
        default: None,
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str | None: ...

    @overload
    def relay_display_name(
        self,
        user_id: int,
        default: str = "Unknown",
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str: ...

    def relay_display_name(
        self,
        user_id: int,
        default: str | None = "Unknown",
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str | None:
        del preferred_guild_id
        persona = self.persona(user_id)
        if persona is None:
            return default
        return self._resolve_surface_name(
            persona,
            surface=PersonaSurface.APP,
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
            default=default,
        )

    @overload
    def web_display_name(
        self,
        user_id: int,
        default: None,
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> str | None: ...

    @overload
    def web_display_name(
        self,
        user_id: int,
        default: str = "Unknown",
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> str: ...

    def web_display_name(
        self,
        user_id: int,
        default: str | None = "Unknown",
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> str | None:
        persona = self.persona(user_id)
        if persona is None:
            return default
        return self._resolve_surface_name(
            persona,
            surface=PersonaSurface.WEB,
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
            default=default,
        )

    def discord_avatar_hash(self, user_id: int) -> str | None:
        user = self.by_id.get(user_id)
        return user.avatar_hash if user is not None else None

    def primary_guild_nickname(self, user_id: int) -> str | None:
        user = self.by_id.get(user_id)
        if user is None:
            return None
        return user.guild_names.get(int(config.DISCORD_GUILD))

    def web_mention_name(
        self,
        user_id: int,
        /,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        default: str = "user",
    ) -> str:
        persona = self.persona(user_id)
        if persona is None:
            return default
        resolved = self._resolve_surface_name(
            persona,
            surface=PersonaSurface.WEB,
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
            default=default,
        )
        return resolved if resolved is not None else default

    @overload
    def discord_display_name(
        self,
        user_id: int,
        default: None,
        /,
        *,
        fallback_display_name: str | None = None,
    ) -> str | None: ...

    @overload
    def discord_display_name(
        self,
        user_id: int,
        default: str = "user",
        /,
        *,
        fallback_display_name: str | None = None,
    ) -> str: ...

    def discord_display_name(
        self,
        user_id: int,
        default: str | None = "user",
        /,
        *,
        fallback_display_name: str | None = None,
    ) -> str | None:
        persona = self.persona(user_id)
        if persona is None:
            return fallback_display_name or default
        return self._resolve_surface_name(
            persona,
            surface=PersonaSurface.DISCORD,
            default=default,
            fallback_display_name=fallback_display_name,
        )

    @overload
    def discord_fallback_name(
        self,
        user_id: int,
        default: None,
        /,
        *,
        scope: str | None = None,
        fallback_display_name: str | None = None,
    ) -> str | None: ...

    @overload
    def discord_fallback_name(
        self,
        user_id: int,
        default: str = "user",
        /,
        *,
        scope: str | None = None,
        fallback_display_name: str | None = None,
    ) -> str: ...

    def discord_fallback_name(
        self,
        user_id: int,
        default: str | None = "user",
        /,
        *,
        scope: str | None = None,
        fallback_display_name: str | None = None,
    ) -> str | None:
        del scope
        fallback_name = self._normalised_optional_text(
            fallback_display_name,
            label="discord fallback display name",
        )
        return self.discord_display_name(
            user_id,
            default,
            fallback_display_name=fallback_name,
        )

    @staticmethod
    def _sorted_name_values(values: set[str]) -> list[str]:
        return sorted(values, key=str.casefold)

    @classmethod
    def _normalised_scope_candidates(
        cls,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> tuple[str, ...]:
        ordered: list[str] = []

        def add(raw_value: object | None) -> None:
            if raw_value is None:
                return
            value = str(raw_value).strip().lower()
            if value and value not in ordered:
                ordered.append(value)

        add(scope)
        add(preferred_platform)
        for platform in platforms:
            add(platform)
        return tuple(ordered)

    @staticmethod
    def discord_identity_label(global_name: str | None, username: str | None) -> str | None:
        if global_name and username and global_name.casefold() != username.casefold():
            return f"{global_name} [{username}]"
        return global_name or username

    @classmethod
    def _persona_scope_alias(
        cls,
        persona: Persona,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> str | None:
        for candidate in cls._normalised_scope_candidates(
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
        ):
            alias = persona.scopes.get(candidate)
            if alias:
                return alias
        return None

    @classmethod
    def _resolve_surface_name(
        cls,
        persona: Persona,
        *,
        surface: PersonaSurface,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        default: str | None = None,
        fallback_display_name: str | None = None,
    ) -> str | None:
        require_type(surface, PersonaSurface, "Invalid persona surface.", error=ValueError)
        manual_alias = persona.aliases[0] if persona.aliases else None
        scope_alias = None
        if surface is not PersonaSurface.DISCORD:
            scope_alias = cls._persona_scope_alias(
                persona, scope=scope, platforms=platforms, preferred_platform=preferred_platform,
            )

        if surface is PersonaSurface.APP:
            return (
                scope_alias
                or persona.display_override
                or persona.discord_global
                or persona.discord_username
                or manual_alias
                or default
            )

        return (
            persona.display_override
            or scope_alias
            or cls.discord_identity_label(persona.discord_global, persona.discord_username)
            or manual_alias
            or fallback_display_name
            or default
        )

    @staticmethod
    def _preferred_guild_display_name(
        entry: UserNames,
        preferred_guild_id: hikari.Snowflakeish | None = None,
    ) -> str | None:
        if preferred_guild_id is not None:
            preferred_name: str | None = entry.guild_names.get(int(preferred_guild_id))
            if preferred_name:
                return preferred_name

        if not entry.guild_names:
            return None

        return sorted(entry.guild_names.values(), key=str.casefold)[0]

    @overload
    def cached_display_name(
        self,
        user_id: int,
        default: None,
        /,
        *,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str | None: ...

    @overload
    def cached_display_name(
        self,
        user_id: int,
        default: str = "Unknown",
        /,
        *,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str: ...

    def cached_display_name(
        self,
        user_id: int,
        default: str | None = "Unknown",
        /,
        *,
        preferred_guild_id: hikari.Snowflakeish | None = config.DISCORD_GUILD,
    ) -> str | None:
        user: UserNames | None = self.by_id.get(user_id)
        if user is None:
            return default

        if override := user.display_overrides.value:
            return override
        del preferred_guild_id
        persona = self._persona_from_entry(user_id, user)
        return self._resolve_surface_name(persona, surface=PersonaSurface.DISCORD, default=default)

    def _resolve_candidate_result(
        self,
        candidate_ids: set[int],
        name: str,
        *,
        prefer_global_name: bool,
    ) -> NameResolutionResult:
        if not candidate_ids:
            return NameResolutionResult(NameResolutionStatus.NOT_FOUND)
        if len(candidate_ids) == 1:
            return NameResolutionResult(NameResolutionStatus.UNIQUE, next(iter(candidate_ids)))
        if not prefer_global_name:
            return NameResolutionResult(
                NameResolutionStatus.AMBIGUOUS, candidate_ids=tuple[int, ...](sorted(candidate_ids))
            )

        matching_global_names: set[int] = {
            user_id
            for user_id in candidate_ids
            if (
                (entry := self.by_id.get(user_id)) is not None
                and entry.global_name is not None
                and entry.global_name.lower() == name.lower()
            )
        }
        if len(matching_global_names) == 1:
            return NameResolutionResult(NameResolutionStatus.UNIQUE, next(iter(matching_global_names)))
        return NameResolutionResult(
            NameResolutionStatus.AMBIGUOUS, candidate_ids=tuple[int, ...](sorted(candidate_ids))
        )

    def resolve_name(
        self,
        name: str,
        scope: str | None = None,
        *,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        prefer_global_name: bool = False,
    ) -> NameResolutionResult:
        if scope:
            candidate_ids: set[int] = self._resolve_game_alias_ids(name, scope)
            result: NameResolutionResult = self._resolve_candidate_result(
                candidate_ids, name, prefer_global_name=prefer_global_name
            )
            if result.status is not NameResolutionStatus.NOT_FOUND:
                return result
        for platform_scope in self._normalised_scope_candidates(
            platforms=platforms,
            preferred_platform=preferred_platform,
        ):
            candidate_ids = self._resolve_game_alias_ids(name, platform_scope)
            result = self._resolve_candidate_result(
                candidate_ids,
                name,
                prefer_global_name=prefer_global_name,
            )
            if result.status is not NameResolutionStatus.NOT_FOUND:
                return result
        alias_result = self._resolve_candidate_result(
            self.by_alias.get(name.lower(), set()),
            name,
            prefer_global_name=prefer_global_name,
        )
        if alias_result.status is not NameResolutionStatus.NOT_FOUND:
            return alias_result
        if name.isnumeric():
            if (ident := int(name)) in self.by_id:
                return NameResolutionResult(NameResolutionStatus.UNIQUE, ident)
        return alias_result

    def resolve_to_id(
        self,
        name: str,
        scope: str | None = None,
        *,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
        prefer_global_name: bool = False,
    ) -> int | None:
        return self.resolve_name(
            name,
            scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
            prefer_global_name=prefer_global_name,
        ).user_id

    def _resolve_game_alias_ids(self, alias: str, scope: str | None) -> set[int]:
        matching_ids: set[int] = set()
        alias_key: str = alias.lower()
        scope_key: str | None = scope.lower() if scope else None
        for uid, entry in self.by_id.items():
            if scope_key is None:
                if any(alias_key in (name.lower() for name in data if name) for data in entry.games.values()):
                    matching_ids.add(uid)
            else:
                data: tuple[str | None, str | None] | None = entry.games.get(scope_key)
                if data and alias_key in (name.lower() for name in data if name):
                    matching_ids.add(uid)
        return matching_ids

    def _resolve_game_uuid_ids(self, game_uuid: str, scope: str | None) -> set[int]:
        matching_ids: set[int] = set()
        uuid_key = game_uuid.casefold()
        scope_key: str | None = scope.lower() if scope else None
        for uid, entry in self.by_id.items():
            if scope_key is None:
                if any(uuid_key == stored_uuid.casefold() for _, stored_uuid in entry.games.values() if stored_uuid):
                    matching_ids.add(uid)
            else:
                data: tuple[str | None, str | None] | None = entry.games.get(scope_key)
                if data is not None and data[1] is not None and data[1].casefold() == uuid_key:
                    matching_ids.add(uid)
        return matching_ids

    @overload
    async def best_known(
        self,
        user_id: int,
        default: None,
        /,
        scope: str | None = None,
        bot: hikari.GatewayBot | None = None,
    ) -> str | None: ...

    @overload
    async def best_known(
        self,
        user_id: int,
        default: str = "Unknown",
        /,
        scope: str | None = None,
        bot: hikari.GatewayBot | None = None,
    ) -> str: ...

    async def best_known(
        self,
        user_id: int,
        default: str | None = "Unknown",
        /,
        scope: str | None = None,
        bot: hikari.GatewayBot | None = None,
    ) -> str | None:
        if scope and (name := self.get_game_alias(user_id, scope)):
            return name
        if bot:
            if user := bot.cache.get_member(config.DISCORD_GUILD, user_id):
                self.set_names(user)
                return user.display_name
            if user := bot.cache.get_user(user_id):
                self.set_names(user)
                if user.display_name:
                    return user.display_name
            try:
                if user := await bot.rest.fetch_member(config.DISCORD_GUILD, user_id):
                    self.set_names(user)
                    return user.display_name
            except hikari.NotFoundError:
                pass
            except Exception as xcp:
                log.warning(f"Member fallback failed for {user_id}: {xcp}")
            try:
                if user := await bot.rest.fetch_user(user_id):
                    self.set_names(user)
                    if user.display_name:
                        return user.display_name
            except hikari.NotFoundError:
                pass
            except Exception as xcp:
                log.warning(f"User Fallback failed for {user_id}: {xcp}")
        return self.cached_display_name(user_id, default)

    @_name_write
    def clean(self, user_id: int, current_names: list[str]) -> None:
        user: UserNames | None = self.by_id.get(user_id)
        if not user:
            return
        allowed_names: set[str] = set[str](current_names)
        user.global_name = user.global_name if user.global_name in allowed_names else None
        user.guild_names = {guild_id: name for guild_id, name in user.guild_names.items() if name in allowed_names}
        self._sync_known_names(user)
        self._rebuild_aliases()
        self._save(user_id)
        self._queue_remote_mutation(NameMutationKind.CLEAN_NAMES, user_id=user_id, names=sorted(user.names))

    def _rebuild_aliases(self) -> None:
        aliases: dict[str, set[int]] = {}
        platforms: dict[str, dict[str, int]] = {}
        for uid, entry in self.by_id.items():
            self._sync_known_names(entry)
            for name in entry.names | entry.nicknames:
                aliases.setdefault(name.lower(), set()).add(uid)
            if entry.display_overrides.value:
                aliases.setdefault(entry.display_overrides.value.lower(), set()).add(uid)
            for platform, raw_id in entry.platform_ids.items():
                try:
                    platform_key = self._norm_platform_key(platform)
                except ValueError:
                    continue
                if platform_key == "steam":
                    try:
                        value = self._norm_steam_id(raw_id)
                    except ValueError:
                        continue
                else:
                    value = self._norm_platform_id(raw_id)
                if value:
                    platforms.setdefault(platform_key, {})[value] = uid
        self.by_alias = aliases
        self.by_platform_id = platforms

    def parse_mentions(
        self,
        text: str,
        replace: bool = True,
        *,
        scope: str | None = None,
        platforms: Iterable[object] = (),
        preferred_platform: object | None = None,
    ) -> tuple[str, set[int]]:
        """
        Parse @name mentions in the input text.

        Returns:
            - Modified string (if replace=True), original string otherwise
            - Set of resolved user IDs
        """
        mentions: set[int] = set[int]()

        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            uid: int | None = self.resolve_to_id(
                name,
                scope=scope,
                platforms=platforms,
                preferred_platform=preferred_platform,
            )
            if uid:
                mentions.add(uid)
                return f"<@{uid}>" if replace else match.group(0)
            return match.group(0)

        updated: str = re.sub(r"@([\w#-]+)", repl, text)
        return updated, mentions
