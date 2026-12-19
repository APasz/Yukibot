"""Browser-safe node monitoring projections and validated editor commands."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from discord_activity import DiscordActivityField
from node_api.operations import NodeOperationState
from node_api.route_contracts import DiscordServiceState
from node_api.system import (
    NodeRestartScheduleEntry,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemDiskSummary,
    NodeSystemSample,
    NodeThresholds,
)
from restart_targets import (
    MAX_RESTART_INTERVAL_MINUTES,
    MIN_RESTART_INTERVAL_MINUTES,
    RestartTarget,
)

from .browser_contracts import BrowserIdentity
from .home_models import HomeAvailability, HomePoints


class MonitorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MonitorHardware(MonitorModel):
    cores: tuple[int, ...]
    disks: tuple[NodeSystemDiskSummary, ...]
    ram_used_bytes: int | None
    ram_total_bytes: int | None
    storage_free_bytes: int | None
    storage_total_bytes: int | None
    system_uptime: str | None
    bot_uptime: str | None
    cpu_points: HomePoints | None
    ram_points: HomePoints | None
    blocked: tuple[str, ...]
    scopes: dict[str, bool]
    portal_latency_ms: int | None
    discord_latency_ms: int | None
    discord_state: DiscordServiceState | None
    high_latency: bool
    thresholds: NodeThresholds | None


class MonitorSnapshot(MonitorModel):
    availability: HomeAvailability
    sample: NodeSystemSample | None
    hardware: MonitorHardware | None
    version: str | None
    revision: str | None
    commit_url: str | None
    deployed_at: int | None


class MonitorConfig(MonitorModel):
    identity: BrowserIdentity
    use_24_hour_time: bool
    name: str
    label: str
    avatar: str | None
    color: str | None
    portal: bool
    operator: bool
    root: bool
    snapshot: MonitorSnapshot
    heartbeat_seconds: float
    probe_url: str | None
    probe_interval_ms: int
    probe_timeout_ms: int
    default_thresholds: NodeThresholds
    activity_text_limit: int


class MonitorAction(MonitorModel):
    action: NodeSystemAction
    auto_restart_running_apps: StrictBool
    silent: StrictBool


class RestartPlan(MonitorModel):
    interval_minutes: StrictInt = Field(
        ge=MIN_RESTART_INTERVAL_MINUTES, le=MAX_RESTART_INTERVAL_MINUTES
    )
    weekday: StrictInt = Field(ge=0, le=6)
    time: str = Field(pattern=r"^\d\d:\d\d$")
    timezone: str = Field(min_length=1, max_length=100)


class ScheduleChange(MonitorModel):
    target: RestartTarget
    action: Literal["save", "skip", "disable"]
    plan: RestartPlan | None = None

    @model_validator(mode="after")
    def validate_plan(self) -> "ScheduleChange":
        if (self.action == "save") != (self.plan is not None):
            raise ValueError("Only saving a schedule requires a restart plan.")
        return self


class MonitorRestarts(MonitorModel):
    state: NodeRestartState
    schedules: tuple[NodeRestartScheduleEntry, ...]
    timezones: dict[str, str]
    min_minutes: int
    max_minutes: int


class MonitorOperation(MonitorModel):
    node: str
    operation_id: str
    kind: str
    app: str | None
    subject: str
    state: NodeOperationState
    active: bool
    summary: str
    phase: str | None
    percent: float | None
    created: int
    started: int | None
    finished: int | None
    revision: int
    cancellable: bool


class OperationSource(MonitorModel):
    name: str
    label: str
    availability: HomeAvailability
    received: bool


class MonitorOperations(MonitorModel):
    sources: tuple[OperationSource, ...]
    rows: tuple[MonitorOperation, ...]


class OperationDetail(MonitorModel):
    operation: MonitorOperation
    detail: str | None
    lines: tuple[str, ...]
    requested_by: str | None
    result: str | None


class MonitorLog(MonitorModel):
    path: str
    category: str
    session: int
    size: int
    modified: int


class CapacityEdit(MonitorModel):
    section: Literal["capacity"]
    cpu_points_total: StrictInt
    cpu_points_reserved: StrictInt
    ram_points_total: StrictInt
    ram_points_reserved: StrictInt


class ThresholdEdit(MonitorModel):
    section: Literal["thresholds"]
    values: NodeThresholds


class FontEdit(MonitorModel):
    section: Literal["fonts"]
    urls: str


class InstallEdit(MonitorModel):
    section: Literal["installs"]
    enabled: StrictBool
    scopes: tuple[str, ...]


class DiskChoice(MonitorModel):
    mount: str
    label: str
    activity: StrictBool


class DiskEdit(MonitorModel):
    section: Literal["disks"]
    primary: str | None
    secondary: str | None
    disks: tuple[DiskChoice, ...]


class DiscordEdit(MonitorModel):
    section: Literal["discord"]
    fallback_text: str
    prefix: str
    separator: str
    suffix: str
    refresh_interval_seconds: StrictInt
    units_per_app: StrictInt
    alt_text_percentage: StrictInt
    fields: tuple[DiscordActivityField, ...]


type MonitorEdit = Annotated[
    CapacityEdit | ThresholdEdit | FontEdit | InstallEdit | DiskEdit | DiscordEdit,
    Field(discriminator="section"),
]
type MonitorSection = Literal[
    "capacity", "thresholds", "fonts", "installs", "disks", "discord"
]


class MonitorEditor(MonitorModel):
    draft: MonitorEdit
    choices: dict[str, str] = Field(default_factory=dict)
