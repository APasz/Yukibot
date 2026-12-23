"""Presentation contracts for the standalone dashboard overview."""

from enum import Enum
from typing import TYPE_CHECKING, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel

from apps._install_types import AppInstallProfile

from .browser_contracts import BrowserIdentity, Percent

if TYPE_CHECKING:
    from apps._updater import AppUpdateStatus

HOME_HEARTBEAT_SECONDS = 15.0


class HomeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


type HomeAppState = Literal[
    "running", "starting", "stopping", "stopped", "disabled", "crashed"
]


class HomeAvailability(Enum):
    CONNECTING = "connecting"
    ONLINE = "online"
    OFFLINE = "offline"


class HomeCapability(HomeModel):
    id: str
    label: str
    href: str
    popout_href: str | None = None
    feature_order: int | None = Field(default=None, ge=0)


class UpdateProgress(HomeModel):
    label: str
    percent: float | None = Field(ge=0, le=100)

    @classmethod
    def current(cls, status: AppUpdateStatus | None) -> "UpdateProgress | None":
        if status is None or not status.running:
            return None
        label = status.operation_kind.display_label if status.operation_kind else "Update"
        return cls(label=label, percent=status.progress_percent)


class HomeApp(HomeModel):
    update: UpdateProgress | None = None
    name: str
    title: str
    href: str
    color: str | None
    state: HomeAppState
    state_label: str
    fault: str | None = None
    scope: str | None = None
    scope_label: str | None = None
    install_profile: AppInstallProfile = AppInstallProfile.STANDARD
    player_count: int | None = Field(default=None, ge=0)
    player_capacity: int | None = None
    player_label: str | None = None
    players: tuple[str, ...]
    capabilities: tuple[HomeCapability, ...]
    api_links: tuple[HomeCapability, ...]


class HomePoints(HomeModel):
    available: int
    capacity: int = Field(gt=0)


class HomeMetrics(HomeModel):
    cpu_percent: Percent | None
    ram_percent: Percent | None
    storage_percent: Percent | None


class HomeUsage(RootModel[dict[str, HomeMetrics]]):
    """Small, independently replaceable set of readings keyed by node name."""


class HomeNode(HomeModel):
    name: str
    label: str
    href: str
    avatar_href: str | None = None
    color_hex: str | None = None
    is_portal: bool = False
    availability: HomeAvailability
    updated_at: AwareDatetime | None = None
    probe_url: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    discord_latency_ms: int | None = Field(default=None, ge=0)
    high_latency: bool = False
    degraded_since: AwareDatetime | None = None
    system_uptime: str | None = None
    bot_uptime: str | None = None
    cpu_points: HomePoints | None = None
    ram_points: HomePoints | None = None
    apps: tuple[HomeApp, ...]


class HomeSnapshot(HomeModel):
    nodes: tuple[HomeNode, ...]
    usage: HomeUsage = Field(default_factory=lambda: HomeUsage({}))


class HomeConfiguration(HomeModel):
    identity: BrowserIdentity
    snapshot: HomeSnapshot
    heartbeat_seconds: float = Field(default=HOME_HEARTBEAT_SECONDS, gt=0)
    probe_interval_ms: int = Field(gt=0)
    probe_timeout_ms: int = Field(gt=0)
