"""Presentation contracts for an app's Svelte workspace."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from apps._install_types import AppInstallProfile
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
    PROPERTIES = "properties"


class WorkspaceControl(WorkspaceModel):
    action: WorkspaceAction
    label: str
    disabled: bool
    tone: Literal["primary", "danger"]


class WorkspaceRuntime(WorkspaceModel):
    status: str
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
    properties: bool
    runtime: WorkspaceRuntime
