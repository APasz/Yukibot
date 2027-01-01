"""Presentation contracts for an app's Svelte workspace."""

from enum import StrEnum
from operator import is_none, not_
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apps._artwork import BannerImage, IconImage
from apps._console_hints import ConsoleHints
from apps._install_types import AppInstallProfile, MinecraftLoader
from apps._names import NameGroups
from apps._property_models import AppPropertyValues
from apps._setting_metadata import SettingHints, SettingSourceLabel
from apps._setting_models import NodeSettingChoice, NodeSettingForcedState, SettingCondition, StructuredSettings
from apps._update_models import UpdateProgress
from apps._sandbox_models import SevenDaysSandboxOptionsSnapshot
from web_api.theme import BadgeTone
from user_preferences import AppSettingsPageSize, HiddenValueStyle, RecipeGridSettings, WorkspaceMode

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


type PowerAction = Literal["start", "stop"]
type WorkspaceAction = Literal[PowerAction, "kill"]


class WorkspaceControl(WorkspaceModel):
    label: str
    disabled: bool


class PowerControl(WorkspaceControl):
    action: PowerAction | None


class KillControl(WorkspaceControl):
    action: Literal["kill"]


type AppState = Literal["running", "starting", "stopping", "stopped", "disabled", "crashed"]


class WorkspaceRuntime(WorkspaceModel):
    icon: IconImage | None = None
    banner: BannerImage | None = None
    state: AppState | None
    stale: bool = Field(default_factory=bool, exclude_if=not_)
    status: str
    enabled: bool | None
    running: bool | None
    player_count: int | None
    tone: BadgeTone
    version: str | None
    version_source: str | None
    minecraft_loader: MinecraftLoader | None = Field(default=None, exclude_if=is_none)
    console_ready: bool
    players: tuple[str, ...]
    relay: WorkspaceRelay | None
    activity: tuple[WorkspaceActivity, ...]
    start_stop: PowerControl | None
    kill: KillControl | None


class WorkspaceSection(StrEnum):
    GENERATION = "generation"
    MODS = "mods"
    SAVES = "saves"
    BLUEPRINTS = "blueprints"
    CONFIGS = "configs"
    CONSOLE = "console"
    MAP = "map"
    SANDBOX = "sandbox"
    NAMES = "names"
    RECIPES = "recipes"
    CHAT = "chat"
    SETTINGS = "settings"


class WorkspaceTab(WorkspaceModel):
    id: WorkspaceSection
    label: str
    featured: bool = False


class WorkspaceShell(WorkspaceModel):
    identity: BrowserIdentity
    mode: WorkspaceMode
    app_settings_page_size: AppSettingsPageSize
    hidden_value_style: HiddenValueStyle
    recipe_grid: RecipeGridSettings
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
    app_name: str
    properties: bool
    player_access: bool = False
    artwork: bool
    updates: bool
    logs: bool
    chat_url: str | None
    cpu: WorkspacePoints | None
    ram: WorkspacePoints | None
    heartbeat_seconds: float


class WorkspaceSnapshot(WorkspaceModel):
    runtime: WorkspaceRuntime
    node_down: bool
    update: UpdateProgress | None = None


class AppSetting(WorkspaceModel):
    """Only the fields needed for editing. Revealing a hidden value requires a separate request."""

    key: str
    label: str
    description: str | None
    group_id: str | None
    group_label: str | None
    source_label: SettingSourceLabel | None = Field(default=None, exclude_if=is_none)
    type_name: Literal["str", "bool", "int", "float", "tuple"]
    paragraph: bool
    input_unit: str | None
    min_value: str | None
    max_value: str | None
    max_length: int | None
    hints: SettingHints
    uses_slider: bool
    choices: tuple[NodeSettingChoice, ...]
    strict_choice: bool
    allows_text_input: bool
    allows_blank_input: bool
    recent_inputs: tuple[str, ...]
    forced_states: tuple[NodeSettingForcedState, ...]
    swap_group: str | None = None
    default_text: str
    default_input_value: str | None = Field(default=None, exclude_if=is_none)
    current_input_value: str
    loaded_input_value: str | None = Field(default=None, exclude_if=is_none)
    has_pending_value: bool
    permission_level: str
    can_edit: bool
    is_sensitive: bool
    value_is_hidden: bool
    can_reveal_hidden_text: bool


class AppSettings(WorkspaceModel):
    revision: str
    settings: tuple[AppSetting, ...]
    structured: StructuredSettings | None
    pending_change_count: int
    can_save: bool
    can_reload: bool
    conditions: tuple[SettingCondition, ...] = ()


class ConsoleChoice(WorkspaceModel):
    label: str
    raw_value: str


class ConsoleParameter(WorkspaceModel):
    label: str
    description: str | None
    max_length: int
    multiline: bool
    allows_text_input: bool
    choices: tuple[ConsoleChoice, ...]
    value_type_name: str


class ConsoleAction(WorkspaceModel):
    key: str
    label: str
    description: str
    power_level_label: str
    requires_running: bool
    can_run: bool
    hints: ConsoleHints
    parameter: ConsoleParameter | None


class ConsoleResult(WorkspaceModel):
    summary: str
    success: bool
    text: str | None
    source_label: str | None


class ConsoleConfiguration(WorkspaceModel):
    user_id: str
    actions: tuple[ConsoleAction, ...]
    max_lines: int
    heartbeat_seconds: float


class ConsoleCommand(WorkspaceModel):
    value: str | None = None
    action_key: str = Field(min_length=1)


class WorkspaceNames(WorkspaceModel):
    groups: NameGroups
    can_read: bool
    can_write: bool
    download_filename: str | None


class WorkspaceSandbox(WorkspaceModel):
    snapshot: SevenDaysSandboxOptionsSnapshot | None
    load_error: str | None
    refresh: ConsoleCommand | None


class ConsoleConnection(StrEnum):
    CONNECTING = "Connecting"
    LIVE = "Live"
    RECONNECTING = "Reconnecting"
    DISCONNECTED = "Disconnected"


class ConsoleOutput(WorkspaceModel):
    connection: ConsoleConnection
    append: bool
    truncated: bool
    lines: tuple[str, ...]
    running: bool | None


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
    action: Literal[
        WorkspaceAction, "enable", "disable", "delete", "clear_steam_game_server_login_token"
    ]


class SetToken(WorkspaceModel):
    action: Literal["set_steam_game_server_login_token"]
    token: SecretStr


type PropertyCommand = Annotated[InstanceCommand | SetToken, Field(discriminator="action")]


class PropertyResult(WorkspaceModel):
    message: str
