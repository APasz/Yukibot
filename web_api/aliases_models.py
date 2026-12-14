"""Typed browser contracts for the identity and aliases editor."""

from typing import Annotated, Literal

from hikari.snowflakes import Snowflake
from pydantic import BaseModel, ConfigDict, Field

from .browser import BrowserDeployment, BrowserIdentity

type AliasUserId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$")]
type AliasRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def alias_user_id(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise ValueError("Discord user ID must contain ASCII digits only.")
    if not 0 < int(value) <= int(Snowflake.max()):
        raise ValueError("Discord user ID must be a valid positive snowflake.")
    return int(value)


class AliasModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class AliasValues(AliasModel):
    display_name: str
    general_aliases: list[str]
    app_aliases: dict[str, str]
    steam_id: str
    minecraft_uuid: str


class AliasUserOption(AliasModel):
    user_id: str
    label: str


class AliasProfile(AliasModel):
    user_id: str
    label: str
    is_manual: bool
    values: AliasValues
    revision: AliasRevision | None


class AliasScope(AliasModel):
    key: str
    label: str


class AliasConfiguration(AliasModel):
    identity: BrowserIdentity
    deployment: BrowserDeployment | None = None
    can_manage_users: bool
    scopes: list[AliasScope]
    users: list[AliasUserOption]


class AliasSaveRequest(AliasModel):
    values: AliasValues
    expected_revision: AliasRevision | None
    create_manual: bool = False
    manual_display_name: str = ""


class AliasSaveResult(AliasModel):
    profile: AliasProfile
    changed: bool
    sync_state: Literal["synced", "pending"]
    message: str
