"""Browser identity, deployment metadata, and document response constants."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from deployment_metadata import parse_deployment_revision
from mod_web_theme import BadgeTone

FRONTEND_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"
BROWSER_NO_STORE_HEADERS: Final[Mapping[str, str]] = {"Cache-Control": "no-store"}

type Percent = Annotated[int, Field(ge=0, le=100)]


class BrowserDeployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision: Annotated[str, AfterValidator(parse_deployment_revision)]
    deployed_at: AwareDatetime | None = None
    version: str | None = None


type BrowserUtilityIcon = Literal[
    "cloud_sync", "download", "settings", "network_check", "local_bar", "currency_exchange",
    "schedule", "straighten", "badge", "info", "logout",
]


class BrowserUtilityLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    label: str
    href: str
    icon: BrowserUtilityIcon | None = None
    new_tab: bool = False


class BrowserIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    user_id: str
    display_name: str
    is_admin: bool
    discord_name: str | None = None
    display_alias: str | None = None
    avatar_uri: str | None = None
    level_label: str | None = None
    level_tone: BadgeTone = "grey"
    utilities: tuple[BrowserUtilityLink, ...] = ()
    pinned_utilities: tuple[BrowserUtilityLink, ...] = ()
    pinned_utilities_icon_only: bool = False
    tooltip_above_on_touch_device: bool = True
    css_variables: dict[str, str] = {}


