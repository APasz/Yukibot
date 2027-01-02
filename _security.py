import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from threading import Lock
from typing import Literal, overload

import authority_service
import config
from _audit import audit_log
from _authority import AuthorityResource
from _json_data import is_integer
from profile_models import Power_Level as Power_Level
from profile_models import AccessSnapshot, RoleCodec

log = logging.getLogger(__name__)


ARTWORK_WRITE_ACCESS = Power_Level.admin
BLUEPRINT_ACCESS = Power_Level.user
LOG_ACCESS = Power_Level.sudo
MAP_READ_ACCESS = Power_Level.visitor
MAP_WRITE_ACCESS = Power_Level.user
RECIPE_WRITE_ACCESS = Power_Level.sudo
WORKSHOP_WRITE_ACCESS = Power_Level.sudo


class Access_Control(RoleCodec):
    LvL = Power_Level
    _DEV_BYPASS_USER_IDS: dict[Power_Level, int] = {
        Power_Level.guest: 9_000_000_000_000_000_001,
        Power_Level.visitor: 9_000_000_000_000_000_006,
        Power_Level.user: 9_000_000_000_000_000_002,
        Power_Level.admin: 9_000_000_000_000_000_003,
        Power_Level.sudo: 9_000_000_000_000_000_004,
        Power_Level.root: 9_000_000_000_000_000_005,
    }

    def __init__(self, pointer: Path | None = None):
        if pointer is None and config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
            self.pointer = authority_service.authority_cache_path(AuthorityResource.USERS)
        else:
            self.pointer = pointer or config.FILE_USERS
        self._managed = pointer is None
        self._snapshot = AccessSnapshot()
        self._reload_lock = Lock()
        self._loaded = False
        self._guests_enabled = getattr(config, "GUESTS_ALLOWED", True)
        self.reload()

    @classmethod
    def _highest_manageable_level(cls, actor_level: Power_Level) -> Power_Level | None:
        if actor_level >= Power_Level.root:
            return Power_Level.sudo
        if actor_level >= Power_Level.sudo:
            return Power_Level.admin
        if actor_level >= Power_Level.admin:
            return Power_Level.user
        return None

    @classmethod
    def _next_level(cls, level: Power_Level) -> Power_Level | None:
        try:
            index = cls._ORDERED_LEVELS.index(level)
        except ValueError:
            return None
        if index + 1 >= len(cls._ORDERED_LEVELS):
            return None
        return cls._ORDERED_LEVELS[index + 1]

    @classmethod
    def _prev_level(cls, level: Power_Level) -> Power_Level | None:
        try:
            index = cls._ORDERED_LEVELS.index(level)
        except ValueError:
            return None
        if index == 0:
            return None
        return cls._ORDERED_LEVELS[index - 1]

    @property
    def _roles(self) -> dict[int, Power_Level]:
        return self._snapshot.roles

    @_roles.setter
    def _roles(self, roles: dict[int, Power_Level]) -> None:
        self._snapshot = AccessSnapshot(roles, self._snapshot.denied, self._snapshot.generations)

    def _load_snapshot(self) -> AccessSnapshot:
        if self._managed:
            if db := authority_service.profile_store:
                return AccessSnapshot.parse(db.permissions())
            if authority_service.check_link and config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
                return authority_service.load_remote_access(allow_cached=not self._loaded)
        raw = authority_service.load_authority_json(AuthorityResource.USERS, self.pointer)
        roles, problems = self._parse_roles(raw)
        for problem in problems:
            log.warning(problem)
        return AccessSnapshot(roles)

    def reload(self) -> bool:
        # A slow periodic refresh must not finish after a newer administrative change.
        with self._reload_lock:
            try:
                snapshot = self._load_snapshot()
            except Exception:
                log.exception("Failed to load permissions from %s", self.pointer)
                return False
            self._snapshot = snapshot
            if self._managed:
                authority_service.access = snapshot
            self._loaded = True
            return True

    @classmethod
    def dev_bypass_user_id(cls, level: Power_Level) -> int:
        return cls._DEV_BYPASS_USER_IDS[level]

    @classmethod
    def dev_bypass_level(cls, user_id: int) -> Power_Level | None:
        lookup = int(user_id)
        for level, candidate_user_id in cls._DEV_BYPASS_USER_IDS.items():
            if candidate_user_id == lookup:
                return level
        return None

    @classmethod
    def _assigned_level(cls, user_id: int, snapshot: AccessSnapshot) -> Power_Level:
        if not is_integer(user_id):
            raise ValueError("User ID must be an integer.")
        if config.INDEV and (dev_level := cls.dev_bypass_level(user_id)) is not None:
            return dev_level
        return snapshot.roles.get(user_id, Power_Level.guest)

    def level_of(self, user_id: int) -> Power_Level:
        snapshot = self._snapshot
        level = self._assigned_level(user_id, snapshot)
        return Power_Level.guest if user_id in snapshot.denied else level

    def assigned_level(self, user_id: int) -> Power_Level:
        """A disabled account keeps its place in the management hierarchy."""
        return self._assigned_level(user_id, self._snapshot)

    def can(self, user_id: int, required: Power_Level) -> bool:
        snapshot = self._snapshot
        if user_id in snapshot.denied or (self._managed and not self._loaded and authority_service.check_link):
            return False
        level = self._assigned_level(user_id, snapshot)
        return level >= required and (self._guests_enabled or level != Power_Level.guest)

    def serializable(self) -> Mapping[str, list[int]]:
        return self._serializable_roles(self._roles)

    def explicit_roles(self) -> dict[int, Power_Level]:
        snapshot = self._snapshot
        return {uid: level for uid, level in snapshot.roles.items() if uid not in snapshot.denied}

    def highest_manageable_level(self, actor_user_id: int) -> Power_Level | None:
        return self._highest_manageable_level(self.level_of(actor_user_id))

    def can_manage_target(self, actor_user_id: int, target_user_id: int) -> bool:
        if int(actor_user_id) == int(target_user_id):
            return False

        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None:
            return False

        current_level = self.assigned_level(target_user_id)
        return current_level <= highest_manageable and current_level < actor_level

    def next_promoted_level(self, actor_user_id: int, target_user_id: int) -> Power_Level | None:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None or int(actor_user_id) == int(target_user_id):
            return None

        current_level = self.assigned_level(target_user_id)
        next_level = self._next_level(current_level)
        if next_level is None or next_level > highest_manageable:
            return None
        if current_level >= actor_level:
            return None
        return next_level

    def next_demoted_level(self, actor_user_id: int, target_user_id: int) -> Power_Level | None:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None or int(actor_user_id) == int(target_user_id):
            return None

        current_level = self.assigned_level(target_user_id)
        previous_level = self._prev_level(current_level)
        if previous_level is None or current_level > highest_manageable:
            return None
        if current_level >= actor_level:
            return None
        return previous_level

    def promote(self, actor_user_id: int, target_user_id: int) -> Power_Level:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None:
            raise PermissionError("You are not allowed to promote users.")

        current_level = self.assigned_level(target_user_id)
        next_level = self._next_level(current_level)
        if next_level is None:
            raise ValueError("That user is already at the highest level.")
        if next_level > highest_manageable:
            raise PermissionError(f"You can only promote users up to {highest_manageable.name.title()}.")
        if int(actor_user_id) == int(target_user_id):
            raise PermissionError("You cannot change your own privilege level.")
        if current_level >= actor_level:
            raise PermissionError("You cannot change a user with your own level or higher.")

        self._write_changes(actor_user_id, {target_user_id: next_level}, {target_user_id: current_level})
        audit_log(
            "security.role_promoted",
            actor_user_id=int(actor_user_id),
            target_user_id=int(target_user_id),
            new_level=next_level.name,
        )
        return next_level

    def grant_visitor(self, actor_user_id: int, target_user_id: int) -> Power_Level:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None:
            raise PermissionError("You are not allowed to grant visitor access.")
        if Power_Level.visitor > highest_manageable:
            raise PermissionError(f"You can only grant users up to {highest_manageable.name.title()}.")
        if int(actor_user_id) == int(target_user_id):
            raise PermissionError("You cannot change your own privilege level.")

        current_level = self.assigned_level(target_user_id)
        if current_level >= actor_level:
            raise PermissionError("You cannot change a user with your own level or higher.")
        if current_level is Power_Level.visitor:
            raise ValueError("That user is already a Visitor.")
        if current_level > Power_Level.visitor:
            raise ValueError(f"That user already has {current_level.name.title()} access.")

        self._write_changes(actor_user_id, {target_user_id: Power_Level.visitor}, {target_user_id: current_level})
        audit_log(
            "security.visitor_granted",
            actor_user_id=int(actor_user_id),
            target_user_id=int(target_user_id),
            new_level=Power_Level.visitor.name,
        )
        return Power_Level.visitor

    def demote(self, actor_user_id: int, target_user_id: int) -> Power_Level:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None:
            raise PermissionError("You are not allowed to demote users.")

        current_level = self.assigned_level(target_user_id)
        previous_level = self._prev_level(current_level)
        if previous_level is None:
            raise ValueError("Guest users cannot be demoted.")
        if current_level > highest_manageable:
            raise PermissionError(f"You can only demote users up to {highest_manageable.name.title()}.")
        if int(actor_user_id) == int(target_user_id):
            raise PermissionError("You cannot change your own privilege level.")
        if current_level >= actor_level:
            raise PermissionError("You cannot change a user with your own level or higher.")

        self._write_changes(actor_user_id, {target_user_id: previous_level}, {target_user_id: current_level})
        audit_log(
            "security.role_demoted",
            actor_user_id=int(actor_user_id),
            target_user_id=int(target_user_id),
            new_level=previous_level.name,
        )
        return previous_level

    def demote_to_guest_many(self, actor_user_id: int, target_user_ids: Iterable[int]) -> tuple[int, ...]:
        actor_level = self.level_of(actor_user_id)
        highest_manageable = self._highest_manageable_level(actor_level)
        if highest_manageable is None:
            raise PermissionError("You are not allowed to demote users.")

        unique_target_ids = sorted(set(target_user_ids))
        if not unique_target_ids:
            return ()

        removable: dict[int, Power_Level] = {}
        for target_user_id in unique_target_ids:
            current_level = self.assigned_level(target_user_id)
            if current_level is Power_Level.guest:
                continue
            if target_user_id == int(actor_user_id):
                continue
            if current_level > highest_manageable:
                continue
            if current_level >= actor_level:
                continue
            removable[target_user_id] = current_level

        if not removable:
            return ()

        self._write_changes(actor_user_id, dict.fromkeys(removable, Power_Level.guest), removable)
        audit_log(
            "security.roles_cleared_to_guest",
            actor_user_id=int(actor_user_id),
            target_user_ids=tuple(removable),
        )
        return tuple(removable)

    def _write_changes(
        self, actor: int, targets: dict[int, Power_Level], expected: dict[int, Power_Level]
    ) -> None:
        if self._managed and authority_service.update_levels:
            authority_service.update_levels(actor, targets, expected)
            self.reload()
            return
        roles = self._roles | targets
        payload = self._serializable_roles(roles)
        saved = authority_service.save_authority_json(AuthorityResource.USERS, self.pointer, payload)
        parsed_roles, problems = self._parse_roles(saved)
        for problem in problems:
            log.warning(problem)
        self._roles = parsed_roles

    @overload
    async def perm_check(self, user_id: int, required: Power_Level, *, silent: Literal[False] = False) -> None: ...

    @overload
    async def perm_check(self, user_id: int, required: Power_Level, *, silent: Literal[True]) -> bool: ...

    async def perm_check(self, user_id: int, required: Power_Level, *, silent: bool = False) -> bool | None:
        ok = self.can(user_id, required)
        if silent:
            return ok
        if not ok:
            raise PermissionError(
                f"Insufficient level: {self.level_of(user_id).name.title()} < {required.name.title()}"
            )


# AiviA APasz
