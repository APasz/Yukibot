"""Player Access wire types shared by the Settings editor and game adapter."""

from dataclasses import dataclass
from enum import StrEnum
from operator import is_none
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from apps._profile_models import EOS_ID_PATTERN, STEAM_ID_PATTERN
from apps._structured_settings import StructuredFieldBase

MINECRAFT_NAME = r"[A-Za-z0-9_]{1,16}"
PLAYER_ACCESS_KEY = "player-access"
PLAYER_COMMAND_BUDGET_SECONDS = 20
MAX_BAN_REASON = 160
SEVEN_DAYS_ID = rf"(?:Steam_{STEAM_ID_PATTERN}|EOS_{EOS_ID_PATTERN})"
MAX_ADMIN_LEVEL = 1000
MAX_BAN_MINUTES = 100 * 365 * 24 * 60
type PlayerName = Annotated[str, Field(pattern=f"^{MINECRAFT_NAME}$")]
type AdminLevel = Annotated[StrictInt, Field(ge=0, le=MAX_ADMIN_LEVEL)]
type PlayerConfirmation = Annotated[str, Field(pattern=f"^(?:{MINECRAFT_NAME}|{SEVEN_DAYS_ID})$")]
type SevenDaysName = Annotated[str, Field(min_length=1, pattern=r"^[^\p{Cc}\uFFFE\uFFFF]+$")]


class PlayerRole(StrEnum):
    WHITELIST = "whitelist"
    BAN = "ban"
    OPERATOR = "operator"


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlayerLookup(_Contract):
    name: PlayerName


class PlayerProfile(PlayerLookup):
    uuid: UUID

    @property
    def player_id(self) -> str:
        return str(self.uuid)


class PlayerBan(_Contract):
    reason: str | None = None
    source: str | None = None
    created: str | None = None
    expires: str | None = None


class _Membership(_Contract):
    discord_name: str | None = None
    whitelisted: bool = False
    ban: PlayerBan | None = None
    operator_level: int | None = None


class AccessPlayer(PlayerProfile, _Membership):
    avatar: str


class _SevenDaysProfile(_Contract):
    player_id: Annotated[str, Field(pattern=f"^{SEVEN_DAYS_ID}$")]
    name: SevenDaysName

    @model_validator(mode="after")
    def canonical_id(self) -> Self:
        user_id = self.player_id.partition("_")[2]
        if user_id != user_id.lower():
            raise ValueError("Use the canonical platform ID.")
        return self


class SevenDaysAccessPlayer(_SevenDaysProfile, _Membership):
    pass


class PlayerChange(PlayerProfile):
    role: PlayerRole
    enabled: StrictBool
    reason: str = Field(default="", max_length=MAX_BAN_REASON, pattern=r"^[^@\p{Cc}]*$")

    @model_validator(mode="after")
    def check_reason(self) -> Self:
        if self.reason and (self.role != PlayerRole.BAN or not self.enabled):
            raise ValueError("Only a new ban can include a reason.")
        return self


class SevenDaysChange(_SevenDaysProfile):
    role: PlayerRole
    enabled: StrictBool
    reason: str = Field(default="", max_length=MAX_BAN_REASON, pattern=r'^[^"\p{Cc}\uFFFE\uFFFF]*$')
    level: AdminLevel | None = None
    minutes: StrictInt | None = Field(default=None, ge=1, le=MAX_BAN_MINUTES)

    @model_validator(mode="after")
    def check_parameters(self) -> Self:
        if (self.level is not None) != (self.enabled and self.role == PlayerRole.OPERATOR):
            raise ValueError("Specify a level only when granting admin access.")
        if (self.minutes is not None) != (self.enabled and self.role == PlayerRole.BAN):
            raise ValueError("Specify a duration only when adding a ban.")
        if self.reason and self.minutes is None:
            raise ValueError("Only a new ban can include a reason.")
        return self


# Establish bans before grants. Revoke privileges before lifting bans.
_COMMAND_ORDER = (
    (PlayerRole.BAN, True),
    (PlayerRole.WHITELIST, True),
    (PlayerRole.OPERATOR, True),
    (PlayerRole.OPERATOR, False),
    (PlayerRole.WHITELIST, False),
    (PlayerRole.BAN, False),
)


def command_order(change: PlayerChange | SevenDaysChange) -> int:
    return _COMMAND_ORDER.index((change.role, change.enabled))


class PlayerAccessEdit(_Contract):
    revision: str
    changes: tuple[PlayerChange | SevenDaysChange, ...] = ()
    confirmed: tuple[PlayerConfirmation, ...] = ()

    def for_game[T: (PlayerChange, SevenDaysChange)](self, kind: type[T]) -> tuple[T, ...]:
        if not self.changes:
            raise ValueError("Select at least one player access change.")
        result = tuple(item for item in self.changes if isinstance(item, kind))
        if len(result) != len(self.changes):
            raise ValueError("Player access changes do not match this game.")
        return result

    @model_validator(mode="after")
    def unique_changes(self) -> Self:
        if len({(change.player_id, change.role) for change in self.changes}) != len(self.changes):
            raise ValueError("Duplicate player access change.")
        names: dict[str, str] = {}
        for change in self.changes:
            name = change.name.casefold()
            if names.setdefault(change.player_id, name) != name:
                raise ValueError("Use one username per player.")
        return self


class PlayerDisconnect(_Contract):
    name: str
    reason: str
    player_id: str | None = Field(default=None, exclude_if=is_none)


@dataclass(frozen=True, slots=True)
class PlayerAccessResult:
    disconnects: tuple[PlayerDisconnect, ...] = ()
    failure: str | None = None
    unverified_bans: tuple[str, ...] = ()


class SevenDaysAccessOptions(_Contract):
    other_whitelist_entries: int = Field(ge=0)
    unverified_bans: tuple[str, ...] = ()
    max_minutes: int = MAX_BAN_MINUTES
    max_level: int = MAX_ADMIN_LEVEL
    id_pattern: str = SEVEN_DAYS_ID


class PlayerAccessField(StructuredFieldBase):
    renderer: Literal["player-access"] = "player-access"
    value: PlayerAccessEdit
    players: tuple[AccessPlayer | SevenDaysAccessPlayer, ...]
    sevendays: SevenDaysAccessOptions | None = Field(default=None, exclude_if=is_none)
    read_only_reason: str | None = None
    name_pattern: str = MINECRAFT_NAME
    reason_limit: int = MAX_BAN_REASON
    disconnects: tuple[PlayerDisconnect, ...] = ()
    failure: str | None = None
