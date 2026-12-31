"""Player Access wire types shared by the Settings editor and game adapter."""

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from apps._structured_settings import StructuredFieldBase

MINECRAFT_NAME = r"[A-Za-z0-9_]{1,16}"
PLAYER_ACCESS_KEY = "player-access"
MAX_BAN_REASON = 160
type PlayerName = Annotated[str, Field(pattern=f"^{MINECRAFT_NAME}$")]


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


class PlayerBan(_Contract):
    reason: str | None = None
    source: str | None = None
    created: str | None = None
    expires: str | None = None


class AccessPlayer(PlayerProfile):
    discord_name: str | None = None
    avatar: str
    whitelisted: bool = False
    ban: PlayerBan | None = None
    operator_level: int | None = None


class PlayerChange(PlayerProfile):
    role: PlayerRole
    enabled: StrictBool
    reason: str = Field(default="", max_length=MAX_BAN_REASON, pattern=r"^[^@\p{Cc}]*$")

    @model_validator(mode="after")
    def check_reason(self) -> Self:
        if self.reason and (self.role != PlayerRole.BAN or not self.enabled):
            raise ValueError("Only a new ban can include a reason.")
        return self


class PlayerAccessEdit(_Contract):
    revision: str
    changes: tuple[PlayerChange, ...] = ()
    confirmed: tuple[PlayerName, ...] = ()

    @model_validator(mode="after")
    def unique_changes(self) -> Self:
        if len({(change.uuid, change.role) for change in self.changes}) != len(self.changes):
            raise ValueError("Duplicate player access change.")
        names: dict[UUID, str] = {}
        for change in self.changes:
            name = change.name.casefold()
            if names.setdefault(change.uuid, name) != name:
                raise ValueError("Use one username per player.")
        return self


class PlayerDisconnect(PlayerLookup):
    reason: str


class PlayerAccessField(StructuredFieldBase):
    renderer: Literal["player-access"] = "player-access"
    value: PlayerAccessEdit
    players: tuple[AccessPlayer, ...]
    read_only_reason: str | None = None
    name_pattern: str = MINECRAFT_NAME
    reason_limit: int = MAX_BAN_REASON
    disconnects: tuple[PlayerDisconnect, ...] = ()
    failure: str | None = None
