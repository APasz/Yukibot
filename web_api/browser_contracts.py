"""Browser identity, deployment metadata, and document response constants."""

from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from deployment_metadata import parse_deployment_revision
from web_api.theme import BadgeTone
from user_preferences import ModWebChatSettings, ModWebUserPlateAction, PowerButtonSettings

NODE_PROXY_BASE = "/api/node-proxy"
PORTAL_CONNECTION_REPORT_PATH = "/mod-web/connection-report"
MAP_ERROR_REPORT_PATH = "/mod-web/client-errors/map"
FRONTEND_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"

type Percent = Annotated[int, Field(ge=0, le=100)]


class BrowserDeployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision: Annotated[str, AfterValidator(parse_deployment_revision)]
    deployed_at: AwareDatetime | None = None
    version: str | None = None


type BrowserUtilityIcon = Literal[
    "cloud_sync", "download", "settings", "network_check", "local_bar", "currency_exchange",
    "schedule", "straighten", "badge", "info", "github", "logout", "terminal",
]


BrowserUtilityDialog = Literal[
    ModWebUserPlateAction.STANDARD_DRINKS,
    ModWebUserPlateAction.CURRENCY,
    ModWebUserPlateAction.DISCORD_TIME,
    ModWebUserPlateAction.UNIT_CONVERTER,
]
BROWSER_UTILITY_DIALOGS: tuple[BrowserUtilityDialog, ...] = get_args(BrowserUtilityDialog)


class BrowserUtilityLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    label: str
    href: str
    icon: BrowserUtilityIcon | None = None
    new_tab: bool = False
    dialog: BrowserUtilityDialog | None = None


class BrowserPinnedUtility(BrowserUtilityLink):
    icon_only: bool


class BrowserIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    user_id: str
    display_name: str
    is_admin: bool
    discord_name: str | None = None
    display_alias: str | None = None
    avatar_uri: str | None = None
    avatar_link: BrowserUtilityLink | None = None
    level_label: str | None = None
    level_tone: BadgeTone = "grey"
    utilities: tuple[BrowserUtilityLink, ...] = ()
    pinned_utilities: tuple[BrowserPinnedUtility, ...] = ()
    tooltip_above_on_touch_device: bool = True
    power_buttons: PowerButtonSettings = PowerButtonSettings()
    date_time: ModWebChatSettings = ModWebChatSettings()
    css_variables: dict[str, str] = {}
