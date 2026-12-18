"""Shared content and bootstrap contracts for browser error pages."""

from dataclasses import dataclass, field

from mod_web_theme import BadgeTone
from .browser_contracts import BrowserDeployment, BrowserIdentity


@dataclass(frozen=True, slots=True)
class StatusPageLink:
    label: str
    url: str
    new_tab: bool = field(default=False, kw_only=True)


@dataclass(frozen=True, slots=True)
class StatusPageConfiguration:
    title: str
    support_text: str
    badge_text: str
    badge_tone: BadgeTone
    icon_markup: str | None = None
    detail_text: str | None = None
    detail_label: str | None = None
    context_label: str | None = None
    actions: tuple[StatusPageLink, ...] = ()
    retry_url: str | None = None
    recovery_url: str | None = None


@dataclass(frozen=True, slots=True)
class StatusPageDocument:
    page: StatusPageConfiguration
    identity: BrowserIdentity | None = None
    deployment: BrowserDeployment | None = None
    preview_href: str | None = None


@dataclass(frozen=True, slots=True)
class StatusRecoveryState:
    ready: bool


class StatusPageError(Exception):
    """Carry a page failure through legacy page builders to the HTTP renderer."""

    def __init__(
        self,
        page: StatusPageConfiguration,
        *,
        status_code: int,
        recovery_node: str | None = None,
        recovery_app: str | None = None,
    ) -> None:
        if not 400 <= status_code < 600:
            raise ValueError("A page failure must use a 4xx or 5xx HTTP status.")
        if recovery_app is not None and recovery_node is None:
            raise ValueError("App recovery requires a node.")
        super().__init__(page.title)
        self.page = page
        self.status_code = status_code
        self.recovery_node = recovery_node
        self.recovery_app = recovery_app
