"""Presentation contracts for the standalone dashboard overview."""

from enum import Enum
from operator import is_none
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel

from _json_data import MAX_SAFE_INTEGER
from apps._artwork import IconImage
from apps._install_types import AppInstallProfile, MinecraftLoader
from apps._update_models import UpdateProgress as UpdateProgress
from node_api.route_contracts import (
    NODE_LATENCY_TIMEOUT_SECONDS,
    NODE_LATENCY_WARMUP,
    PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
)

from .browser_contracts import BrowserIdentity, Percent
from .workspace_shell import AppState, PowerControl, WorkspaceTab

HOME_HEARTBEAT_SECONDS = 15.0
type HomeRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
LatencyMs = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER)]


class HomeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class HomeAvailability(Enum):
    CONNECTING = "connecting"
    ONLINE = "online"
    OFFLINE = "offline"


class HomeCapability(WorkspaceTab):
    model_config = ConfigDict(strict=True)

    href: str
    popout_href: str | None = None


class HomeApp(HomeModel):
    icon: IconImage | None = None
    update: UpdateProgress | None = None
    name: str
    title: str
    href: str
    color: str | None
    state: AppState
    state_label: str
    start_stop: PowerControl | None
    fault: str | None = None
    scope: str | None = None
    scope_label: str | None = None
    install_profile: AppInstallProfile = AppInstallProfile.STANDARD
    minecraft_loader: MinecraftLoader | None = Field(default=None, exclude_if=is_none)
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
    latency_ms: LatencyMs | None = None
    discord_latency_ms: LatencyMs | None = None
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


class DashboardConfiguration(HomeModel):
    """Shared connection settings for Home and Monitoring."""

    model_config = ConfigDict(validate_default=True, json_schema_serialization_defaults_required=True)

    identity: BrowserIdentity
    heartbeat_seconds: float = Field(default=HOME_HEARTBEAT_SECONDS, gt=0)
    probe_interval_ms: int = Field(default=round(PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS * 1000), gt=0)
    probe_timeout_ms: int = Field(default=round(NODE_LATENCY_TIMEOUT_SECONDS * 1000), gt=0)
    probe_warmup: bool = NODE_LATENCY_WARMUP


class HomeConfiguration(DashboardConfiguration):
    snapshot: HomeSnapshot
    snapshot_revision: HomeRevision
    configuration_revision: HomeRevision
