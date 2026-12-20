"""Presentation contracts for an app's Svelte workspace."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apps._install_types import AppInstallProfile
from apps._property_models import AppPropertyValues
from mod_web_theme import BadgeTone
from user_preferences import WorkspaceMode

from .browser_contracts import BrowserIdentity


class WorkspaceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkspaceClock(WorkspaceModel):
    day: int
    hour: int


class WorkspaceActivity(WorkspaceModel):
    id: str
    label: str
    value: str | WorkspaceClock
    detail: str | None = None
    urgent: bool = False


class WorkspacePoints(WorkspaceModel):
    running: int = Field(ge=0)
    startup: int = Field(ge=0)


class WorkspaceRelay(WorkspaceModel):
    label: str
    inbound: bool
    outbound: bool


class WorkspaceAction(StrEnum):
    START_STOP = "start_stop"
    KILL = "kill"


class WorkspaceControl(WorkspaceModel):
    action: WorkspaceAction
    label: str
    disabled: bool
    tone: Literal["primary", "danger"]


class WorkspaceRuntime(WorkspaceModel):
    status: str
    enabled: bool | None
    running: bool | None
    player_count: int | None
    tone: BadgeTone
    version: str | None
    version_source: str | None
    cpu: WorkspacePoints | None
    ram: WorkspacePoints | None
    relay: WorkspaceRelay | None
    activity: tuple[WorkspaceActivity, ...]
    start_stop: WorkspaceControl | None
    kill: WorkspaceControl | None


class WorkspaceTab(WorkspaceModel):
    id: str
    label: str


class WorkspaceShell(WorkspaceModel):
    identity: BrowserIdentity
    mode: WorkspaceMode
    title: str
    scope: str
    game: str
    install_profile: AppInstallProfile
    node: str
    node_color: str | None
    color: str | None
    title_style: str | None
    address: str | None
    direct_address: str | None
    tabs: tuple[WorkspaceTab, ...]
    active_tab: str | None
    app_name: str
    properties: bool
    open_properties: bool
    runtime: WorkspaceRuntime


class SteamTokenStatus(WorkspaceModel):
    configured: bool
    game_app_id: int
    can_edit: bool
    management_url: str


class PropertyEdit(WorkspaceModel):
    values: AppPropertyValues
    revision: str


class PropertySnapshot(PropertyEdit):
    title_style: str | None


class PropertyConfiguration(PropertySnapshot):
    fonts: dict[str, str]
    name_limit: int
    providers: dict[str, str]
    progress_label: str | None
    advancement_label: str | None
    token: SteamTokenStatus | None
    enabled: bool
    running: bool
    can_delete: bool
    can_migrate: bool | None
    node_url: str


class InstanceCommand(WorkspaceModel):
    action: Literal["enable", "disable", "delete", "clear_steam_game_server_login_token"]


class SetToken(WorkspaceModel):
    action: Literal["set_steam_game_server_login_token"]
    token: SecretStr


type PropertyCommand = Annotated[InstanceCommand | SetToken, Field(discriminator="action")]


class PropertyResult(WorkspaceModel):
    message: str
