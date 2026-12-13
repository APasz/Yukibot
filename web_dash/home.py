from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import identity

from node_api.route_contracts import DiscordServiceState

from . import avatars as mod_web_avatars
from .constants import (
    _APP_SECTION_QUERY_PARAM,
    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    _MOD_WEB_REPOSITORY_URL,
    _SAME_ORIGIN_NODE_PROXY_BASE,
    _TITLE_STATS_REFRESH_INTERVAL_SECONDS,
    log,
)
from .links import mod_web_node_system_path
from .live_updates import CoalescedUiUpdate, SYSTEM_HISTORY_JAVASCRIPT
from .nicegui_protocols import ModWebUi, _value_as_bool, _value_as_object, _value_as_text
from .remote_node_monitor import RemoteNodeAvailability, RemoteNodeMonitorSnapshot
from .runtime_imports import (
    MAX_RESTART_INTERVAL_MINUTES,
    MIN_RESTART_INTERVAL_MINUTES,
    AbstractEventLoop,
    AppUpdateInfo,
    AppUpdateStatus,
    Awaitable,
    BadgeTone,
    Button,
    Callable,
    Card,
    Checkbox,
    Enum,
    Html,
    Input,
    Label,
    MaintenanceService,
    ModWebUser,
    NodeAppEntry,
    NodeAppInstallerSettingsState,
    NodeAppRuntimeSummary,
    NodeAppTransitionState,
    NodeDiskManagementState,
    NodeRestartScheduleEntry,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeStateStreamEvent,
    NodeSystemAction,
    NodeSystemCapabilities,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogEntry,
    NodeSystemLogTail,
    NodeSystemSample,
    NodeSystemSummary,
    Power_Level,
    Request,
    RestartTarget,
    Select,
    Timer,
    Tooltip,
    Utilities,
    app_scope_from_name,
    asyncio,
    cast,
    config,
    dataclass,
    escape,
    json,
    mod_web_badge_class,
    quote,
    re,
    replace,
)
from .utils import _format_player_capacity, _format_uptime_seconds

_KEEP_PAGE_MODEL_VALUE = object()
_CLIENT_TIMEZONE_VALUE = "client"
_RESTART_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("UTC", "UTC"),
    ("Europe/London", "London"),
    ("Australia/Melbourne", "Melbourne"),
    ("Europe/Helsinki", "Helsinki"),
)
_RESTART_TIMEZONE_OPTIONS: dict[str, str] = {
    _CLIENT_TIMEZONE_VALUE: "Client local time",
    **dict(_RESTART_TIMEZONES),
}
_RESTART_DISPLAY_TIMEZONES: tuple[tuple[str, str], ...] = tuple(
    (label, timezone_name) for timezone_name, label in _RESTART_TIMEZONES
)
_RESTART_STATE_TIMEZONE = _RESTART_TIMEZONES[2][0]
_RESTART_STATE_TIMEZONE_LABEL = dict(_RESTART_TIMEZONES)[_RESTART_STATE_TIMEZONE]
_RESTART_SCHEDULE_FIELD_PROPS = "filled square dense hide-bottom-space color=accent"
_APP_INSTALLER_POLICY_SELECT_PROPS = (
    "filled square dense stack-label hide-bottom-space color=accent options-dark "
    "popup-content-class=mod-setting-menu "
    "options-selected-class=mod-app-installer-policy-option"
)
_SYSTEM_TREND_WINDOW_SECONDS = 10 * 60
_SYSTEM_WARNING_PERCENT = 75
_SYSTEM_CRITICAL_PERCENT = 90
_NODE_SYSTEM_LOG_TAIL_LINES = 200
_MACHINE_LOG_PATH_PATTERN = re.compile(r"^_machine/(?P<log_class>[^/]+?)(?:\.(?P<session_index>[1-9][0-9]*))?\.jsonl$")


@dataclass(frozen=True, slots=True)
class _ModWebMachineLogEntry:
    """A structured machine-log file, grouped by its log class and session."""

    log_class: str
    session_index: int
    entry: NodeSystemLogEntry

    @property
    def log_class_label(self) -> str:
        return self.log_class.replace("_", " ").title()

    @property
    def session_label(self) -> str:
        return "Current session" if self.session_index == 0 else f"Previous session · .{self.session_index}"


class _ModWebNodeSystemTab(Enum):
    OVERVIEW = "overview"
    SYSTEM = "system"
    OPERATIONS = "operations"
    PROPERTIES = "properties"
    DISCORD = "discord"
    LOGS = "logs"

    @property
    def label(self) -> str:
        match self:
            case _ModWebNodeSystemTab.OVERVIEW:
                return "Overview"
            case _ModWebNodeSystemTab.SYSTEM:
                return "System"
            case _ModWebNodeSystemTab.OPERATIONS:
                return "Operations"
            case _ModWebNodeSystemTab.PROPERTIES:
                return "Properties"
            case _ModWebNodeSystemTab.DISCORD:
                return "Discord"
            case _ModWebNodeSystemTab.LOGS:
                return "Logs"

    @property
    def icon(self) -> str:
        match self:
            case _ModWebNodeSystemTab.OVERVIEW:
                return "dashboard"
            case _ModWebNodeSystemTab.SYSTEM:
                return "autorenew"
            case _ModWebNodeSystemTab.OPERATIONS:
                return "pending_actions"
            case _ModWebNodeSystemTab.PROPERTIES:
                return "tune"
            case _ModWebNodeSystemTab.DISCORD:
                return "settings"
            case _ModWebNodeSystemTab.LOGS:
                return "article"

    @property
    def required_level(self) -> Power_Level:
        return Power_Level.visitor if self is _ModWebNodeSystemTab.OVERVIEW else Power_Level.sudo


class _RestartWeekday(Enum):
    MONDAY = "monday"
    TUESDAY = "tuesday"
    WEDNESDAY = "wednesday"
    THURSDAY = "thursday"
    FRIDAY = "friday"
    SATURDAY = "saturday"
    SUNDAY = "sunday"


_RESTART_WEEKDAYS: tuple[_RestartWeekday, ...] = tuple(_RestartWeekday)
_RESTART_WEEKDAY_OPTIONS: dict[str, str] = {
    weekday.value: weekday.value.title() for weekday in _RESTART_WEEKDAYS
}


def _restart_interval_parts(interval_minutes: int) -> tuple[int, int, int]:
    days, remaining = divmod(interval_minutes, 24 * 60)
    hours, minutes = divmod(remaining, 60)
    return days, hours, minutes


def _format_restart_hours_input(hours: int, minutes: int) -> str:
    return str(hours) if minutes == 0 else f"{hours}:{minutes:02d}"


def _parse_restart_hours_input(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) not in (1, 2) or any(not part.isdigit() for part in parts):
        raise ValueError("Use hours as H or H:MM.")
    hours = int(parts[0])
    minutes = int(parts[1]) if len(parts) == 2 else 0
    if hours > 23 or minutes > 59:
        raise ValueError("Use 0–23 hours and 0–59 minutes.")
    return hours, minutes


def _restart_interval_from_parts(*, days: int, hours: int, minutes: int) -> int:
    if days < 0 or hours < 0 or minutes < 0 or hours > 23 or minutes > 59:
        raise ValueError("Use 0–23 hours and 0–59 minutes.")
    interval_minutes = days * 24 * 60 + hours * 60 + minutes
    if not MIN_RESTART_INTERVAL_MINUTES <= interval_minutes <= MAX_RESTART_INTERVAL_MINUTES:
        raise ValueError("The interval must be between 1 hour and 1 week.")
    return interval_minutes


def _restart_anchor_timestamp(
    weekday: _RestartWeekday,
    time_value: str,
    timezone_name: str,
    *,
    now_timestamp: int | None = None,
) -> int:
    try:
        local_time = time.fromisoformat(time_value)
    except ValueError as xcp:
        raise ValueError("Choose an anchor time.") from xcp
    if local_time.tzinfo is not None or local_time.second != 0 or local_time.microsecond != 0:
        raise ValueError("The anchor time must use local hours and minutes.")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as xcp:
        raise ValueError("The selected timezone is unavailable.") from xcp
    local_now = (
        datetime.now(timezone)
        if now_timestamp is None
        else datetime.fromtimestamp(now_timestamp, timezone)
    )
    days_ahead = (_RESTART_WEEKDAYS.index(weekday) - local_now.weekday()) % len(_RESTART_WEEKDAYS)
    local_date = (local_now + timedelta(days=days_ahead)).date()
    local_datetime = datetime.combine(local_date, local_time)
    if local_datetime <= local_now.replace(tzinfo=None):
        local_datetime += timedelta(days=len(_RESTART_WEEKDAYS))
    earlier = local_datetime.replace(tzinfo=timezone, fold=0)
    later = local_datetime.replace(tzinfo=timezone, fold=1)
    round_trip = earlier.astimezone(ZoneInfo("UTC")).astimezone(timezone).replace(tzinfo=None)
    if round_trip != local_datetime:
        raise ValueError("That local time does not exist because of daylight saving.")
    if earlier.utcoffset() != later.utcoffset():
        raise ValueError("That local time is ambiguous because of daylight saving. Choose another time or UTC.")
    return int(earlier.timestamp())


def _format_restart_timestamp(timestamp: int, timezone_name: str) -> str:
    scheduled_at = datetime.fromtimestamp(timestamp, ZoneInfo(timezone_name))
    return scheduled_at.strftime("%a, %d %b %Y · %H:%M %Z")


def _format_restart_state_line(label: str, timestamp: int, restart_kind: str, timezone_name: str) -> str:
    return f"{label}: {_format_restart_timestamp(timestamp, timezone_name)} [{restart_kind}]"


_RESTART_STATE_LINE_CLASSES = "mod-subtitle text-xs"


from .service_base import ModWebServiceSupport
from .types import (
    ModWebAppLink,
    ModWebAppTabDefinition,
    ModWebBasePageModel,
    ModWebHomeNodeSummary,
    ModWebNodeAppSection,
    ModWebNodeLink,
    ModWebNodeStatus,
    ModWebNodeSystemTabLoadResult,
    ModWebTitleStat,
    _ModWebAppCardBadgeSpec,
    _ModWebAppRuntimeState,
    _ModWebBadgeSpec,
    _ModWebLinkSpec,
    _ModWebNodePresenceBadgeSpec,
)
from .ui_helpers import ModWebUiHelpersMixin

if TYPE_CHECKING:
    from nicegui.element import Element
    from nicegui.elements.dialog import Dialog


@dataclass(slots=True)
class _RestartScheduleControls:
    target: RestartTarget
    days_input: Input
    hours_input: Input
    weekday_select: Select
    anchor_time_input: Input
    timezone_select: Select
    status_label: Label
    timezone_labels: dict[str, Label]
    client_time_label: Label
    save_button: Button
    skip_button: Button
    disable_button: Button


@dataclass(frozen=True, slots=True)
class _ModWebHomeMetricSpec:
    label: str
    icon: str
    value: str
    tone: BadgeTone


@dataclass(frozen=True, slots=True)
class _ModWebHomeNodeStatSpec:
    node_name: str
    node_label: str
    node_subtitle: str | None
    status_text: str | None
    status_tone: BadgeTone
    card_tone: BadgeTone
    metrics: tuple[_ModWebHomeMetricSpec, ...]
    running_text: str
    running_tone: BadgeTone
    running_tooltip: str | None = None


@dataclass(frozen=True, slots=True)
class _ModWebHomeMetricBinding:
    icon_element: Element
    value_label: Label


@dataclass(frozen=True, slots=True)
class _ModWebHomeTooltipBinding:
    tooltip: Tooltip
    tooltip_content: Html


@dataclass(frozen=True, slots=True)
class _ModWebHomeNodeStatBindings:
    card: Card
    title_label: Label
    subtitle_label: Label | None
    status_badge: Label
    metric_bindings: tuple[_ModWebHomeMetricBinding, ...]
    running_icon: Element
    running_value_label: Label
    running_tooltip: _ModWebHomeTooltipBinding


class _ModWebSystemChartMetric(Enum):
    CPU = "cpu"
    RAM = "ram"
    STORAGE = "storage"


@dataclass(frozen=True, slots=True)
class _ModWebSystemChartSeries:
    metric: _ModWebSystemChartMetric
    label: str
    color_hex: str


@dataclass(frozen=True, slots=True)
class _ModWebSystemActionSpec:
    action: NodeSystemAction
    title: str
    button_label: str


class _ModWebNodeSettingsFieldKey(Enum):
    CPU_TOTAL = "cpu_points_total"
    RAM_TOTAL = "ram_points_total"
    CPU_RESERVED = "cpu_points_reserved"
    RAM_RESERVED = "ram_points_reserved"


class _ModWebNodeDiskChoice(Enum):
    DEFAULT_PRIMARY = "__default_primary_disk__"
    NO_SECONDARY = "__no_secondary_disk__"


@dataclass(frozen=True, slots=True)
class _ModWebNodeSettingsNumberFieldSpec:
    key: _ModWebNodeSettingsFieldKey
    label: str
    field_label: str


_HOME_APPS_ICON: str = "apps"

_SYSTEM_CHART_SERIES: tuple[_ModWebSystemChartSeries, ...] = (
    _ModWebSystemChartSeries(metric=_ModWebSystemChartMetric.CPU, label="CPU", color_hex="#a78bfa"),
    _ModWebSystemChartSeries(metric=_ModWebSystemChartMetric.RAM, label="RAM", color_hex="#38bdf8"),
    _ModWebSystemChartSeries(metric=_ModWebSystemChartMetric.STORAGE, label="Storage", color_hex="#f59e0b"),
)

_SYSTEM_ACTION_SPECS: tuple[_ModWebSystemActionSpec, ...] = (
    _ModWebSystemActionSpec(
        action=NodeSystemAction.RESTART_PROCESS,
        title="Restart Bot",
        button_label="Restart Bot",
    ),
    _ModWebSystemActionSpec(
        action=NodeSystemAction.REBOOT_HOST,
        title="Restart System",
        button_label="Restart System",
    ),
)


_NODE_SETTINGS_CAPACITY_FIELD_ROWS: tuple[tuple[_ModWebNodeSettingsNumberFieldSpec, ...], ...] = (
    (
        _ModWebNodeSettingsNumberFieldSpec(
            key=_ModWebNodeSettingsFieldKey.CPU_TOTAL,
            label="CPU Total",
            field_label="CPU points total",
        ),
        _ModWebNodeSettingsNumberFieldSpec(
            key=_ModWebNodeSettingsFieldKey.RAM_TOTAL,
            label="RAM Total",
            field_label="RAM points total",
        ),
    ),
    (
        _ModWebNodeSettingsNumberFieldSpec(
            key=_ModWebNodeSettingsFieldKey.CPU_RESERVED,
            label="CPU Reserved",
            field_label="CPU points reserved",
        ),
        _ModWebNodeSettingsNumberFieldSpec(
            key=_ModWebNodeSettingsFieldKey.RAM_RESERVED,
            label="RAM Reserved",
            field_label="RAM points reserved",
        ),
    ),
)


class ModWebHomeMixin(ModWebServiceSupport):
    def _home_app_card_target(
        self,
        *,
        app: ModWebAppLink,
        user: ModWebUser | None = None,
        show_api_actions: bool,
    ) -> str | None:
        del user
        if app.url:
            return self._app_list_view_url(app.url, show_api_actions=show_api_actions)
        return None

    def _home_section_from_monitor_snapshot(
        self,
        *,
        snapshot: RemoteNodeMonitorSnapshot,
        user: ModWebUser,
        previous_app_links: tuple[ModWebAppLink, ...] = (),
    ) -> ModWebNodeAppSection:
        if snapshot.availability is RemoteNodeAvailability.OFFLINE:
            error = snapshot.last_error or ConnectionError("Remote node state is unavailable.")
            return ModWebNodeAppSection(
                node=snapshot.node,
                app_links=previous_app_links,
                error=self._friendly_remote_node_error_text(error),
            )
        if snapshot.availability is RemoteNodeAvailability.CONNECTING or snapshot.app_entries is None:
            return ModWebNodeAppSection(
                node=snapshot.node,
                app_links=previous_app_links,
                error="Portal is connecting to this node.",
                is_connecting=True,
            )
        app_links = tuple(
            self._app_link_from_entry(entry=entry, user=user, node_name=snapshot.node.node_name)
            for entry in snapshot.app_entries
        )
        return ModWebNodeAppSection(
            node=snapshot.node,
            app_links=self._mark_runtime_changes(previous_apps=previous_app_links, updated_apps=app_links),
        )

    async def _render_home_page(
        self,
        *,
        ui: ModWebUi,
        user: ModWebUser,
        request: Request,
        show_api_actions: bool,
    ) -> None:
        self._apply_theme_for_user(ui=ui, user=user)
        ModWebUiHelpersMixin._render_skip_link(ui=ui)
        sections: tuple[ModWebNodeAppSection, ...] = await self._home_app_sections(user)
        system_summaries_by_node = {
            section.node.node_name: self._remote_node_monitor_snapshot(node=section.node).system_summary
            for section in sections
        }
        home_node_summaries: tuple[ModWebHomeNodeSummary, ...] = await self._home_node_summaries(
            sections=sections,
            user=user,
            system_summaries_by_node=system_summaries_by_node,
        )
        node_order: tuple[str, ...] = tuple[str, ...](section.node.node_name for section in sections)
        sections_by_node: dict[str, ModWebNodeAppSection] = {section.node.node_name: section for section in sections}
        summaries_by_node: dict[str, ModWebHomeNodeSummary] = {
            summary.node.node_name: summary for summary in home_node_summaries
        }
        can_view_node_system: bool = self._user_has_level(user, Power_Level.visitor)
        portal_node = self._portal_node_link()
        portal_system_url = (
            mod_web_node_system_path(portal_node.node_name)
            if can_view_node_system and portal_node is not None
            else None
        )

        def _current_sections(*, include_portal: bool) -> tuple[ModWebNodeAppSection, ...]:
            sections_in_order = tuple[ModWebNodeAppSection](sections_by_node[node_name] for node_name in node_order)
            if include_portal:
                return sections_in_order
            return tuple(section for section in sections_in_order if not self._node_is_portal(section.node))

        def _current_summaries(*, include_portal: bool) -> tuple[ModWebHomeNodeSummary, ...]:
            summaries_in_order = tuple[ModWebHomeNodeSummary](
                summaries_by_node[node_name] for node_name in node_order if node_name in summaries_by_node
            )
            if include_portal:
                return summaries_in_order
            return tuple(summary for summary in summaries_in_order if not self._node_is_portal(summary.node))

        def _app_links_for_sections(
            current_sections: tuple[ModWebNodeAppSection, ...],
        ) -> tuple[ModWebAppLink, ...]:
            return tuple(
                app
                for section in current_sections
                for app in section.app_links
            )

        with ui.column().classes("w-full gap-6 px-4 py-8 md:px-8"):
            with ui.column().classes("mod-page w-full gap-6").props("id=mod-main-content role=main tabindex=-1"):
                self._render_user_header(
                    ui=ui, user=user, requested_utility=request.query_params.get("utility")
                )
                hero_card: Card
                with (hero_card := ui.card()).classes(f"{self._hero_card_classes()} mod-home-hero"):
                    with ui.element("div").classes("mod-app-node-badge-wrap mod-home-edge-badge-wrap"):

                        @ui.refreshable
                        def _render_home_edge_badges(current_sections: tuple[ModWebNodeAppSection, ...]) -> None:
                            home_node_latency_badges: list[_ModWebNodePresenceBadgeSpec] = []
                            with ui.row().classes("mod-app-node-badge-row mod-home-edge-badge-row"):
                                self._badge_spec(
                                    ui=ui,
                                    badge=self._app_count_badge(
                                        app_count=len(_app_links_for_sections(current_sections))
                                    ),
                                    extra_classes="mod-app-corner-badge mod-home-app-count-badge",
                                )
                                with ui.row().classes("mod-home-node-badge-list"):
                                    for section in current_sections:
                                        badge, badge_text, tooltip = self._render_home_node_status_badge(
                                            ui=ui,
                                            section=section,
                                            on_click=None,
                                            extra_classes="mod-node-status-badge mod-app-corner-badge",
                                        )
                                        badge_spec = self._home_node_latency_badge_spec(
                                            badge_element=badge,
                                            text_element=badge_text,
                                            tooltip_element=tooltip,
                                            section=section,
                                            extra_classes="mod-node-status-badge mod-app-corner-badge",
                                        )
                                        if badge_spec is not None:
                                            home_node_latency_badges.append(badge_spec)
                            self._run_home_node_latency_badges_javascript(
                                ui=ui,
                                badge_specs=tuple(home_node_latency_badges),
                            )

                        _render_home_edge_badges(_current_sections(include_portal=True))
                    with ui.column().classes(f"{self._hero_shell_classes()} mod-home-hero-shell"):
                        with ui.row().classes(f"{self._hero_header_classes()} mod-home-hero-header"):
                            with ui.column().classes("mod-hero-header-main gap-1"):
                                ui.label("Yukibot Dashboard").classes(
                                    f"{self._hero_title_classes()} mod-home-hero-title"
                                )
                        @ui.refreshable
                        def _render_home_capability_badges(
                            current_sections: tuple[ModWebNodeAppSection, ...],
                        ) -> None:
                            app_links: tuple[ModWebAppLink, ...] = _app_links_for_sections(current_sections)
                            unavailable_count: int = sum(
                                section.error is not None and not section.is_connecting for section in current_sections
                            )
                            with ui.row().classes("mod-home-capability-badges"):
                                for capability_badge in self._node_capability_badges(
                                    app_links=app_links,
                                    unavailable_count=unavailable_count,
                                ):
                                    self._badge_spec(
                                        ui=ui,
                                        badge=capability_badge,
                                    )

                        _render_home_capability_badges(_current_sections(include_portal=False))
                        apply_home_node_stats: Callable[[tuple[ModWebHomeNodeSummary, ...]], None] = (
                            self._render_live_home_node_stats(
                                ui=ui,
                                initial_summaries=_current_summaries(include_portal=False),
                                system_page_enabled=can_view_node_system,
                            )
                        )

                if portal_system_url is not None:
                    hero_card.classes(add="mod-home-hero-actionable")
                    ModWebUiHelpersMixin._make_activatable(
                        target=cast("Element", hero_card),
                        role="link",
                        on_activate=lambda _=None, url=portal_system_url: ui.navigate.to(url),
                    )

            @ui.refreshable
            def _render_home_sections(
                current_sections: tuple[ModWebNodeAppSection, ...],
                current_summaries: tuple[ModWebHomeNodeSummary, ...],
            ) -> None:
                self._render_home_page_sections(
                    ui=ui,
                    sections=current_sections,
                    node_summaries=current_summaries,
                    user=user,
                    show_api_actions=show_api_actions,
                )

            _render_home_sections(
                _current_sections(include_portal=False),
                _current_summaries(include_portal=False),
            )

            page_closed = False
            loop: AbstractEventLoop = asyncio.get_running_loop()
            unsubscribes: list[Callable[[], None]] = []

            def _apply_node_update(snapshot: RemoteNodeMonitorSnapshot) -> None:
                if page_closed:
                    return
                node = snapshot.node
                previous_sections: tuple[ModWebNodeAppSection, ...] = _current_sections(include_portal=True)
                previous_section = sections_by_node.get(
                    node.node_name,
                    ModWebNodeAppSection(node=node, app_links=()),
                )
                current_section = self._home_section_from_monitor_snapshot(
                    snapshot=snapshot,
                    user=user,
                    previous_app_links=previous_section.app_links,
                )
                sections_by_node[node.node_name] = current_section
                summaries_by_node[node.node_name] = ModWebHomeNodeSummary(
                    node=node,
                    app_count=len(current_section.app_links),
                    system_summary=None if current_section.error is not None else snapshot.system_summary,
                )
                badge_sections = _current_sections(include_portal=True)
                app_sections = _current_sections(include_portal=False)
                app_summaries = _current_summaries(include_portal=False)
                if not self._sections_equal_for_card_render(previous_sections, badge_sections):
                    _render_home_edge_badges.refresh(badge_sections)
                    _render_home_capability_badges.refresh(app_sections)
                    _render_home_sections.refresh(app_sections, app_summaries)
                apply_home_node_stats(app_summaries)

            def _node_state_callback(node: ModWebNodeLink) -> Callable[[RemoteNodeMonitorSnapshot], None]:
                def _handle_event(snapshot: RemoteNodeMonitorSnapshot) -> None:
                    if snapshot.node.node_name.casefold() != node.node_name.casefold():
                        return
                    loop.call_soon_threadsafe(lambda: _apply_node_update(snapshot))

                return _handle_event

            for section in _current_sections(include_portal=True):
                unsubscribe = self._subscribe_remote_node_monitor(
                    node=section.node,
                    on_update=_node_state_callback(section.node),
                )
                unsubscribes.append(unsubscribe)

            def _cleanup_live_updates() -> None:
                nonlocal page_closed
                page_closed = True
                for unsubscribe in unsubscribes:
                    unsubscribe()

            self._register_client_cleanup(ui=ui, cleanup=_cleanup_live_updates)

    @classmethod
    def _home_node_status_entry(
        cls,
        *,
        system_summary: NodeSystemSummary | None,
        app_count: int,
    ) -> tuple[str | None, BadgeTone]:
        if system_summary is None:
            return ("Unavailable", "red")
        running_count: int = len(system_summary.running_names)
        if app_count <= 0 or running_count <= 0:
            return (None, "black")
        if running_count == 1:
            return ("App Running", "purple")
        return (f"{running_count} Running", "purple")

    @staticmethod
    def _home_node_card_tone(*, system_summary: NodeSystemSummary | None, app_count: int) -> BadgeTone:
        if system_summary is None:
            return "red"
        if app_count <= 0:
            return "grey"
        if system_summary.running_names:
            return "purple"
        return "black"

    def _build_home_node_stat_specs(
        self,
        node_summaries: tuple[ModWebHomeNodeSummary, ...],
    ) -> tuple[_ModWebHomeNodeStatSpec, ...]:
        node_stats: list[_ModWebHomeNodeStatSpec] = []
        for node_summary in node_summaries:
            system_summary: NodeSystemSummary | None = node_summary.system_summary
            node_label = self._home_node_display_label(node_summary.node)
            cpu_value, cpu_tone = self._system_cpu_entry(system_summary)
            ram_value, ram_tone = self._system_ram_percent_entry(system_summary)
            storage_value, storage_tone = self._system_storage_percent_entry(system_summary)
            uptime_value, uptime_tone = self._system_bot_uptime_entry(system_summary)
            running_tooltip: str | None = None
            if system_summary is None:
                running_text = "Unavailable"
                running_tone = "red"
            elif not system_summary.running_names:
                running_text = "Nothin Running"
                running_tone = "grey"
            else:
                running_text = self._running_value(system_summary.running_names)
                running_tone = "purple"
            if system_summary is not None and len(system_summary.running_names) > 2:
                running_tooltip = ", ".join(system_summary.running_names)
            status_text, status_tone = self._home_node_status_entry(
                system_summary=system_summary,
                app_count=node_summary.app_count,
            )
            node_stats.append(
                _ModWebHomeNodeStatSpec(
                    node_name=node_summary.node.node_name,
                    node_label=node_label,
                    node_subtitle=self._home_node_display_subtitle(
                        node=node_summary.node,
                        display_label=node_label,
                    ),
                    status_text=status_text,
                    status_tone=status_tone,
                    card_tone=self._home_node_card_tone(
                        system_summary=system_summary,
                        app_count=node_summary.app_count,
                    ),
                    metrics=(
                        _ModWebHomeMetricSpec(label="CPU", icon="speed", value=cpu_value, tone=cpu_tone),
                        _ModWebHomeMetricSpec(label="RAM", icon="memory", value=ram_value, tone=ram_tone),
                        _ModWebHomeMetricSpec(
                            label="Disk",
                            icon="storage",
                            value=storage_value,
                            tone=storage_tone,
                        ),
                        _ModWebHomeMetricSpec(
                            label="Bot Uptime",
                            icon="smart_toy",
                            value=uptime_value,
                            tone=uptime_tone,
                        ),
                    ),
                    running_text=running_text,
                    running_tone=running_tone,
                    running_tooltip=running_tooltip,
                )
            )
        return tuple[_ModWebHomeNodeStatSpec, ...](node_stats)

    @staticmethod
    def _system_chart_sample_value(
        sample: NodeSystemSample,
        metric: _ModWebSystemChartMetric,
    ) -> int | None:
        match metric:
            case _ModWebSystemChartMetric.CPU:
                return sample.cpu_percent
            case _ModWebSystemChartMetric.RAM:
                return sample.ram_percent
            case _ModWebSystemChartMetric.STORAGE:
                return sample.storage_percent

    @staticmethod
    def _append_node_system_history(
        history: NodeSystemHistory,
        summary: NodeSystemSummary,
    ) -> NodeSystemHistory:
        if summary.captured_at_epoch_seconds is None:
            return history
        sample = NodeSystemSample.from_summary(summary)
        samples = list(history.samples)
        if samples and sample.captured_at_epoch_seconds < samples[-1].captured_at_epoch_seconds:
            samples = []
        if samples:
            if sample.captured_at_epoch_seconds // history.sample_interval_seconds == samples[-1].captured_at_epoch_seconds // history.sample_interval_seconds:
                samples[-1] = sample
            else:
                samples.append(sample)
        else:
            samples.append(sample)
        cutoff = sample.captured_at_epoch_seconds - history.retention_seconds
        retained = tuple(item for item in samples if item.captured_at_epoch_seconds >= cutoff)
        return replace(history, samples=retained)

    @classmethod
    def _node_system_history_svg(
        cls,
        history: NodeSystemHistory,
        *,
        animate: bool = False,
    ) -> str:
        plot_left = 48.0
        plot_top = 20.0
        plot_width = 832.0
        plot_height = 196.0
        samples = history.samples
        end_time = samples[-1].captured_at_epoch_seconds if samples else 0
        start_time = end_time - history.retention_seconds
        time_span = max(1, end_time - start_time)

        def _point(sample: NodeSystemSample, value: int) -> tuple[float, float]:
            x = plot_left + (
                (sample.captured_at_epoch_seconds - start_time) / time_span
            ) * plot_width
            y = plot_top + ((100 - min(100, max(0, value))) / 100) * plot_height
            return x, y

        paths: list[str] = []
        legend: list[str] = []
        for index, series in enumerate(_SYSTEM_CHART_SERIES):
            commands: list[str] = []
            segment_open = False
            for sample in samples:
                value = cls._system_chart_sample_value(sample, series.metric)
                if value is None:
                    segment_open = False
                    continue
                x, y = _point(sample, value)
                commands.append(f"{'L' if segment_open else 'M'} {x:.1f} {y:.1f}")
                segment_open = True
            line_classes = "mod-system-chart-line"
            if animate:
                line_classes = f"{line_classes} mod-system-chart-line-enter"
            paths.append(
                f'<path class="{line_classes}" pathLength="1" data-series="{index + 1}" '
                f'stroke="{series.color_hex}" d="{" ".join(commands)}"/>'
            )
            legend_x = plot_left + index * 122
            legend.append(
                f'<g transform="translate({legend_x:.0f},244)">'
                f'<circle r="4" fill="{series.color_hex}"/>'
                f'<text x="10" y="4">{series.label}</text>'
                "</g>"
            )

        grid_lines: list[str] = []
        empty_label = (
            '<text class="mod-system-chart-empty" x="60" y="120">Collecting telemetry. The first historical sample will appear shortly.</text>'
            if not samples else ""
        )
        for percent in (0, 25, 50, 75, 100):
            y = plot_top + ((100 - percent) / 100) * plot_height
            grid_lines.append(
                f'<line x1="{plot_left:.0f}" y1="{y:.1f}" x2="{plot_left + plot_width:.0f}" y2="{y:.1f}"/>'
                f'<text x="{plot_left - 9:.0f}" y="{y + 4:.1f}" text-anchor="end">{percent}%</text>'
            )
        return (
            '<svg class="mod-system-chart" viewBox="0 0 900 260" role="img" '
            f'data-retention="{history.retention_seconds}" data-sample-interval="{history.sample_interval_seconds}" '
            f'data-plot-left="{plot_left}" data-plot-top="{plot_top}" data-plot-width="{plot_width}" data-plot-height="{plot_height}" '
            'aria-label="CPU, RAM, and storage usage over the last hour">'
            f'{empty_label}'
            f'<g class="mod-system-chart-grid">{"".join(grid_lines)}</g>'
            f'<g>{"".join(paths)}</g>'
            '<g class="mod-system-chart-axis-labels">'
            f'<text x="{plot_left:.0f}" y="232">60m ago</text>'
            f'<text x="{plot_left + plot_width:.0f}" y="232" text-anchor="end">Now</text>'
            "</g>"
            f'<g class="mod-system-chart-legend">{"".join(legend)}</g>'
            "</svg>"
        )

    @staticmethod
    def _node_system_scope_badges(app_entries: tuple[NodeAppEntry, ...]) -> tuple[_ModWebBadgeSpec, ...]:
        scope_running_state: dict[str, bool] = {}
        for entry in app_entries:
            resolved_scope = entry.scope or app_scope_from_name(entry.name)
            if resolved_scope is not None and resolved_scope.strip():
                scope_value = resolved_scope.strip().casefold()
                scope_running_state[scope_value] = scope_running_state.get(scope_value, False) or entry.running
        if not scope_running_state:
            return (_ModWebBadgeSpec(text="No app scopes", tone="grey"),)

        known_scopes = tuple(scope for scope in config.AppScopes if scope.value in scope_running_state)
        known_scope_values = {scope.value for scope in known_scopes}
        badges: list[_ModWebBadgeSpec] = [
            _ModWebBadgeSpec(
                text=scope.display_name,
                tone="purple" if scope_running_state[scope.value] else "grey",
            )
            for scope in known_scopes
        ]
        badges.extend(
            _ModWebBadgeSpec(
                text=scope_value.replace("_", " ").title(),
                tone="purple" if scope_running_state[scope_value] else "grey",
            )
            for scope_value in sorted(scope_running_state.keys() - known_scope_values)
        )
        return tuple(badges)

    @staticmethod
    def _node_system_uptime_badges(system_summary: NodeSystemSummary) -> tuple[_ModWebBadgeSpec, ...]:
        badges: list[_ModWebBadgeSpec] = []
        if system_summary.uptime_seconds is not None:
            badges.append(
                _ModWebBadgeSpec(
                    text=_format_uptime_seconds(system_summary.uptime_seconds),
                    tone="black",
                    icon="dns",
                    tooltip_text="System uptime",
                )
            )
        if system_summary.bot_uptime_seconds is not None:
            badges.append(
                _ModWebBadgeSpec(
                    text=_format_uptime_seconds(system_summary.bot_uptime_seconds),
                    tone="black",
                    icon="smart_toy",
                    tooltip_text="Yukibot uptime",
                )
            )
        return tuple(badges)

    @staticmethod
    def _node_system_deployment_identity_text(system_summary: NodeSystemSummary) -> str | None:
        parts: list[str] = []
        if system_summary.deployment_revision is not None:
            parts.append(system_summary.deployment_revision[:7])
        if system_summary.deployment_version is not None:
            parts.append(system_summary.deployment_version)
        return " | ".join(parts) or None

    @staticmethod
    def _node_system_deployment_badge_text(system_summary: NodeSystemSummary) -> str:
        if system_summary.deployment_revision is not None:
            return system_summary.deployment_revision[:7]
        return system_summary.deployment_version or "Deployment"

    @classmethod
    def _node_system_deployment_tooltip_markup(cls, system_summary: NodeSystemSummary) -> str | None:
        deployment_identity = cls._node_system_deployment_identity_text(system_summary)
        deployed_at_epoch_seconds = system_summary.deployed_at_epoch_seconds
        if deployment_identity is None and deployed_at_epoch_seconds is None:
            return None
        tooltip_lines = [escape(deployment_identity or "Deployment")]
        if deployed_at_epoch_seconds is not None:
            deployed_at = datetime.fromtimestamp(deployed_at_epoch_seconds, ZoneInfo("UTC"))
            fallback_text = deployed_at.strftime("%Y-%m-%d %H:%M UTC")
            tooltip_lines.append(
                "Deployed: "
                f'<time class="mod-system-deployment-time" data-deployed-at-epoch="{deployed_at_epoch_seconds}">'
                f"{escape(fallback_text)}</time>"
            )
        return "<br>".join(tooltip_lines)

    @staticmethod
    def _node_system_deployment_local_time_javascript() -> str:
        return """
            (() => {
                const pad = (value) => String(value).padStart(2, '0');
                const selector = '.mod-system-deployment-time[data-deployed-at-epoch]';
                const localizeDeploymentTime = (element) => {
                    const deployedAtEpoch = Number(element.dataset.deployedAtEpoch);
                    const deployedAt = new Date(deployedAtEpoch * 1000);
                    if (!Number.isFinite(deployedAtEpoch) || Number.isNaN(deployedAt.getTime())) return;
                    element.textContent = `${deployedAt.getFullYear()}-${pad(deployedAt.getMonth() + 1)}-${pad(deployedAt.getDate())} ${pad(deployedAt.getHours())}:${pad(deployedAt.getMinutes())}`;
                };
                const localizeDeploymentTimes = (root) => {
                    if (root instanceof Element && root.matches(selector)) localizeDeploymentTime(root);
                    root.querySelectorAll(selector).forEach(localizeDeploymentTime);
                };
                localizeDeploymentTimes(document);
                if (window.modWebDeploymentTimeObserver || !document.body) return;
                window.modWebDeploymentTimeObserver = new MutationObserver((mutations) => {
                    for (const mutation of mutations) {
                        for (const node of mutation.addedNodes) {
                            if (node instanceof Element) localizeDeploymentTimes(node);
                        }
                    }
                });
                window.modWebDeploymentTimeObserver.observe(document.body, {childList: true, subtree: true});
            })();
        """

    @staticmethod
    def _node_system_deployment_commit_url(system_summary: NodeSystemSummary) -> str | None:
        revision: str | None = system_summary.deployment_revision
        if revision is None:
            return None
        return f"{_MOD_WEB_REPOSITORY_URL}/commit/{quote(revision, safe='')}"

    @classmethod
    def _node_system_operational_badges(
        cls,
        system_summary: NodeSystemSummary,
        *,
        include_resource_points: bool = True,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        system_uptime = _ModWebBadgeSpec(
            text=(
                "Unavailable"
                if system_summary.uptime_seconds is None
                else _format_uptime_seconds(system_summary.uptime_seconds)
            ),
            tone="black" if system_summary.uptime_seconds is not None else "grey",
            icon="dns",
            tooltip_text="System uptime",
        )
        bot_uptime = _ModWebBadgeSpec(
            text=(
                "Unavailable"
                if system_summary.bot_uptime_seconds is None
                else _format_uptime_seconds(system_summary.bot_uptime_seconds)
            ),
            tone="black" if system_summary.bot_uptime_seconds is not None else "grey",
            icon="smart_toy",
            tooltip_text="Yukibot uptime",
        )
        if not include_resource_points:
            return (system_uptime, bot_uptime)
        cpu_points = cls._node_resource_point_badge(
            available_points=system_summary.cpu_points_available,
            capacity_points=system_summary.cpu_points_capacity,
            icon="speed",
            tooltip_text="CPU",
        ) or _ModWebBadgeSpec(text="Unavailable", tone="grey", icon="speed", tooltip_text="CPU")
        ram_points = cls._node_resource_point_badge(
            available_points=system_summary.ram_points_available,
            capacity_points=system_summary.ram_points_capacity,
            icon="memory",
            tooltip_text="RAM",
        ) or _ModWebBadgeSpec(text="Unavailable", tone="grey", icon="memory", tooltip_text="RAM")
        return (system_uptime, bot_uptime, cpu_points, ram_points)

    def _node_system_current_usage_badges(
        self,
        system_summary: NodeSystemSummary,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        cpu_value, cpu_tone = self._system_cpu_entry(system_summary)
        ram_value, ram_tone = self._system_ram_percent_entry(system_summary)
        return (
            _ModWebBadgeSpec(
                text=f"CPU {cpu_value}",
                tone=cpu_tone,
                icon="speed",
                tooltip_text="Overall CPU usage.",
            ),
            _ModWebBadgeSpec(
                text=f"RAM {ram_value}",
                tone=ram_tone,
                icon="memory",
                tooltip_text="Overall RAM usage.",
            ),
        )

    @staticmethod
    def _node_system_load_trend_badges(history: NodeSystemHistory) -> tuple[_ModWebBadgeSpec, ...]:
        if len(history.samples) < 2:
            return (_ModWebBadgeSpec(text="Collecting load trend", tone="grey"),)
        latest = history.samples[-1]
        cutoff = latest.captured_at_epoch_seconds - _SYSTEM_TREND_WINDOW_SECONDS
        baseline = next(
            (sample for sample in history.samples if sample.captured_at_epoch_seconds >= cutoff),
            history.samples[0],
        )
        elapsed_minutes = max(1, round((latest.captured_at_epoch_seconds - baseline.captured_at_epoch_seconds) / 60))
        badges: list[_ModWebBadgeSpec] = []
        for label, baseline_value, latest_value in (
            ("CPU", baseline.cpu_percent, latest.cpu_percent),
            ("RAM", baseline.ram_percent, latest.ram_percent),
        ):
            if baseline_value is None or latest_value is None:
                continue
            delta = latest_value - baseline_value
            direction = f"+{delta}" if delta > 0 else str(delta)
            tone: BadgeTone = (
                "red"
                if latest_value >= _SYSTEM_CRITICAL_PERCENT or delta >= 20
                else "warn"
                if latest_value >= _SYSTEM_WARNING_PERCENT or delta >= 10
                else "black"
            )
            badges.append(
                _ModWebBadgeSpec(
                    text=f"{label} {direction}pp",
                    tone=tone,
                    tooltip_text=f"{label} change over {elapsed_minutes}m; current usage {latest_value}%.",
                )
            )
        return tuple(badges) or (_ModWebBadgeSpec(text="Load trend unavailable", tone="grey"),)

    @staticmethod
    def _node_system_warning_badges(
        system_summary: NodeSystemSummary,
        *,
        include_operator_details: bool = True,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        warnings: list[_ModWebBadgeSpec] = []
        for label, percent in (
            ("CPU", system_summary.cpu_percent),
            ("RAM", system_summary.ram_percent),
            ("Storage", system_summary.storage_percent),
        ):
            if percent is None or percent < _SYSTEM_WARNING_PERCENT:
                continue
            warnings.append(
                _ModWebBadgeSpec(
                    text=f"{label} {percent}%",
                    tone="red" if percent >= _SYSTEM_CRITICAL_PERCENT else "warn",
                    tooltip_text=f"{label} usage is above the {_SYSTEM_WARNING_PERCENT}% warning threshold.",
                )
            )
        if include_operator_details:
            for label, available, capacity in (
                ("CPU capacity", system_summary.cpu_points_available, system_summary.cpu_points_capacity),
                ("RAM capacity", system_summary.ram_points_available, system_summary.ram_points_capacity),
            ):
                if available is None or capacity is None or capacity <= 0 or available * 4 > capacity:
                    continue
                warnings.append(
                    _ModWebBadgeSpec(
                        text=f"{label} {available}/{capacity}",
                        tone="red" if available == 0 else "warn",
                        tooltip_text=f"{label} has 25% or less headroom.",
                    )
                )
        if include_operator_details and system_summary.start_blocked_app_ids:
            warnings.append(
                _ModWebBadgeSpec(
                    text=f"{len(system_summary.start_blocked_app_ids)} app start blocked",
                    tone="warn",
                    tooltip_text="One or more stopped apps cannot currently be started.",
                )
            )
        return tuple(warnings) or (_ModWebBadgeSpec(text="No active warnings", tone="black"),)

    @staticmethod
    def _node_network_health_badge(status: ModWebNodeStatus) -> _ModWebBadgeSpec:
        if not status.alive:
            return _ModWebBadgeSpec(
                text="Node API unavailable",
                tone="red",
                tooltip_text=status.detail or "The initial node health probe failed.",
            )
        latency_text = "reachable" if status.latency_ms is None else f"{status.latency_ms} ms"
        tone: BadgeTone = "warn" if status.latency_ms is not None and status.latency_ms >= 500 else "black"
        return _ModWebBadgeSpec(
            text=f"Node API {latency_text}",
            tone=tone,
            tooltip_text=f"Initial remote health probe: {status.detail or 'healthy'}.",
        )

    @staticmethod
    def _node_discord_service_health_badge(status: ModWebNodeStatus) -> _ModWebBadgeSpec:
        if not status.alive:
            return _ModWebBadgeSpec(
                text="Discord status unavailable",
                tone="grey",
                tooltip_text="The node API is unreachable, so Discord service status is unknown.",
            )
        match status.discord_service_state:
            case DiscordServiceState.READY:
                return _ModWebBadgeSpec(
                    text="Discord commands ready",
                    tone="black",
                    tooltip_text="Discord commands are synchronised and the gateway is ready.",
                )
            case DiscordServiceState.COMMANDS_READY:
                return _ModWebBadgeSpec(
                    text="Discord gateway starting",
                    tone="warn",
                    tooltip_text="Discord commands are synchronised; waiting for the gateway to become ready.",
                )
            case DiscordServiceState.STARTING:
                return _ModWebBadgeSpec(
                    text="Discord commands starting",
                    tone="warn",
                    tooltip_text="Discord command synchronisation is in progress.",
                )
            case DiscordServiceState.DEGRADED:
                return _ModWebBadgeSpec(
                    text="Discord API degraded",
                    tone="warn",
                    tooltip_text="Discord API checks are retrying; node and game services remain online.",
                )
            case DiscordServiceState.GATEWAY_DEGRADED:
                return _ModWebBadgeSpec(
                    text="Discord gateway unavailable",
                    tone="warn",
                    tooltip_text="Waiting for Discord's gateway; node and game services remain online.",
                )
            case DiscordServiceState.FAILED:
                return _ModWebBadgeSpec(
                    text="Discord startup failed",
                    tone="red",
                    tooltip_text="Discord startup needs operator action; node and game services remain online.",
                )
            case None:
                return _ModWebBadgeSpec(
                    text="Discord status unknown",
                    tone="grey",
                    tooltip_text="This node did not report a Discord command-service state.",
                )

    def _render_live_home_node_stats_renderer(
        self,
        *,
        ui: ModWebUi,
        initial_summaries: tuple[ModWebHomeNodeSummary, ...],
        system_page_enabled: bool = False,
    ) -> Callable[[tuple[ModWebHomeNodeSummary, ...]], None]:
        current_stats: tuple[_ModWebHomeNodeStatSpec, ...] = self._build_home_node_stat_specs(initial_summaries)
        rendered_bindings: list[_ModWebHomeNodeStatBindings] = []

        def _card_classes(tone: BadgeTone) -> str:
            card_classes = f"mod-home-node-card mod-home-node-card-{tone}"
            if system_page_enabled:
                card_classes = f"{card_classes} mod-home-node-card-actionable"
            return card_classes

        def _running_tooltip_html(tooltip_text: str | None) -> str:
            if tooltip_text is None:
                return ""
            return self._tooltip_lines_html((tooltip_text,)) or ""

        @ui.refreshable
        def _render_stats(stats: tuple[_ModWebHomeNodeStatSpec, ...]) -> None:
            rendered_bindings.clear()
            with ui.row().classes("mod-home-node-grid w-full gap-3"):
                for stat in stats:
                    card: Card = ui.card().classes(_card_classes(stat.card_tone))
                    if system_page_enabled:
                        target_url: str = mod_web_node_system_path(stat.node_name)
                        ModWebUiHelpersMixin._make_activatable(
                            target=cast("Element", card),
                            role="link",
                            on_activate=lambda _=None, url=target_url: ui.navigate.to(url),
                        )
                        card.on("click", js_handler="(event) => event.stopPropagation()")
                        card.on("keydown.enter", js_handler="(event) => event.stopPropagation()")
                        card.on("keydown.space", js_handler="(event) => event.stopPropagation()")
                    metric_bindings: list[_ModWebHomeMetricBinding] = []
                    with card:
                        with ui.column().classes("w-full gap-3 p-3"):
                            with ui.row().classes("w-full items-start justify-between gap-3 flex-wrap"):
                                node_text_style: str | None = self._node_text_style(node_name=stat.node_name)
                                with ui.column().classes("gap-0 min-w-0"):
                                    node_title: Label = ui.label(stat.node_label).classes("mod-home-node-title")
                                    if node_text_style is not None:
                                        node_title.style(node_text_style)
                                    node_subtitle_label: Label | None = None
                                    if stat.node_subtitle is not None:
                                        node_subtitle_label = ui.label(stat.node_subtitle).classes(
                                            "mod-home-node-subtitle"
                                        )
                                        if node_text_style is not None:
                                            node_subtitle_label.style(node_text_style)
                                status_badge = self._badge(
                                    ui=ui,
                                    text=stat.status_text or "",
                                    tone=stat.status_tone,
                                )
                                self._set_element_visibility(status_badge, visible=stat.status_text is not None)
                            with ui.element("div").classes("mod-home-node-metrics"):
                                for metric in stat.metrics:
                                    metric_row: Element = ui.row().classes("mod-home-node-metric")
                                    with metric_row:
                                        metric_icon = ui.icon(metric.icon).classes(
                                            f"mod-home-node-metric-icon mod-tone-{metric.tone}"
                                        )
                                        metric_value_label = ui.label(metric.value).classes("mod-home-node-metric-value")
                                    metric_bindings.append(
                                        _ModWebHomeMetricBinding(
                                            icon_element=metric_icon,
                                            value_label=metric_value_label,
                                        )
                                    )
                                    self._attach_text_tooltip(ui=ui, target=metric_row, text=metric.label)
                            running_row: Element = ui.row().classes("mod-home-node-running")
                            with running_row:
                                running_icon = ui.icon(_HOME_APPS_ICON).classes(
                                    f"mod-home-node-running-icon mod-tone-{stat.running_tone}"
                                )
                                running_value_label = ui.label(stat.running_text).classes("mod-home-node-running-value")
                            running_tooltip, running_tooltip_content = self._attach_html_tooltip(
                                ui=ui,
                                target=running_row,
                                html=_running_tooltip_html(stat.running_tooltip),
                            )
                    rendered_bindings.append(
                        _ModWebHomeNodeStatBindings(
                            card=card,
                            title_label=node_title,
                            subtitle_label=node_subtitle_label,
                            status_badge=status_badge,
                            metric_bindings=tuple(metric_bindings),
                            running_icon=running_icon,
                            running_value_label=running_value_label,
                            running_tooltip=_ModWebHomeTooltipBinding(
                                tooltip=running_tooltip,
                                tooltip_content=running_tooltip_content,
                            ),
                        )
                    )

        def _structure(
            stats: tuple[_ModWebHomeNodeStatSpec, ...],
        ) -> tuple[tuple[str, bool], ...]:
            return tuple((stat.node_name, stat.node_subtitle is not None) for stat in stats)

        def _apply_summaries(node_summaries: tuple[ModWebHomeNodeSummary, ...]) -> None:
            nonlocal current_stats
            stats = self._build_home_node_stat_specs(node_summaries)
            if stats == current_stats:
                return
            if _structure(stats) != _structure(current_stats):
                current_stats = stats
                _render_stats.refresh(stats)
                return
            for binding, previous_stat, next_stat in zip(rendered_bindings, current_stats, stats, strict=True):
                if previous_stat.card_tone != next_stat.card_tone:
                    binding.card.classes(replace=_card_classes(next_stat.card_tone))
                if previous_stat.node_label != next_stat.node_label:
                    binding.title_label.set_text(next_stat.node_label)
                if binding.subtitle_label is not None and previous_stat.node_subtitle != next_stat.node_subtitle:
                    if next_stat.node_subtitle is None:
                        raise RuntimeError("Home node subtitle unexpectedly disappeared without a structure change.")
                    binding.subtitle_label.set_text(next_stat.node_subtitle)
                if previous_stat.status_tone != next_stat.status_tone:
                    binding.status_badge.classes(replace=self._badge_class_name(tone=next_stat.status_tone))
                if previous_stat.status_text != next_stat.status_text:
                    binding.status_badge.set_text(next_stat.status_text or "")
                    self._set_element_visibility(binding.status_badge, visible=next_stat.status_text is not None)
                for metric_binding, previous_metric, next_metric in zip(
                    binding.metric_bindings,
                    previous_stat.metrics,
                    next_stat.metrics,
                    strict=True,
                ):
                    if previous_metric.tone != next_metric.tone:
                        metric_binding.icon_element.classes(
                            replace=f"mod-home-node-metric-icon mod-tone-{next_metric.tone}"
                        )
                    if previous_metric.value != next_metric.value:
                        metric_binding.value_label.set_text(next_metric.value)
                        self._pulse_live_value(metric_binding.value_label)
                if previous_stat.running_tone != next_stat.running_tone:
                    binding.running_icon.classes(replace=f"mod-home-node-running-icon mod-tone-{next_stat.running_tone}")
                if previous_stat.running_text != next_stat.running_text:
                    binding.running_value_label.set_text(next_stat.running_text)
                    self._pulse_live_value(binding.running_value_label)
                if previous_stat.running_tooltip != next_stat.running_tooltip:
                    self._set_html_tooltip_state(
                        binding.running_tooltip.tooltip,
                        binding.running_tooltip.tooltip_content,
                        _running_tooltip_html(next_stat.running_tooltip),
                    )
            current_stats = stats

        _render_stats(current_stats)
        return _apply_summaries

    def _render_live_home_node_stats(
        self,
        *,
        ui: ModWebUi,
        initial_summaries: tuple[ModWebHomeNodeSummary, ...],
        refresh_async_summaries: Callable[[], Awaitable[tuple[ModWebHomeNodeSummary, ...]]] | None = None,
        system_page_enabled: bool = False,
    ) -> Callable[[tuple[ModWebHomeNodeSummary, ...]], None]:
        apply_summaries: Callable[[tuple[ModWebHomeNodeSummary, ...]], None] = (
            self._render_live_home_node_stats_renderer(
                ui=ui,
                initial_summaries=initial_summaries,
                system_page_enabled=system_page_enabled,
            )
        )
        if refresh_async_summaries is not None:
            refresh_async = self._build_async_refreshable_updater(
                refresh_async_value=refresh_async_summaries,
                apply_value=apply_summaries,
                error_context="Mod web home node stats",
            )
            refresh_timer = ui.timer(
                _TITLE_STATS_REFRESH_INTERVAL_SECONDS,
                lambda: asyncio.create_task(refresh_async()),
            )
            self._register_timer_cleanup(ui=ui, timer=refresh_timer)
        return apply_summaries

    def _render_home_page_sections(
        self,
        *,
        ui: ModWebUi,
        sections: tuple[ModWebNodeAppSection, ...],
        node_summaries: tuple[ModWebHomeNodeSummary, ...],
        user: ModWebUser,
        show_api_actions: bool,
    ) -> None:
        del user
        summary_by_node_name: dict[str, ModWebHomeNodeSummary] = {
            summary.node.node_name: summary for summary in node_summaries
        }
        app_links: tuple[ModWebAppLink, ...] = tuple[ModWebAppLink, ...](
            app for section in sections for app in section.app_links
        )
        has_unavailable_sections: bool = any(
            section.error is not None and not section.is_connecting for section in sections
        )
        if not app_links and not has_unavailable_sections:
            with ui.card().classes("mod-card mod-card-empty w-full"):
                ui.label("No apps are currently available.").classes("p-8 text-lg mod-subtitle")
            return

        with ui.element("div").classes("mod-home-section-grid w-full"):
            for section in sections:
                with ui.column().classes("mod-home-section w-full gap-3"):
                    node_text_style: str | None = self._node_text_style(node_name=section.node.node_name)
                    with ui.row().classes(
                        "mod-home-section-header w-full items-center justify-between gap-1 flex-wrap"
                    ):
                        with ui.column().classes("mod-home-section-identity gap-1 min-w-0"):
                            with ui.row().classes("items-center gap-2 min-w-0"):
                                section_label = self._home_node_display_label(section.node)
                                ui.html(
                                    self._home_section_avatar_markup(
                                        node_name=section.node.node_name,
                                        display_name=section_label,
                                    )
                                )
                                section_title: Label = ui.label(section_label).classes(
                                    "text-xl font-bold mod-title-small"
                                )
                                if node_text_style is not None:
                                    section_title.style(node_text_style)
                            node_subtitle: str | None = self._home_node_display_subtitle(
                                node=section.node,
                                display_label=section_label,
                            )
                            if node_subtitle is not None:
                                subtitle: Label = ui.label(node_subtitle).classes("text-sm mod-subtitle")
                                if node_text_style is not None:
                                    subtitle.style(node_text_style)
                        with ui.row().classes("mod-home-section-resource-badges gap-2 flex-wrap"):
                            self._badge_spec(ui=ui, badge=self._app_count_badge(app_count=len(section.app_links)))
                            for badge in self._node_resource_point_badges(
                                summary_by_node_name.get(section.node.node_name)
                            ):
                                self._badge_spec(ui=ui, badge=badge)
                            if section.error is not None:
                                self._badge(
                                    ui=ui,
                                    text="Connecting" if section.is_connecting else "Unavailable",
                                    tone="warn" if section.is_connecting else "red",
                                )
                    if section.error is not None:
                        if section.is_connecting:
                            with ui.card().classes("mod-card mod-card-empty w-full"):
                                ui.label(section.error).classes("p-5 text-sm mod-subtitle")
                        else:
                            self._render_node_unavailable_card(ui=ui, message=section.error)
                    elif not section.app_links:
                        with ui.card().classes("mod-card mod-card-empty w-full"):
                            ui.label("No apps are currently available on this node.").classes("p-5 text-sm mod-subtitle")
                    else:
                        for app in section.app_links:
                            card_target: str | None = self._home_app_card_target(
                                app=app,
                                show_api_actions=show_api_actions,
                            )
                            card: Card = (
                                ui.card().classes(self._app_card_link_classes(app)).style(self._app_card_link_style(app))
                            )
                            if card_target is not None:
                                ModWebUiHelpersMixin._make_activatable(
                                    target=cast("Element", card),
                                    role="link",
                                    on_activate=lambda _=None, target_url=card_target: ui.navigate.to(target_url),
                                )
                            with card:
                                self._render_app_card_content(
                                    ui=ui,
                                    app=app,
                                    show_api_actions=show_api_actions,
                                )

    def _render_node_system_dashboard(
        self,
        *,
        ui: ModWebUi,
        node: ModWebNodeLink,
        user: ModWebUser,
        initial_system_summary: NodeSystemSummary,
        initial_system_history: NodeSystemHistory,
        initial_node_status: ModWebNodeStatus,
        initial_app_entries: tuple[NodeAppEntry, ...],
        initial_system_capabilities: NodeSystemCapabilities | None,
        load_system_tab: Callable[[str], Awaitable[ModWebNodeSystemTabLoadResult]],
        refresh_node_status: Callable[[], Awaitable[ModWebNodeStatus]],
        subscribe_node_state_updates: Callable[
            [Callable[[NodeStateStreamEvent], None]],
            Callable[[], None],
        ],
        initial_tab_id: str | None = None,
        initial_operation_id: str | None = None,
    ) -> None:
        self._apply_theme_for_user(ui=ui, user=user)
        current_app_entries = initial_app_entries
        current_system_summary = initial_system_summary
        current_history = self._append_node_system_history(
            initial_system_history,
            initial_system_summary,
        )
        current_node_status = initial_node_status
        can_view_operator_signals = self._user_has_level(user, Power_Level.sudo)
        include_resource_points = can_view_operator_signals and not self._node_is_portal(node)
        operational_badge_bindings: list[tuple[Element, Label]] = []
        current_usage_badge_bindings: list[tuple[Element, Label]] = []
        load_trend_badge_bindings: list[tuple[Element, Label]] = []
        warning_badge_bindings: list[tuple[Element, Label]] = []
        system_hero_shell_classes = f"{self._hero_shell_classes()} mod-system-hero-shell"
        if not can_view_operator_signals:
            system_hero_shell_classes = f"{system_hero_shell_classes} mod-system-hero-shell-visitor"
        with ui.column().classes("mod-page w-full gap-6 px-4 py-8 md:px-8"):
            self._render_user_header(ui=ui, user=user)
            with ui.card().classes(self._hero_card_classes()):
                if can_view_operator_signals:
                    operational_badge_specs = self._node_system_operational_badges(
                        initial_system_summary,
                        include_resource_points=include_resource_points,
                    )
                    with ui.element("div").classes("mod-app-node-badge-wrap mod-system-edge-badge-wrap"):
                        with ui.row().classes("mod-app-node-badge-row mod-system-edge-badge-row"):
                            for badge in operational_badge_specs:
                                if badge.icon is None:
                                    raise RuntimeError("System operational badges require icons.")
                                operational_badge_bindings.append(
                                    ModWebUiHelpersMixin._badge_icon_parts(
                                        ui=ui,
                                        text=badge.text,
                                        tone=badge.tone,
                                        icon=badge.icon,
                                        extra_classes="mod-app-corner-badge mod-system-corner-badge",
                                        tooltip_text=badge.tooltip_text,
                                    )
                                )
                with ui.column().classes(system_hero_shell_classes):
                    with ui.element("div").classes("mod-system-hero-header"):
                        with ui.row().classes(
                            "mod-system-hero-identity items-center gap-3 flex-nowrap"
                        ):
                            ui.html(
                                self._node_bot_avatar_markup(
                                    node_name=node.node_name,
                                    display_name=node.label,
                                    extra_class="mod-system-hero-avatar",
                                )
                            ).classes("shrink-0")
                            with ui.column().classes("gap-1 min-w-0"):
                                node_text_style: str | None = self._node_text_style(node_name=node.node_name)
                                node_title: Label = ui.label(node.label).classes(self._hero_title_classes())
                                if node_text_style is not None:
                                    node_title.style(node_text_style)
                                ui.label("system monitoring").classes(self._hero_support_classes())
                        if can_view_operator_signals:
                            with ui.column().classes("mod-system-scope-slot"):

                                @ui.refreshable
                                def _render_system_scope_badges(badges: tuple[_ModWebBadgeSpec, ...]) -> None:
                                    with ui.row().classes("mod-system-scope-badges"):
                                        for badge in badges:
                                            self._badge_spec(ui=ui, badge=badge)

                                current_scope_badges = self._node_system_scope_badges(current_app_entries)
                                _render_system_scope_badges(current_scope_badges)

                    if can_view_operator_signals:
                        current_usage_badges = self._node_system_current_usage_badges(current_system_summary)
                        load_trend_badges = self._node_system_load_trend_badges(current_history)
                        warning_badges = self._node_system_warning_badges(
                            current_system_summary,
                            include_operator_details=include_resource_points,
                        )
                        def _render_live_signal_badge(badge: _ModWebBadgeSpec) -> tuple[Element, Label]:
                            if badge.icon is None:
                                badge_label = self._badge_spec(ui=ui, badge=badge)
                                return badge_label, cast(Label, badge_label)
                            return ModWebUiHelpersMixin._badge_icon_parts(
                                ui=ui,
                                text=badge.text,
                                tone=badge.tone,
                                icon=badge.icon,
                                tooltip_text=badge.tooltip_text,
                            )

                        def _apply_live_signal_badges(
                            *,
                            previous_badges: tuple[_ModWebBadgeSpec, ...],
                            next_badges: tuple[_ModWebBadgeSpec, ...],
                            bindings: list[tuple[Element, Label]],
                            refresh_badges: Callable[[tuple[_ModWebBadgeSpec, ...]], None],
                        ) -> tuple[_ModWebBadgeSpec, ...]:
                            if next_badges == previous_badges:
                                return previous_badges
                            previous_structure = tuple(badge.icon is not None for badge in previous_badges)
                            next_structure = tuple(badge.icon is not None for badge in next_badges)
                            if next_structure != previous_structure:
                                refresh_badges(next_badges)
                                return next_badges
                            for (badge_element, value_label), previous_badge, next_badge in zip(
                                bindings,
                                previous_badges,
                                next_badges,
                                strict=True,
                            ):
                                if previous_badge.text != next_badge.text:
                                    value_label.set_text(next_badge.text)
                                    self._pulse_live_value(value_label)
                                if previous_badge.tone != next_badge.tone:
                                    extra_classes = "mod-badge-icon-label" if next_badge.icon is not None else ""
                                    badge_element.classes(
                                        replace=self._badge_class_name(
                                            tone=next_badge.tone,
                                            extra_classes=extra_classes,
                                        )
                                    )
                            return next_badges

                        with ui.column().classes("mod-system-operational-signals w-full gap-2"):
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.label("Current usage").classes("mod-subtitle text-xs shrink-0")

                                @ui.refreshable
                                def _render_current_usage_badges(badges: tuple[_ModWebBadgeSpec, ...]) -> None:
                                    current_usage_badge_bindings.clear()
                                    for badge in badges:
                                        current_usage_badge_bindings.append(_render_live_signal_badge(badge))

                                _render_current_usage_badges(current_usage_badges)

                                @ui.refreshable
                                def _render_node_connectivity_badges(status: ModWebNodeStatus) -> None:
                                    self._badge_spec(ui=ui, badge=self._node_network_health_badge(status))
                                    self._badge_spec(ui=ui, badge=self._node_discord_service_health_badge(status))

                                _render_node_connectivity_badges(current_node_status)
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.label("10-minute load trend").classes("mod-subtitle text-xs shrink-0")

                                @ui.refreshable
                                def _render_load_trend_badges(badges: tuple[_ModWebBadgeSpec, ...]) -> None:
                                    load_trend_badge_bindings.clear()
                                    for badge in badges:
                                        load_trend_badge_bindings.append(_render_live_signal_badge(badge))

                                _render_load_trend_badges(load_trend_badges)
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.label("Warnings").classes("mod-subtitle text-xs shrink-0")

                                @ui.refreshable
                                def _render_warning_badges(badges: tuple[_ModWebBadgeSpec, ...]) -> None:
                                    warning_badge_bindings.clear()
                                    for badge in badges:
                                        warning_badge_bindings.append(_render_live_signal_badge(badge))

                                _render_warning_badges(warning_badges)

            system_tabs: tuple[_ModWebNodeSystemTab, ...] = tuple(
                tab
                for tab in _ModWebNodeSystemTab
                if self._user_has_level(user, tab.required_level)
                and (
                    tab is not _ModWebNodeSystemTab.DISCORD
                    or (
                        initial_system_capabilities is not None
                        and initial_system_capabilities.supports_discord_settings
                    )
                )
            )
            if not system_tabs or system_tabs[0] is not _ModWebNodeSystemTab.OVERVIEW:
                raise RuntimeError("Node system pages must always provide the Visitor Overview tab.")
            selected_system_tab = next(
                (
                    tab
                    for tab in system_tabs
                    if tab.value == (initial_tab_id or "").strip().casefold()
                ),
                _ModWebNodeSystemTab.OVERVIEW,
            )
            loaded_system_tabs: set[_ModWebNodeSystemTab] = {_ModWebNodeSystemTab.OVERVIEW}
            loading_system_tabs: set[_ModWebNodeSystemTab] = set()
            system_tab_buttons: dict[_ModWebNodeSystemTab, Element] = {}
            system_tab_panels: dict[_ModWebNodeSystemTab, Element] = {}
            apply_system_overview_stats: Callable[[tuple[ModWebTitleStat, ...]], None]
            apply_system_detail_stats: Callable[[tuple[ModWebTitleStat, ...]], None] | None = None
            chart: Html | None = None

            def _render_overview(panel: Element) -> None:
                nonlocal apply_system_overview_stats, chart
                panel.clear()
                with panel:
                    with ui.column().classes("w-full gap-6"):
                        apply_system_overview_stats = self._render_live_title_stats(
                            ui=ui,
                            initial_stats=self._build_node_system_overview_stats(initial_system_summary),
                        )
                        deployment_tooltip_markup = self._node_system_deployment_tooltip_markup(initial_system_summary)
                        if deployment_tooltip_markup is not None:
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.label("Deployment").classes("mod-subtitle text-xs")
                                deployment_badge_text = self._node_system_deployment_badge_text(
                                    initial_system_summary
                                )
                                deployment_commit_url = self._node_system_deployment_commit_url(
                                    initial_system_summary
                                )
                                if deployment_commit_url is None:
                                    deployment_badge = ui.label(deployment_badge_text).classes(
                                        self._badge_class_name(tone="grey")
                                    )
                                else:
                                    deployment_badge = ui.link(deployment_badge_text, deployment_commit_url).classes(
                                        self._badge_class_name(
                                            tone="grey",
                                            extra_classes="mod-badge-link cursor-pointer",
                                        )
                                    ).props('target="_blank" rel="noopener noreferrer"')
                                with deployment_badge:
                                    with ui.tooltip().classes("whitespace-pre-line"):
                                        ui.html(deployment_tooltip_markup)
                            if initial_system_summary.deployed_at_epoch_seconds is not None:
                                ui.run_javascript(
                                    self._node_system_deployment_local_time_javascript(),
                                    timeout=0.1,
                                )
                        with ui.card().classes("mod-card w-full"):
                            with ui.column().classes("w-full gap-3 p-4"):
                                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                                    with ui.column().classes("gap-0"):
                                        ui.label("Utilisation history").classes("text-lg font-black mod-title-small")
                                        ui.label("One-hour rolling window · streamed live").classes(
                                            "mod-subtitle text-xs"
                                        )
                                    self._badge(
                                        ui=ui,
                                        text=f"{initial_system_history.sample_interval_seconds}s samples",
                                        tone="grey",
                                    )
                                chart = ui.html(self._node_system_history_svg(current_history, animate=True))
                                chart.classes("mod-system-chart-shell w-full")

            def _render_privileged_tab(
                *,
                tab: _ModWebNodeSystemTab,
                panel: Element,
                loaded: ModWebNodeSystemTabLoadResult,
            ) -> None:
                nonlocal apply_system_detail_stats
                panel.clear()
                with panel:
                    match tab:
                        case _ModWebNodeSystemTab.SYSTEM:
                            with ui.card().classes("mod-card w-full"):
                                with ui.column().classes("w-full gap-2 p-4"):
                                    ui.label("System detail").classes("text-lg font-black mod-title-small")
                                    ui.label("Per-core, memory, and disk detail for node operators.").classes(
                                        "mod-subtitle text-xs"
                                    )
                                    apply_system_detail_stats = self._render_live_title_stats(
                                        ui=ui,
                                        initial_stats=self._build_node_system_stats(current_system_summary),
                                    )
                            self._render_node_system_actions(
                                ui=ui,
                                node=node,
                                user=user,
                                initial_restart_schedules=loaded.restart_schedules,
                                initial_restart_state=loaded.restart_state,
                                initial_system_capabilities=loaded.system_capabilities,
                            )
                        case _ModWebNodeSystemTab.OPERATIONS:
                            self._render_operations_ui(
                                ui=ui,
                                user=user,
                                node=node,
                                initial_operation_id=initial_operation_id,
                            )
                        case _ModWebNodeSystemTab.PROPERTIES:
                            self._render_node_system_properties(
                                ui=ui,
                                node=node,
                                user=user,
                                can_manage_node_configuration=self._user_has_level(user, Power_Level.root),
                                initial_capacity=loaded.node_capacity,
                                initial_app_installer_settings=loaded.app_installer_settings,
                                initial_font_sources=loaded.node_font_sources,
                                initial_disk_settings=loaded.node_disk_settings,
                                initial_system_capabilities=loaded.system_capabilities,
                            )
                        case _ModWebNodeSystemTab.DISCORD:
                            self._render_node_system_discord_settings(
                                ui=ui,
                                node=node,
                                user=user,
                                initial_settings=loaded.discord_settings,
                                initial_system_capabilities=loaded.system_capabilities,
                            )
                        case _ModWebNodeSystemTab.LOGS:
                            self._render_node_system_logs(
                                ui=ui,
                                node=node,
                                user=user,
                                initial_catalog=loaded.system_logs,
                            )
                        case _:
                            raise ValueError(f"Tab {tab.value!r} does not have privileged content.")

            def _apply_system_tab_selection(tab: _ModWebNodeSystemTab) -> None:
                nonlocal selected_system_tab
                selected_system_tab = tab
                for candidate in system_tabs:
                    is_selected = candidate is selected_system_tab
                    system_tab_buttons[candidate].classes(
                        replace=(
                            "mod-system-native-tab mod-system-native-tab-active"
                            if is_selected
                            else "mod-system-native-tab"
                        )
                    )
                    system_tab_buttons[candidate].props(f"aria-selected={'true' if is_selected else 'false'}")
                    system_tab_panels[candidate].set_visibility(is_selected)

            async def _select_system_tab(tab: _ModWebNodeSystemTab) -> None:
                _apply_system_tab_selection(tab)
                if tab in loaded_system_tabs or tab in loading_system_tabs:
                    return
                target_panel = system_tab_panels[tab]
                if tab is _ModWebNodeSystemTab.OPERATIONS:
                    _render_privileged_tab(
                        tab=tab,
                        panel=target_panel,
                        loaded=ModWebNodeSystemTabLoadResult(),
                    )
                    loaded_system_tabs.add(tab)
                    return
                loading_system_tabs.add(tab)
                target_panel.clear()
                with target_panel:
                    ui.label("Loading tab…").classes("mod-subtitle text-sm mod-tab-loading").props(
                        "role=status aria-live=polite"
                    )
                try:
                    loaded = await load_system_tab(tab.value)
                    if not self._ui_client_is_alive(ui=ui):
                        return
                    _render_privileged_tab(tab=tab, panel=target_panel, loaded=loaded)
                    loaded_system_tabs.add(tab)
                except Exception as xcp:
                    log.warning("Node system tab load failed: node=%s tab=%s error=%s", node.node_name, tab.value, xcp)
                    if not self._ui_client_is_alive(ui=ui):
                        return
                    target_panel.clear()
                    with target_panel:
                        self._render_flat_tab_empty_state(
                            ui=ui,
                            title="Tab unavailable",
                            description=f"Could not load this tab: {xcp}",
                        )
                finally:
                    loading_system_tabs.discard(tab)

            def _system_tab_click_handler(
                target_tab: _ModWebNodeSystemTab,
            ) -> Callable[[object | None], Awaitable[None]]:
                async def _handle(_: object | None = None) -> None:
                    await _select_system_tab(target_tab)

                return _handle

            with ui.column().classes("mod-section-layout w-full"):
                with ui.element("div").classes("mod-section-tabs-shell"):
                    with ui.element("div").classes("mod-system-native-tabs").props(
                        "role=tablist aria-label=Node system sections"
                    ):
                        for tab in system_tabs:
                            tab_button = (
                                ui.element("button")
                                .classes(
                                    "mod-system-native-tab mod-system-native-tab-active"
                                    if tab is selected_system_tab
                                    else "mod-system-native-tab"
                                )
                                .props(
                                    f"type=button role=tab aria-selected={'true' if tab is selected_system_tab else 'false'}"
                                )
                            )
                            with tab_button:
                                ui.icon(tab.icon).classes("mod-system-native-tab-icon")
                                ui.label(tab.label).classes("mod-system-native-tab-label")
                            tab_button.on("click", _system_tab_click_handler(tab))
                            system_tab_buttons[tab] = tab_button

                with ui.element("div").classes("mod-system-native-tab-content w-full"):
                    for tab in system_tabs:
                        system_tab_panels[tab] = (
                            ui.element("section").classes("mod-system-native-panel w-full").props("role=tabpanel")
                        )
                    _render_overview(system_tab_panels[_ModWebNodeSystemTab.OVERVIEW])
                    if selected_system_tab is _ModWebNodeSystemTab.OPERATIONS:
                        _render_privileged_tab(
                            tab=selected_system_tab,
                            panel=system_tab_panels[selected_system_tab],
                            loaded=ModWebNodeSystemTabLoadResult(),
                        )
                        loaded_system_tabs.add(selected_system_tab)
                    for tab, panel in system_tab_panels.items():
                        panel.set_visibility(tab is selected_system_tab)

            page_closed = False
            loop: AbstractEventLoop = asyncio.get_running_loop()

            sent_history: NodeSystemHistory | None = None
            if chart is None:
                raise RuntimeError("System history chart was not rendered.")
            history_chart = chart

            def _send_chart_update(history: NodeSystemHistory, reset: bool) -> None:
                nonlocal sent_history
                reset = (
                    reset or sent_history is None or not sent_history.samples or not history.samples
                    or history.samples[-1].captured_at_epoch_seconds < sent_history.samples[-1].captured_at_epoch_seconds
                )
                samples = history.samples
                if not reset and sent_history is not None:
                    last_bucket = sent_history.samples[-1].captured_at_epoch_seconds // history.sample_interval_seconds
                    samples = tuple(sample for sample in samples
                                    if sample.captured_at_epoch_seconds // history.sample_interval_seconds >= last_bucket)
                payload = [
                    (sample.captured_at_epoch_seconds,
                     *(self._system_chart_sample_value(sample, series.metric) for series in _SYSTEM_CHART_SERIES))
                    for sample in samples
                ]
                history_chart.client.run_javascript(
                    f"window.modWebSystemHistory.update({history_chart.id}, {json.dumps(payload)}, {str(reset).lower()});",
                    timeout=0.1,
                )
                sent_history = history

            ui.run_javascript(SYSTEM_HISTORY_JAVASCRIPT)
            chart_updates = CoalescedUiUpdate[NodeSystemHistory](
                ui=ui, target=history_chart, apply=_send_chart_update, interval=2.0,
            )
            chart_updates.submit(current_history)

            async def _refresh_node_connectivity_badges() -> None:
                nonlocal current_node_status
                next_node_status = await refresh_node_status()
                if page_closed or next_node_status == current_node_status:
                    return
                current_node_status = next_node_status
                _render_node_connectivity_badges.refresh(current_node_status)

            connectivity_refresh_timer: Timer = ui.timer(
                _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
                lambda: asyncio.create_task(_refresh_node_connectivity_badges()),
            )
            self._register_timer_cleanup(ui=ui, timer=connectivity_refresh_timer)

            def _apply_update(event: NodeStateStreamEvent) -> None:
                nonlocal current_app_entries, current_history, current_node_status, current_system_summary
                if can_view_operator_signals:
                    nonlocal current_scope_badges, operational_badge_specs
                    nonlocal current_usage_badges, load_trend_badges, warning_badges
                if page_closed:
                    return
                if event.discord_health is not None:
                    next_node_status = ModWebNodeStatus(
                        node=current_node_status.node,
                        alive=current_node_status.alive,
                        detail=current_node_status.detail,
                        latency_ms=current_node_status.latency_ms,
                        discord_service_state=event.discord_health.service_state,
                    )
                    if next_node_status != current_node_status:
                        current_node_status = next_node_status
                        _render_node_connectivity_badges.refresh(current_node_status)
                if can_view_operator_signals and event.app_entries is not None:
                    current_app_entries = event.app_entries
                    next_scope_badges = self._node_system_scope_badges(current_app_entries)
                    if next_scope_badges != current_scope_badges:
                        current_scope_badges = next_scope_badges
                        _render_system_scope_badges.refresh(current_scope_badges)
                if event.system_summary is None:
                    return
                current_system_summary = event.system_summary
                if can_view_operator_signals:
                    next_operational_badges = self._node_system_operational_badges(
                        current_system_summary,
                        include_resource_points=include_resource_points,
                    )
                    for index, (previous_badge, next_badge) in enumerate(
                        zip(operational_badge_specs, next_operational_badges, strict=True)
                    ):
                        badge_element, value_label = operational_badge_bindings[index]
                        if previous_badge.text != next_badge.text:
                            value_label.set_text(next_badge.text)
                        if previous_badge.tone != next_badge.tone:
                            badge_element.classes(
                                replace=self._badge_class_name(
                                    tone=next_badge.tone,
                                    extra_classes=(
                                        "mod-badge-icon-label mod-app-corner-badge mod-system-corner-badge"
                                    ),
                                )
                            )
                    operational_badge_specs = next_operational_badges
                apply_system_overview_stats(self._build_node_system_overview_stats(current_system_summary))
                if apply_system_detail_stats is not None:
                    apply_system_detail_stats(self._build_node_system_stats(current_system_summary))
                next_history = self._append_node_system_history(current_history, current_system_summary)
                if next_history != current_history:
                    current_history = next_history
                    chart_updates.submit(current_history)
                if can_view_operator_signals:
                    current_usage_badges = _apply_live_signal_badges(
                        previous_badges=current_usage_badges,
                        next_badges=self._node_system_current_usage_badges(current_system_summary),
                        bindings=current_usage_badge_bindings,
                        refresh_badges=_render_current_usage_badges.refresh,
                    )
                    load_trend_badges = _apply_live_signal_badges(
                        previous_badges=load_trend_badges,
                        next_badges=self._node_system_load_trend_badges(current_history),
                        bindings=load_trend_badge_bindings,
                        refresh_badges=_render_load_trend_badges.refresh,
                    )
                    warning_badges = _apply_live_signal_badges(
                        previous_badges=warning_badges,
                        next_badges=self._node_system_warning_badges(
                            current_system_summary,
                            include_operator_details=include_resource_points,
                        ),
                        bindings=warning_badge_bindings,
                        refresh_badges=_render_warning_badges.refresh,
                    )

            def _handle_update(event: NodeStateStreamEvent) -> None:
                loop.call_soon_threadsafe(lambda: _apply_update(event))

            unsubscribe: Callable[[], None] = subscribe_node_state_updates(_handle_update)

            def _cleanup_live_updates() -> None:
                nonlocal page_closed
                page_closed = True
                unsubscribe()
                chart_updates.close()

            self._register_client_cleanup(ui=ui, cleanup=_cleanup_live_updates)

    def _render_node_system_logs(
        self,
        *,
        ui: ModWebUi,
        node: ModWebNodeLink,
        user: ModWebUser,
        initial_catalog: NodeSystemLogCatalog | None,
    ) -> None:
        with ui.card().classes("mod-card w-full"):
            with ui.column().classes("w-full gap-4 p-4"):
                if initial_catalog is None:
                    ui.label("Logs are unavailable. Reload the page to try again.").classes("mod-subtitle text-sm")
                    return
                machine_logs = self._machine_log_entries(initial_catalog.entries)
                if not machine_logs:
                    ui.label("No structured machine logs are available on this node.").classes("mod-subtitle text-sm")
                    return

                logs_by_class: dict[str, dict[int, _ModWebMachineLogEntry]] = {}
                for machine_log in machine_logs:
                    logs_by_class.setdefault(machine_log.log_class, {})[machine_log.session_index] = machine_log
                log_class_options = {
                    log_class: logs_by_class[log_class][min(logs_by_class[log_class])].log_class_label
                    for log_class in logs_by_class
                }
                selected_log_class = "System" if "System" in logs_by_class else next(iter(logs_by_class))

                def _session_options(log_class: str) -> dict[str, str]:
                    return {
                        str(session_index): machine_log.session_label
                        for session_index, machine_log in sorted(logs_by_class[log_class].items())
                    }

                initial_session_index = min(logs_by_class[selected_log_class])
                with ui.row().classes("mod-system-log-selectors w-full gap-3"):
                    log_class_select = (
                        ui.select(
                            options=log_class_options,
                            value=selected_log_class,
                            label="Log class",
                        )
                        .props(
                            "filled square dense hide-bottom-space color=accent options-dark "
                            "popup-content-class=mod-setting-menu"
                        )
                        .classes("mod-app-details-field mod-system-log-selector")
                    )
                    session_select = (
                        ui.select(
                            options=_session_options(selected_log_class),
                            value=str(initial_session_index),
                            label="Session",
                        )
                        .props(
                            "filled square dense hide-bottom-space color=accent options-dark "
                            "popup-content-class=mod-setting-menu"
                        )
                        .classes("mod-app-details-field mod-system-log-selector")
                    )
                    load_button = ui.button("Load Preview").classes("mod-list-button mod-system-log-load-button")
                log_feed = cast(
                    Html,
                    ui.html(
                        '<div class="mod-system-log-output mod-system-log-empty">Log preview has not been loaded.</div>'
                    ).classes("w-full"),
                )
                status_label = ui.label("Load a log preview to see its event count and size.").classes(
                    "mod-subtitle text-xs"
                )

                def _log_tail_markup(tail: NodeSystemLogTail) -> str:
                    return self._machine_log_tail_markup(tail)

                async def _load_selected_log(_: object | None = None) -> None:
                    log_class = _value_as_text(log_class_select).strip()
                    session_text = _value_as_text(session_select).strip()
                    try:
                        session_index = int(session_text)
                    except ValueError:
                        ui.notify("Choose a log session first.", type="warning")
                        return
                    selected_log = logs_by_class.get(log_class, {}).get(session_index)
                    if selected_log is None:
                        ui.notify("That log selection is no longer available.", type="warning")
                        return
                    load_button.disable()
                    try:
                        tail = await self._remote_node_system_log_tail_async(
                            node=node,
                            log_path=selected_log.entry.relative_path,
                            max_lines=_NODE_SYSTEM_LOG_TAIL_LINES,
                            user=user,
                        )
                    except Exception as xcp:
                        log.warning(
                            "Node system log read failed: node=%s log=%s error=%s",
                            node.node_name,
                            selected_log.entry.relative_path,
                            xcp,
                        )
                        status_label.set_text(f"Unable to load {selected_log.log_class_label}: {xcp}")
                        ui.notify(f"Unable to load log: {xcp}", type="negative")
                        load_button.enable()
                        return
                    log_feed.set_content(_log_tail_markup(tail))
                    ui.run_javascript(self._machine_log_local_time_javascript())
                    status_label.set_text(
                        f"{len(tail.lines)} events · {Utilities.humanise_bytes(tail.entry.size_bytes, precision=1)}"
                    )
                    load_button.enable()

                async def _log_class_changed(_: object | None = None) -> None:
                    log_class = _value_as_text(log_class_select).strip()
                    if log_class not in logs_by_class:
                        return
                    preferred_session_index = min(logs_by_class[log_class])
                    session_select.set_options(_session_options(log_class), value=str(preferred_session_index))
                    await _load_selected_log()

                log_class_select.on("update:model-value", _log_class_changed)
                session_select.on("update:model-value", _load_selected_log)
                load_button.on("click", _load_selected_log)

    @staticmethod
    def _machine_log_entries(entries: tuple[NodeSystemLogEntry, ...]) -> tuple[_ModWebMachineLogEntry, ...]:
        machine_logs: list[_ModWebMachineLogEntry] = []
        for entry in entries:
            match = _MACHINE_LOG_PATH_PATTERN.fullmatch(entry.relative_path)
            if match is None:
                continue
            session_index_text = match.group("session_index")
            machine_logs.append(
                _ModWebMachineLogEntry(
                    log_class=match.group("log_class"),
                    session_index=0 if session_index_text is None else int(session_index_text),
                    entry=entry,
                )
            )
        return tuple(sorted(machine_logs, key=lambda item: (item.log_class.casefold(), item.session_index)))

    @staticmethod
    def _machine_log_tail_markup(tail: NodeSystemLogTail) -> str:
        if not tail.lines:
            return '<div class="mod-system-log-output mod-system-log-empty">This log session is empty.</div>'
        return (
            '<div class="mod-system-log-output">'
            + "".join(ModWebHomeMixin._machine_log_event_markup(line) for line in tail.lines)
            + "</div>"
        )

    @staticmethod
    def _machine_log_event_markup(line: str) -> str:
        try:
            raw_event = json.loads(line)
        except json.JSONDecodeError:
            raw_event = None
        if not isinstance(raw_event, dict):
            return (
                '<article class="mod-system-log-event mod-system-log-event-warn" '
                'title="This machine-log line was not valid JSON.">'
                '<span class="mod-system-log-level">RAW</span>'
                f'<div class="mod-system-log-message">{escape(line)}</div>'
                "</article>"
            )

        level = raw_event.get("level")
        level_text = level.upper() if isinstance(level, str) and level else "INFO"
        timestamp = raw_event.get("timestamp")
        timestamp_text = (
            timestamp.replace("T", " ").replace("Z", " UTC") if isinstance(timestamp, str) else "Unknown time"
        )
        time_match = (
            re.search(r"T(?P<time>[0-9]{2}:[0-9]{2}:[0-9]{2})", timestamp)
            if isinstance(timestamp, str)
            else None
        )
        time_text = time_match.group("time") if time_match is not None else "--:--:--"
        logger_name = raw_event.get("logger")
        logger_text = logger_name if isinstance(logger_name, str) and logger_name else "Unknown logger"
        message = raw_event.get("message")
        message_text = message if isinstance(message, str) and message else "No message"
        source = raw_event.get("source")
        source_detail_text = ""
        source_text = logger_text
        if isinstance(source, dict):
            source_file = source.get("file")
            source_line = source.get("line")
            source_function = source.get("function")
            source_parts = [
                value
                for value in (source_function, source_file, str(source_line) if isinstance(source_line, int) else None)
                if isinstance(value, str) and value
            ]
            source_detail_text = " · ".join(source_parts)
            if isinstance(source_function, str) and source_function:
                source_text = f"{logger_text}.{source_function}"
            if isinstance(source_line, int):
                source_text = f"{source_text}:{source_line}"
        context = [f"Level: {level_text}", f"Logger: {logger_text}", f"Timestamp: {timestamp_text}"]
        if source_detail_text:
            context.append(f"Source: {source_detail_text}")
        node_name = raw_event.get("node_name")
        if isinstance(node_name, str) and node_name:
            context.append(f"Node: {node_name}")
        exception = raw_event.get("exception")
        if isinstance(exception, str) and exception:
            context.append(f"Exception: {exception}")
        event_tone = "error" if level_text in {"ERROR", "CRITICAL"} else "warn" if level_text == "WARNING" else "info"
        return (
            f'<article class="mod-system-log-event mod-system-log-event-{event_tone}" '
            f'title="{escape(chr(10).join(context))}">'
            '<div class="mod-system-log-meta">'
            f'<span class="mod-system-log-level">{escape(level_text)}</span>'
            f'<time class="mod-system-log-time" data-utc="{escape(timestamp if isinstance(timestamp, str) else '')}" '
            f'title="UTC: {escape(timestamp_text)}">{escape(time_text)}</time>'
            "</div>"
            '<div class="mod-system-log-event-body">'
            f'<div class="mod-system-log-message">{escape(message_text)}</div>'
            f'<div class="mod-system-log-context">{escape(source_text)}</div>'
            "</div>"
            "</article>"
        )

    @staticmethod
    def _machine_log_local_time_javascript() -> str:
        return """
            (() => {
                const timeFormatter = new Intl.DateTimeFormat(undefined, {
                    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
                });
                const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
                    weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
                    hour: '2-digit', minute: '2-digit', second: '2-digit',
                    timeZoneName: 'short', hourCycle: 'h23',
                });
                document.querySelectorAll('.mod-system-log-time[data-utc]').forEach((element) => {
                    const instant = new Date(element.dataset.utc);
                    if (Number.isNaN(instant.getTime())) return;
                    element.textContent = timeFormatter.format(instant);
                    element.title = `Local: ${dateTimeFormatter.format(instant)}\\nUTC: ${instant.toISOString()}`;
                });
            })();
        """

    @staticmethod
    def _parse_required_non_negative_int(*, raw_value: str, field_label: str) -> int:
        value = raw_value.strip()
        if not value:
            raise ValueError(f"{field_label} must not be empty.")
        try:
            parsed = int(value)
        except ValueError as xcp:
            raise ValueError(f"{field_label} must be a whole number.") from xcp
        if parsed < 0:
            raise ValueError(f"{field_label} must not be negative.")
        return parsed

    @staticmethod
    def _node_settings_field_spec(
        key: _ModWebNodeSettingsFieldKey,
    ) -> _ModWebNodeSettingsNumberFieldSpec:
        for row_specs in _NODE_SETTINGS_CAPACITY_FIELD_ROWS:
            for field_spec in row_specs:
                if field_spec.key is key:
                    return field_spec
        raise RuntimeError(f"Missing node settings field spec for key: {key!r}")

    @staticmethod
    def _build_node_disk_preferences(
        *,
        initial_settings: NodeDiskManagementState,
        selected_activity_mounts: tuple[str, ...],
        primary_choice: str,
        secondary_choice: str,
        label_values: dict[str, str],
    ) -> config.PersistedDiskPreferences:
        discovered_mounts = tuple(disk.mountpoint for disk in initial_settings.disks)
        discovered_mount_set = set(discovered_mounts)
        selected_activity_set = set(selected_activity_mounts)
        if not selected_activity_set <= discovered_mount_set:
            raise ValueError("Activity disks contain an unknown mountpoint.")

        primary_mount = (
            None
            if primary_choice == _ModWebNodeDiskChoice.DEFAULT_PRIMARY.value
            else primary_choice
        )
        allowed_primary_mounts = discovered_mount_set | {
            initial_settings.preferences.primary_mount
        }
        if primary_mount is not None and primary_mount not in allowed_primary_mounts:
            raise ValueError("Primary disk is not available.")
        secondary_mount = (
            None
            if secondary_choice == _ModWebNodeDiskChoice.NO_SECONDARY.value
            else secondary_choice
        )
        allowed_secondary_mounts = discovered_mount_set | {
            initial_settings.preferences.secondary_mount
        }
        if secondary_mount is not None and secondary_mount not in allowed_secondary_mounts:
            raise ValueError("Secondary disk is not available.")

        initial_activity_set = {
            disk.mountpoint for disk in initial_settings.disks if disk.is_activity
        }
        activity_mounts = (
            initial_settings.preferences.activity_mounts
            if selected_activity_set == initial_activity_set
            else [
                mountpoint
                for mountpoint in discovered_mounts
                if mountpoint in selected_activity_set
            ]
        )
        labels = {
            mountpoint: label
            for mountpoint, label in initial_settings.preferences.labels.items()
            if mountpoint not in discovered_mount_set
        }
        for mountpoint in discovered_mounts:
            label = label_values.get(mountpoint)
            if label is None:
                raise RuntimeError(f"Missing disk label control for {mountpoint!r}.")
            if stripped_label := label.strip():
                labels[mountpoint] = stripped_label

        return config.PersistedDiskPreferences(
            activity_mounts=(list(activity_mounts) if activity_mounts is not None else None),
            labels=labels,
            primary_mount=primary_mount,
            secondary_mount=secondary_mount,
        )

    @staticmethod
    def _build_app_installer_settings(
        *,
        initial_settings: NodeAppInstallerSettingsState,
        app_installs_enabled: bool,
        selected_scopes: tuple[str, ...],
    ) -> config.AppInstallerSettings:
        if not app_installs_enabled:
            return config.AppInstallerSettings(allowed_scopes=())

        selected_settings = config.AppInstallerSettings(allowed_scopes=selected_scopes)
        supported_scope_keys = {app.scope.casefold() for app in initial_settings.available_apps}
        selected_scope_keys = set(selected_settings.allowed_scopes or ())
        if not selected_scope_keys:
            if initial_settings.settings.allowed_scopes is None and not supported_scope_keys:
                return config.AppInstallerSettings()
            raise ValueError("Choose at least one allowed app.")
        if (
            initial_settings.settings.allowed_scopes is None
            and selected_scope_keys == supported_scope_keys
            and len(selected_settings.allowed_scopes or ()) == len(supported_scope_keys)
        ):
            return config.AppInstallerSettings()
        return selected_settings

    def _render_node_system_properties(
        self,
        *,
        ui: ModWebUi,
        node: ModWebNodeLink,
        user: ModWebUser,
        can_manage_node_configuration: bool,
        initial_capacity: config.NodeCapacityProfile | None,
        initial_app_installer_settings: NodeAppInstallerSettingsState | None,
        initial_font_sources: config.NodeFontSourceSettings | None,
        initial_disk_settings: NodeDiskManagementState | None,
        initial_system_capabilities: NodeSystemCapabilities | None,
    ) -> None:
        field_inputs: dict[_ModWebNodeSettingsFieldKey, Input] = {}
        disk_activity_checkboxes: dict[str, Checkbox] = {}
        disk_label_inputs: dict[str, Input] = {}
        app_installer_enabled_checkbox: Checkbox | None = None
        app_installer_allowed_apps_select: Select | None = None
        primary_disk_select: Select | None = None
        secondary_disk_select: Select | None = None
        save_button: Button | None = None

        with ui.card().classes("mod-card w-full"):
            with ui.column().classes("w-full gap-4 p-4"):
                with ui.column().classes("gap-0"):
                    ui.label("Properties").classes("text-lg font-black mod-title-small")

                if initial_system_capabilities is None:
                    ui.label("Properties are unavailable. Reload the page to try again.").classes(
                        "mod-subtitle text-sm"
                    )
                else:
                    can_edit_title_fonts = (
                        initial_system_capabilities.supports_node_font_sources
                        and initial_font_sources is not None
                    )
                    can_edit_capacity = (
                        can_manage_node_configuration and initial_system_capabilities.supports_node_capacity
                    )
                    can_edit_app_installer = (
                        can_manage_node_configuration
                        and initial_system_capabilities.supports_app_installer_settings
                        and initial_app_installer_settings is not None
                    )
                    can_edit_disks = (
                        can_manage_node_configuration and initial_system_capabilities.supports_node_disk_settings
                    )
                    can_save_properties = (
                        can_edit_title_fonts
                        or (can_edit_capacity and initial_capacity is not None)
                        or can_edit_app_installer
                        or (can_edit_disks and initial_disk_settings is not None and bool(initial_disk_settings.disks))
                    )
                    font_sources = initial_font_sources or config.NodeFontSourceSettings()
                    capacity_values: dict[_ModWebNodeSettingsFieldKey, int] | None = (
                        None
                        if initial_capacity is None
                        else {
                            _ModWebNodeSettingsFieldKey.CPU_TOTAL: initial_capacity.cpu_points_total,
                            _ModWebNodeSettingsFieldKey.RAM_TOTAL: initial_capacity.ram_points_total,
                            _ModWebNodeSettingsFieldKey.CPU_RESERVED: initial_capacity.cpu_points_reserved,
                            _ModWebNodeSettingsFieldKey.RAM_RESERVED: initial_capacity.ram_points_reserved,
                        }
                    )
                    with ui.column().classes("mod-app-details-section"):
                        capacity_section = ui.column().classes("mod-app-details-subsection")
                        capacity_section.set_visibility(can_edit_capacity)
                        with capacity_section:
                            ui.label("Capacity").classes("mod-stat-label")
                            ui.label("Adjust total capacity and reserved headroom for this node.").classes(
                                "mod-subtitle text-xs"
                            )
                            if capacity_values is None:
                                ui.label("Capacity settings are unavailable.").classes("mod-subtitle text-sm")
                            else:
                                for row_specs in _NODE_SETTINGS_CAPACITY_FIELD_ROWS:
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        for field_spec in row_specs:
                                            field_inputs[field_spec.key] = (
                                                ui.input(field_spec.label, value=str(capacity_values[field_spec.key]))
                                                .props(
                                                    "filled square dense hide-bottom-space color=accent "
                                                    "type=number inputmode=numeric step=1 min=0"
                                                )
                                                .classes("mod-app-details-field mod-app-details-point-field")
                                            )

                        if can_edit_app_installer and initial_app_installer_settings is not None:
                            with ui.column().classes("mod-app-details-subsection"):
                                ui.label("App Installs").classes("mod-stat-label")
                                app_options = {
                                    app.scope: app.label for app in initial_app_installer_settings.available_apps
                                }
                                configured_scopes = initial_app_installer_settings.settings.allowed_scopes
                                selected_app_scopes = (
                                    list(app_options) if configured_scopes is None else list(configured_scopes)
                                )
                                for scope in selected_app_scopes:
                                    app_options.setdefault(scope, f"Unavailable · {scope}")
                                app_installs_enabled = configured_scopes != ()
                                enabled_checkbox = (
                                    ui.checkbox("Enable app installs", value=app_installs_enabled)
                                    .props("dense color=accent")
                                    .classes("mod-app-details-toggle")
                                )
                                app_installer_enabled_checkbox = enabled_checkbox
                                allowed_apps_select = (
                                    ui.select(
                                        options=app_options,
                                        value=selected_app_scopes,
                                        label="Allowed Apps",
                                        multiple=True,
                                    )
                                    .props(_APP_INSTALLER_POLICY_SELECT_PROPS)
                                    .classes("mod-app-details-field mod-config-select w-full")
                                )
                                app_installer_allowed_apps_select = allowed_apps_select
                                allowed_apps_select.set_enabled(app_installs_enabled)

                                def _toggle_allowed_apps(event: object) -> None:
                                    allowed_apps_select.set_enabled(_value_as_bool(event))

                                enabled_checkbox.on("update:model-value", _toggle_allowed_apps)

                        font_section = ui.column().classes("mod-app-details-subsection")
                        font_section.set_visibility(can_edit_title_fonts)
                        with font_section:
                            ui.label("Title Fonts").classes("mod-stat-label")
                            ui.label(
                                "Add Google Fonts specimen or CSS URLs for app title fonts."
                            ).classes("mod-subtitle text-xs")
                            font_sources_dialog = ui.dialog()
                            with font_sources_dialog:
                                with ui.card().classes("mod-card mod-dialog-card"):
                                    with ui.column().classes("w-full gap-4 p-5"):
                                        google_font_urls_input = (
                                            ui.textarea(
                                                label="Google Font URLs",
                                                value="\n".join(font_sources.google_font_urls),
                                            )
                                            .props("filled square autogrow hide-bottom-space color=accent")
                                            .classes("mod-app-details-field mod-app-details-notes")
                                        )
                                        with ui.row().classes("w-full justify-end"):
                                            ui.button("Done", on_click=font_sources_dialog.close).classes(
                                                "mod-list-button"
                                            )
                            ui.button("Edit Google Fonts", on_click=font_sources_dialog.open).classes(
                                "mod-list-button secondary"
                            )

                        disk_section = ui.column().classes("mod-app-details-subsection")
                        disk_section.set_visibility(can_edit_disks)
                        with disk_section:
                            ui.label("Disks").classes("mod-stat-label")
                            if initial_disk_settings is None:
                                ui.label("Disk settings are unavailable. Reload the page to try again.").classes(
                                    "mod-subtitle text-sm"
                                )
                            elif not initial_disk_settings.disks:
                                ui.label("No manageable disks were discovered.").classes("mod-subtitle text-sm")
                            else:
                                disk_options = {
                                    disk.mountpoint: f"{disk.display_name} · {disk.mountpoint}"
                                    for disk in initial_disk_settings.disks
                                }
                                bot_disk = next(
                                    (disk for disk in initial_disk_settings.disks if disk.is_bot_disk),
                                    None,
                                )
                                primary_options = {
                                    _ModWebNodeDiskChoice.DEFAULT_PRIMARY.value: (
                                        "Bot Disk (default)"
                                        if bot_disk is None
                                        else f"Bot Disk (default) · {bot_disk.mountpoint}"
                                    ),
                                    **disk_options,
                                }
                                configured_primary_mount = initial_disk_settings.preferences.primary_mount
                                if (
                                    configured_primary_mount is not None
                                    and configured_primary_mount not in disk_options
                                ):
                                    primary_options[configured_primary_mount] = (
                                        f"Unavailable · {configured_primary_mount}"
                                    )
                                secondary_options = {
                                    _ModWebNodeDiskChoice.NO_SECONDARY.value: "Not configured",
                                    **disk_options,
                                }
                                configured_secondary_mount = initial_disk_settings.preferences.secondary_mount
                                if (
                                    configured_secondary_mount is not None
                                    and configured_secondary_mount not in disk_options
                                ):
                                    secondary_options[configured_secondary_mount] = (
                                        f"Unavailable · {configured_secondary_mount}"
                                    )
                                with ui.row().classes("w-full gap-2 flex-wrap"):
                                    primary_disk_select = (
                                        ui.select(
                                            options=primary_options,
                                            value=(
                                                initial_disk_settings.preferences.primary_mount
                                                or _ModWebNodeDiskChoice.DEFAULT_PRIMARY.value
                                            ),
                                            label="Primary Disk",
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent options-dark "
                                            "popup-content-class=mod-setting-menu"
                                        )
                                        .classes("mod-app-details-field mod-system-disk-select")
                                    )
                                    secondary_disk_select = (
                                        ui.select(
                                            options=secondary_options,
                                            value=(
                                                initial_disk_settings.preferences.secondary_mount
                                                or _ModWebNodeDiskChoice.NO_SECONDARY.value
                                            ),
                                            label="Secondary Disk",
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent options-dark "
                                            "popup-content-class=mod-setting-menu"
                                        )
                                        .classes("mod-app-details-field mod-system-disk-select")
                                    )
                                with ui.column().classes("w-full gap-2"):
                                    for disk in initial_disk_settings.disks:
                                        with ui.element("div").classes("mod-system-disk-property-row"):
                                            with ui.column().classes("gap-0 min-w-0 mod-system-disk-property-identity"):
                                                ui.label(disk.display_name).classes("mod-stat-label")
                                                ui.label(disk.mountpoint).classes(
                                                    "mod-subtitle text-xs mod-system-disk-mountpoint"
                                                )
                                            disk_activity_checkboxes[disk.mountpoint] = (
                                                ui.checkbox("Activity", value=disk.is_activity)
                                                .props("dense color=accent")
                                                .classes("mod-app-details-toggle")
                                            )
                                            disk_label_inputs[disk.mountpoint] = (
                                                ui.input(
                                                    "Label Override",
                                                    value=initial_disk_settings.preferences.labels.get(
                                                        disk.mountpoint,
                                                        "",
                                                    ),
                                                )
                                                .props("filled square dense hide-bottom-space color=accent")
                                                .classes("mod-app-details-field mod-system-disk-label-field")
                                            )

                    if not can_save_properties:
                        ui.label("No configurable properties are currently exposed by this node.").classes(
                            "mod-subtitle text-sm"
                        )

                    async def _save_properties(_: object | None = None) -> None:
                        try:
                            def _capacity_value(key: _ModWebNodeSettingsFieldKey) -> int:
                                return self._parse_required_non_negative_int(
                                    raw_value=_value_as_text(field_inputs[key]),
                                    field_label=self._node_settings_field_spec(key).field_label,
                                )

                            capacity: config.NodeCapacityProfile | None = None
                            if can_manage_node_configuration and field_inputs:
                                capacity = config.NodeCapacityProfile(
                                    cpu_points_total=_capacity_value(_ModWebNodeSettingsFieldKey.CPU_TOTAL),
                                    ram_points_total=_capacity_value(_ModWebNodeSettingsFieldKey.RAM_TOTAL),
                                    cpu_points_reserved=_capacity_value(_ModWebNodeSettingsFieldKey.CPU_RESERVED),
                                    ram_points_reserved=_capacity_value(_ModWebNodeSettingsFieldKey.RAM_RESERVED),
                                )
                            updated_font_sources: config.NodeFontSourceSettings | None = None
                            if can_edit_title_fonts:
                                updated_font_sources = config.NodeFontSourceSettings(
                                    google_font_urls=config.normalise_google_font_source_urls(
                                        _value_as_text(google_font_urls_input)
                                    )
                                )
                            disk_preferences: config.PersistedDiskPreferences | None = None
                            if (
                                can_edit_disks
                                and initial_disk_settings is not None
                                and initial_disk_settings.disks
                            ):
                                if primary_disk_select is None or secondary_disk_select is None:
                                    raise RuntimeError("Node disk selection controls are unavailable.")
                                disk_preferences = self._build_node_disk_preferences(
                                    initial_settings=initial_disk_settings,
                                    selected_activity_mounts=tuple(
                                        disk.mountpoint
                                        for disk in initial_disk_settings.disks
                                        if _value_as_bool(disk_activity_checkboxes[disk.mountpoint])
                                    ),
                                    primary_choice=_value_as_text(primary_disk_select),
                                    secondary_choice=_value_as_text(secondary_disk_select),
                                    label_values={
                                        mountpoint: _value_as_text(label_input)
                                        for mountpoint, label_input in disk_label_inputs.items()
                                    },
                                )
                            app_installer_settings: config.AppInstallerSettings | None = None
                            if can_edit_app_installer:
                                if (
                                    app_installer_enabled_checkbox is None
                                    or app_installer_allowed_apps_select is None
                                ):
                                    raise RuntimeError("App installer controls are unavailable.")
                                if initial_app_installer_settings is None:
                                    raise RuntimeError("App installer settings are unavailable.")
                                selected_scopes: list[str] = []
                                app_installs_enabled = _value_as_bool(app_installer_enabled_checkbox)
                                if app_installs_enabled:
                                    raw_allowed_scopes = _value_as_object(app_installer_allowed_apps_select)
                                    if not isinstance(raw_allowed_scopes, list):
                                        raise ValueError("Choose allowed apps from the list.")
                                    for raw_scope in cast(list[object], raw_allowed_scopes):
                                        if not isinstance(raw_scope, str):
                                            raise ValueError("Choose allowed apps from the list.")
                                        selected_scopes.append(raw_scope)
                                app_installer_settings = self._build_app_installer_settings(
                                    initial_settings=initial_app_installer_settings,
                                    app_installs_enabled=app_installs_enabled,
                                    selected_scopes=tuple(selected_scopes),
                                )
                        except (TypeError, ValueError) as xcp:
                            ui.notify(str(xcp), type="negative")
                            return
                        if save_button is None:
                            raise RuntimeError("Node properties save control is unavailable.")
                        save_button.disable()
                        try:
                            result_messages: list[str] = []
                            if updated_font_sources is not None:
                                font_source_result = await self._update_node_font_sources(
                                    node_name=node.node_name,
                                    user=user,
                                    settings=updated_font_sources,
                                )
                                result_messages.append(font_source_result.message)
                            if capacity is not None:
                                capacity_result = await self._update_node_capacity(
                                    node_name=node.node_name,
                                    user=user,
                                    capacity=capacity,
                                )
                                result_messages.append(capacity_result.message)
                            if app_installer_settings is not None:
                                app_installer_result = await self._update_app_installer_settings(
                                    node_name=node.node_name,
                                    user=user,
                                    settings=app_installer_settings,
                                )
                                result_messages.append(app_installer_result.message)
                            if disk_preferences is not None:
                                disk_result = await self._update_node_disk_settings(
                                    node_name=node.node_name,
                                    user=user,
                                    preferences=disk_preferences,
                                )
                                result_messages.append(disk_result.message)
                            if not result_messages:
                                raise RuntimeError("No node property changes are available.")
                        except Exception as xcp:
                            log.warning("Node properties update failed: node=%s error=%s", node.node_name, xcp)
                            ui.notify(f"Node properties update failed: {xcp}", type="negative")
                            save_button.enable()
                            return
                        ui.notify(" ".join(result_messages), type="positive")
                        self._guarded_reload(ui=ui)

                    if can_save_properties:
                        with ui.row().classes("w-full justify-end"):
                            save_button = ui.button("Save", on_click=_save_properties).classes("mod-list-button")

    def _render_node_system_discord_settings(
        self,
        *,
        ui: ModWebUi,
        node: ModWebNodeLink,
        user: ModWebUser,
        initial_settings: config.DiscordSettings | None,
        initial_system_capabilities: NodeSystemCapabilities | None,
    ) -> None:
        with ui.card().classes("mod-card w-full"):
            with ui.column().classes("w-full gap-4 p-4"):
                with ui.column().classes("gap-0"):
                    ui.label("Discord Activity").classes("text-lg font-black mod-title-small")
                    ui.label(
                        "Configure how this node presents its Discord activity. Settings are retained when activity is offline."
                    ).classes("mod-subtitle text-xs")

                if initial_system_capabilities is None:
                    ui.label("Discord settings are unavailable. Reload the page to try again.").classes(
                        "mod-subtitle text-sm"
                    )
                    return
                if not initial_system_capabilities.supports_discord_settings:
                    ui.label("This node does not expose Discord activity settings.").classes("mod-subtitle text-sm")
                    return
                if initial_settings is None:
                    ui.label("Discord settings could not be loaded. Reload the page to try again.").classes(
                        "mod-subtitle text-sm"
                    )
                    return

                activity_settings = initial_settings.activity
                can_edit_refresh_rate = self._user_has_level(user, Power_Level.root)
                available_fields_text = config.format_discord_activity_fields(config.DiscordActivityField)

                with ui.column().classes("mod-app-details-section"):
                    ui.label("Activity Status").classes("mod-stat-label")
                    ui.label(
                        f"Available segments: {available_fields_text}. Use a comma-separated order.",
                    ).classes("mod-subtitle text-xs")
                    fallback_text_input = (
                        ui.input("Fallback text", value=activity_settings.fallback_text)
                        .props("filled square dense clearable hide-bottom-space color=accent maxlength=80")
                        .classes("mod-app-details-field")
                    )
                    with ui.row().classes("w-full gap-2 flex-wrap"):
                        refresh_interval_input = (
                            ui.input(
                                "Tick duration",
                                value=str(activity_settings.refresh_interval_seconds),
                            )
                            .props(
                                "filled square dense hide-bottom-space color=accent "
                                "type=number inputmode=numeric step=1 min=1 max=60"
                            )
                            .classes("mod-app-details-field mod-app-details-point-field")
                        )
                        units_per_app_input = (
                            ui.input(
                                "Ticks per app",
                                value=str(activity_settings.units_per_app),
                            )
                            .props(
                                "filled square dense hide-bottom-space color=accent "
                                "type=number inputmode=numeric step=1 min=1 max=20"
                            )
                            .classes("mod-app-details-field mod-app-details-point-field")
                        )
                        alt_text_percentage_input = (
                            ui.input(
                                "Alt-text percentage",
                                value=str(activity_settings.alt_text_percentage),
                            )
                            .props(
                                "filled square dense hide-bottom-space color=accent "
                                "type=number inputmode=numeric step=1 min=0 max=100"
                            )
                            .classes("mod-app-details-field mod-app-details-point-field")
                        )
                    if not can_edit_refresh_rate:
                        refresh_interval_input.disable()
                    with ui.row().classes("w-full gap-2 flex-wrap"):
                        prefix_input = (
                            ui.input("Prefix", value=activity_settings.prefix)
                            .props("filled square dense clearable hide-bottom-space color=accent maxlength=40")
                            .classes("mod-app-details-field")
                        )
                        separator_input = (
                            ui.input("Separator", value=activity_settings.separator)
                            .props("filled square dense clearable hide-bottom-space color=accent maxlength=16")
                            .classes("mod-app-details-field")
                        )
                    suffix_input = (
                        ui.input("Suffix", value=activity_settings.suffix)
                        .props("filled square dense clearable hide-bottom-space color=accent maxlength=40")
                        .classes("mod-app-details-field")
                    )
                    field_order_input = (
                        ui.input(
                            "Segment order",
                            value=config.format_discord_activity_fields(activity_settings.fields),
                        )
                        .props("filled square dense hide-bottom-space color=accent")
                        .classes("mod-app-details-field")
                    )

                def _parse_required_int_setting(*, raw_value: str, field_label: str) -> int:
                    value = raw_value.strip()
                    if not value:
                        raise ValueError(f"{field_label} must not be empty.")
                    try:
                        return int(value)
                    except ValueError as xcp:
                        raise ValueError(f"{field_label} must be a whole number.") from xcp

                async def _save_discord_settings(_: object | None = None) -> None:
                    try:
                        refresh_interval_seconds = (
                            activity_settings.refresh_interval_seconds
                            if not can_edit_refresh_rate
                            else _parse_required_int_setting(
                                raw_value=_value_as_text(refresh_interval_input),
                                field_label="Tick duration",
                            )
                        )
                        settings = config.DiscordSettings(
                            activity=config.DiscordActivitySettings(
                                fallback_text=_value_as_text(fallback_text_input).strip(),
                                prefix=_value_as_text(prefix_input),
                                separator=_value_as_text(separator_input),
                                suffix=_value_as_text(suffix_input),
                                refresh_interval_seconds=refresh_interval_seconds,
                                units_per_app=_parse_required_int_setting(
                                    raw_value=_value_as_text(units_per_app_input),
                                    field_label="Ticks per app",
                                ),
                                alt_text_percentage=_parse_required_int_setting(
                                    raw_value=_value_as_text(alt_text_percentage_input),
                                    field_label="Alt-text percentage",
                                ),
                                fields=config.parse_discord_activity_fields(
                                    _value_as_text(field_order_input),
                                    source="Discord activity field order",
                                ),
                            )
                        )
                    except (TypeError, ValueError) as xcp:
                        ui.notify(str(xcp), type="negative")
                        return
                    save_button.disable()
                    try:
                        result = await self._update_discord_settings(
                            node_name=node.node_name,
                            user=user,
                            settings=settings,
                        )
                    except Exception as xcp:
                        log.warning("Discord settings update failed: node=%s error=%s", node.node_name, xcp)
                        ui.notify(f"Discord settings update failed: {xcp}", type="negative")
                        save_button.enable()
                        return
                    ui.notify(result.message, type="positive")
                    self._guarded_reload(ui=ui)

                with ui.row().classes("w-full justify-end"):
                    save_button = ui.button("Save", on_click=_save_discord_settings).classes("mod-list-button")

    def _render_node_system_actions(
        self,
        *,
        ui: ModWebUi,
        node: ModWebNodeLink,
        user: ModWebUser,
        initial_restart_schedules: NodeRestartScheduleState | None,
        initial_restart_state: NodeRestartState | None,
        initial_system_capabilities: NodeSystemCapabilities | None,
    ) -> None:
        action_buttons: list[Button] = []
        from nicegui.context import context as nicegui_context

        action_client = nicegui_context.client
        actions_closed = False

        def _close_actions() -> None:
            nonlocal actions_closed
            actions_closed = True

        self._register_client_cleanup(ui=ui, cleanup=_close_actions)

        def _notify_error(message: str, *, multi_line: bool = False) -> None:
            if actions_closed:
                return
            with action_client:
                ui.notify(message, type="negative", multi_line=multi_line)

        def _notify_success(message: str) -> None:
            if actions_closed:
                return
            with action_client:
                ui.notify(message, type="positive")

        def _notify_scheduled(message: str) -> None:
            if actions_closed:
                return
            with action_client:
                ui.notify(message, type="info")

        def _create_confirm_handler(
            *,
            spec: _ModWebSystemActionSpec,
            dialog: Dialog,
            auto_restart_running_apps_checkbox: Checkbox | None,
            silent_checkbox: Checkbox | None,
        ) -> Callable[[], Awaitable[None]]:
            async def _confirm() -> None:
                for action_button in action_buttons:
                    action_button.disable()
                try:
                    result = await self._remote_node_system_action_async(
                        node,
                        spec.action,
                        (
                            _value_as_bool(auto_restart_running_apps_checkbox)
                            if auto_restart_running_apps_checkbox is not None
                            else False
                        ),
                        _value_as_bool(silent_checkbox) if silent_checkbox is not None else False,
                        user,
                    )
                except Exception as xcp:
                    if actions_closed:
                        return
                    for action_button in action_buttons:
                        action_button.enable()
                    _notify_error(f"Unable to schedule {spec.title.lower()}: {xcp}", multi_line=True)
                    return
                if actions_closed:
                    return
                dialog.close()
                _notify_scheduled(result.message)

            return _confirm

        with ui.card().classes("mod-card w-full"):
            with ui.column().classes("w-full gap-4 p-4"):
                with ui.column().classes("mod-system-danger-zone w-full gap-4 p-4"):
                    ui.label("Root actions").classes("text-lg font-black mod-title-small")
                    ui.label("These actions affect the whole node.").classes("mod-subtitle text-xs")
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        for spec in _SYSTEM_ACTION_SPECS:
                            if initial_system_capabilities is None or not initial_system_capabilities.supports(
                                spec.action
                            ):
                                continue
                            dialog = ui.dialog()
                            with dialog:
                                with ui.card().classes("mod-card mod-dialog-card"):
                                    with ui.column().classes("w-full gap-4 p-5"):
                                        ui.label(f"{spec.title}?").classes("text-xl font-black mod-title-small")
                                        ui.label(node.label).classes("mod-subtitle text-sm")
                                        auto_restart_running_apps_checkbox: Checkbox | None = None
                                        if initial_system_capabilities.supports_app_auto_restart:
                                            with ui.column().classes("gap-1"):
                                                auto_restart_running_apps_checkbox = (
                                                    ui.checkbox(
                                                        "Auto-restart running apps",
                                                        value=True,
                                                    )
                                                    .props("dense color=accent")
                                                    .classes("mod-app-details-toggle mod-system-auto-restart-toggle")
                                                )
                                                ui.label("Start apps that were running before this action.").classes(
                                                    "mod-subtitle text-xs"
                                                )
                                        silent_checkbox: Checkbox | None = None
                                        if initial_system_capabilities.supports_silent_restart:
                                            with ui.column().classes("gap-1"):
                                                silent_checkbox = (
                                                    ui.checkbox("Silent", value=False)
                                                    .props("dense color=accent")
                                                    .classes("mod-app-details-toggle mod-system-silent-toggle")
                                                )
                                                ui.label("Suppress the normal restart notice.").classes(
                                                    "mod-subtitle text-xs"
                                                )
                                        with ui.row().classes("w-full justify-end gap-2"):
                                            ui.button("Cancel", on_click=dialog.close).classes(
                                                "mod-list-button secondary"
                                            )
                                            confirm_button = ui.button(spec.button_label).classes(
                                                "mod-list-button danger"
                                            )
                                            action_buttons.append(confirm_button)
                                            confirm_button.on(
                                                "click",
                                                _create_confirm_handler(
                                                    spec=spec,
                                                    dialog=dialog,
                                                    auto_restart_running_apps_checkbox=(
                                                        auto_restart_running_apps_checkbox
                                                    ),
                                                    silent_checkbox=silent_checkbox,
                                                ),
                                            )
                            open_button = ui.button(spec.button_label, on_click=dialog.open).classes(
                                "mod-list-button danger"
                            )
                            action_buttons.append(open_button)

                ui.label("Restart schedules").classes(
                    "mod-system-schedule-section-title text-base font-black mod-title-small"
                )
                if initial_restart_schedules is None:
                    ui.label("Unavailable").classes("mod-subtitle text-sm")
                    return
                restart_state_labels: list[tuple[Label, str, int, str]] = []
                if initial_restart_state is not None:
                    bot_kind = initial_restart_state.process.kind.value
                    bot_timestamp = initial_restart_state.process.timestamp
                    bot_client_label = ui.label(f"Bot: loading… [{bot_kind}]").classes(_RESTART_STATE_LINE_CLASSES)
                    ui.label(
                        f"{_RESTART_STATE_TIMEZONE_LABEL} · "
                        f"{_format_restart_timestamp(bot_timestamp, _RESTART_STATE_TIMEZONE)}"
                    ).classes(_RESTART_STATE_LINE_CLASSES)
                    restart_state_labels.append((bot_client_label, "Bot", bot_timestamp, bot_kind))
                    if initial_restart_state.voice is not None:
                        voice_kind = initial_restart_state.voice.kind.value
                        voice_timestamp = initial_restart_state.voice.timestamp
                        voice_client_label = ui.label(f"Voice: loading… [{voice_kind}]").classes(
                            _RESTART_STATE_LINE_CLASSES
                        )
                        ui.label(
                            f"{_RESTART_STATE_TIMEZONE_LABEL} · "
                            f"{_format_restart_timestamp(voice_timestamp, _RESTART_STATE_TIMEZONE)}"
                        ).classes(_RESTART_STATE_LINE_CLASSES)
                        restart_state_labels.append((voice_client_label, "Voice", voice_timestamp, voice_kind))
                def _schedule_status(entry: NodeRestartScheduleEntry) -> str:
                    if not entry.enabled:
                        return "Off"
                    interval = MaintenanceService.format_interval_minutes(entry.interval_minutes)
                    return f"Every {interval}"

                async def _set_client_restart_time(
                    label: Label,
                    timestamp: int | None,
                    *,
                    prefix: str = "",
                    suffix: str = "",
                ) -> None:
                    if actions_closed:
                        return
                    if timestamp is None:
                        label.set_text(f"{prefix}—{suffix}")
                        return
                    script = (
                        f"const date = new Date({timestamp * 1000});"
                        "const dateTime = new Intl.DateTimeFormat(undefined, {"
                        "weekday: 'short', day: '2-digit', month: 'short', year: 'numeric', "
                        "hour: '2-digit', minute: '2-digit', hourCycle: 'h23'"
                        "}).format(date);"
                        "const timezonePart = new Intl.DateTimeFormat(undefined, {timeZoneName: 'short'})"
                        ".formatToParts(date).find(part => part.type === 'timeZoneName');"
                        "return `${dateTime} [${timezonePart?.value ?? 'local'}]`;"
                    )
                    try:
                        formatted = await cast(Awaitable[object], ui.run_javascript(script))
                    except Exception:
                        if actions_closed:
                            return
                        label.set_text(f"{prefix}unavailable{suffix}")
                        return
                    if actions_closed:
                        return
                    label.set_text(f"{prefix}{formatted}{suffix}")

                for label, restart_label, timestamp, restart_kind in restart_state_labels:
                    ui.timer(
                        0.01,
                        lambda label=label, restart_label=restart_label, timestamp=timestamp, restart_kind=restart_kind: (
                            _set_client_restart_time(
                                label,
                                timestamp,
                                prefix=f"{restart_label}: ",
                                suffix=f" [{restart_kind}]",
                            )
                        ),
                        once=True,
                    )

                def _set_schedule_display(
                    entry: NodeRestartScheduleEntry,
                    *,
                    status_label: Label,
                    timezone_labels: dict[str, Label],
                    client_label: Label,
                ) -> None:
                    status_label.set_text(_schedule_status(entry))
                    for timezone_label, timezone_name in _RESTART_DISPLAY_TIMEZONES:
                        value = (
                            "—"
                            if entry.next_restart_timestamp is None
                            else _format_restart_timestamp(entry.next_restart_timestamp, timezone_name)
                        )
                        timezone_labels[timezone_name].set_text(f"{timezone_label} · {value}")
                    ui.timer(
                        0.01,
                        lambda: _set_client_restart_time(client_label, entry.next_restart_timestamp),
                        once=True,
                    )

                schedules_by_target: dict[RestartTarget, NodeRestartScheduleEntry] = {
                    entry.target: entry for entry in initial_restart_schedules.schedules
                }

                def _set_schedule_buttons_busy(
                    *,
                    controls: _RestartScheduleControls,
                    busy: bool,
                ) -> None:
                    if busy:
                        controls.save_button.disable()
                        controls.skip_button.disable()
                        controls.disable_button.disable()
                        return
                    controls.save_button.enable()
                    controls.disable_button.enable()
                    if schedules_by_target[controls.target].enabled:
                        controls.skip_button.enable()
                    else:
                        controls.skip_button.disable()

                async def _run_schedule_mutation(
                    *,
                    controls: _RestartScheduleControls,
                    action: Callable[[], Awaitable[NodeRestartScheduleState]],
                    error_prefix: str,
                    success_message: Callable[[NodeRestartScheduleEntry], str],
                    update_interval_inputs: bool = False,
                ) -> None:
                    _set_schedule_buttons_busy(controls=controls, busy=True)
                    try:
                        state = await action()
                    except Exception as xcp:
                        if actions_closed:
                            return
                        _set_schedule_buttons_busy(controls=controls, busy=False)
                        _notify_error(f"{error_prefix}: {xcp}", multi_line=True)
                        return
                    if actions_closed:
                        return
                    entry = next((item for item in state.schedules if item.target is controls.target), None)
                    if entry is None:
                        _set_schedule_buttons_busy(controls=controls, busy=False)
                        _notify_error("The node returned no schedule for this target.", multi_line=True)
                        return
                    schedules_by_target[controls.target] = entry
                    if update_interval_inputs:
                        days, hours, minutes = _restart_interval_parts(entry.interval_minutes)
                        controls.days_input.set_value(str(days))
                        controls.hours_input.set_value(_format_restart_hours_input(hours, minutes))
                    _set_schedule_display(
                        entry,
                        status_label=controls.status_label,
                        timezone_labels=controls.timezone_labels,
                        client_label=controls.client_time_label,
                    )
                    _set_schedule_buttons_busy(controls=controls, busy=False)
                    _notify_success(success_message(entry))

                for target, initial_entry in schedules_by_target.items():
                    initial_days, initial_hours, initial_minutes = _restart_interval_parts(
                        initial_entry.interval_minutes
                    )
                    initial_hours_input = _format_restart_hours_input(initial_hours, initial_minutes)
                    initial_anchor_timestamp = initial_entry.anchor_timestamp or initial_entry.next_restart_timestamp
                    if initial_anchor_timestamp is None:
                        initial_anchor_timestamp = int(datetime.now().timestamp()) + initial_entry.interval_minutes * 60
                    initial_anchor_at = datetime.fromtimestamp(initial_anchor_timestamp, ZoneInfo("UTC"))
                    initial_anchor_weekday = _RESTART_WEEKDAYS[initial_anchor_at.weekday()].value
                    initial_anchor_time = initial_anchor_at.strftime("%H:%M")
                    with ui.column().classes("mod-system-schedule-row w-full gap-3"):
                        with ui.row().classes("w-full items-start justify-between gap-4"):
                            with ui.column().classes("gap-1"):
                                ui.label(target.value.title()).classes("font-black mod-title-small")
                                status_label = ui.label(_schedule_status(initial_entry)).classes("mod-subtitle text-xs")
                            with ui.row().classes("gap-2"):
                                save_button = ui.button("Save").classes("mod-list-button")
                                skip_button = ui.button("Skip").classes("mod-list-button secondary")
                                disable_button = ui.button("Disable").classes(
                                    "mod-list-button secondary mod-system-schedule-disable"
                                )
                                if not initial_entry.enabled:
                                    skip_button.disable()

                        with ui.row().classes("mod-system-schedule-controls w-full gap-2"):
                            days_input = ui.input("Days", value=str(initial_days)).props(
                                f"{_RESTART_SCHEDULE_FIELD_PROPS} type=number min=0 max=7 step=1"
                            ).classes("w-full mod-system-schedule-field")
                            hours_input = ui.input(
                                "Hours",
                                value=initial_hours_input,
                                placeholder="H or H:MM",
                            ).props(
                                f"{_RESTART_SCHEDULE_FIELD_PROPS} maxlength=5 inputmode=text"
                            ).classes("w-full mod-system-schedule-field")
                            weekday_select = ui.select(
                                _RESTART_WEEKDAY_OPTIONS,
                                value=initial_anchor_weekday,
                                label="Anchor day",
                            ).props(
                                f"{_RESTART_SCHEDULE_FIELD_PROPS} "
                                "options-dark popup-content-class=mod-setting-menu"
                            ).classes("w-full mod-system-schedule-field mod-system-schedule-weekday")
                            anchor_time_input = ui.input("Anchor time", value=initial_anchor_time).props(
                                f"{_RESTART_SCHEDULE_FIELD_PROPS} "
                                "mask=##:## maxlength=5 inputmode=numeric placeholder=HH:MM"
                            ).classes("w-full mod-system-schedule-field mod-system-schedule-time")
                            timezone_select = ui.select(
                                _RESTART_TIMEZONE_OPTIONS,
                                value="UTC",
                                label="Anchor timezone",
                            ).props(
                                f"{_RESTART_SCHEDULE_FIELD_PROPS} "
                                "options-dark popup-content-class=mod-setting-menu"
                            ).classes("w-full mod-system-schedule-field mod-system-schedule-timezone")

                        with ui.row().classes("w-full items-baseline gap-1 flex-wrap"):
                            ui.label("Next restart:").classes("text-xs font-black mod-title-small")
                            client_time_label = ui.label("loading…").classes("mod-subtitle text-xs")
                        timezone_labels: dict[str, Label] = {}
                        with ui.grid(columns=2).classes("w-full gap-x-6 gap-y-1"):
                            for timezone_label, timezone_name in _RESTART_DISPLAY_TIMEZONES:
                                value = (
                                    "—"
                                    if initial_entry.next_restart_timestamp is None
                                    else _format_restart_timestamp(
                                        initial_entry.next_restart_timestamp,
                                        timezone_name,
                                    )
                                )
                                timezone_labels[timezone_name] = ui.label(
                                    f"{timezone_label} · {value}"
                                ).classes("mod-subtitle text-xs")

                        controls = _RestartScheduleControls(
                            target=target,
                            days_input=days_input,
                            hours_input=hours_input,
                            weekday_select=weekday_select,
                            anchor_time_input=anchor_time_input,
                            timezone_select=timezone_select,
                            status_label=status_label,
                            timezone_labels=timezone_labels,
                            client_time_label=client_time_label,
                            save_button=save_button,
                            skip_button=skip_button,
                            disable_button=disable_button,
                        )
                        _set_schedule_display(
                            initial_entry,
                            status_label=status_label,
                            timezone_labels=timezone_labels,
                            client_label=client_time_label,
                        )

                        async def _save_schedule(
                            schedule_controls: _RestartScheduleControls = controls,
                        ) -> None:
                            try:
                                days = int(_value_as_text(schedule_controls.days_input))
                            except ValueError:
                                _notify_error("Use a whole number of days.")
                                return
                            try:
                                hours, minutes = _parse_restart_hours_input(
                                    _value_as_text(schedule_controls.hours_input)
                                )
                                interval_minutes = _restart_interval_from_parts(
                                    days=days,
                                    hours=hours,
                                    minutes=minutes,
                                )
                            except ValueError as xcp:
                                _notify_error(str(xcp))
                                return

                            async def _save() -> NodeRestartScheduleState:
                                timezone_name = _value_as_text(schedule_controls.timezone_select)
                                if timezone_name == _CLIENT_TIMEZONE_VALUE:
                                    raw_timezone = await cast(
                                        Awaitable[object],
                                        ui.run_javascript("return Intl.DateTimeFormat().resolvedOptions().timeZone;"),
                                    )
                                    if not isinstance(raw_timezone, str) or not raw_timezone:
                                        raise ValueError("The browser did not provide a timezone.")
                                    timezone_name = raw_timezone
                                anchor_timestamp = _restart_anchor_timestamp(
                                    _RestartWeekday(_value_as_text(schedule_controls.weekday_select)),
                                    _value_as_text(schedule_controls.anchor_time_input),
                                    timezone_name,
                                )
                                return await self._remote_update_restart_schedule_async(
                                    node,
                                    schedule_controls.target,
                                    interval_minutes,
                                    anchor_timestamp,
                                    user,
                                )

                            await _run_schedule_mutation(
                                controls=schedule_controls,
                                action=_save,
                                error_prefix="Unable to save schedule",
                                success_message=lambda entry: (
                                    "Schedule saved; near-term restart skipped."
                                    if entry.skipped_through_timestamp is not None
                                    else "Schedule saved."
                                ),
                                update_interval_inputs=True,
                            )

                        async def _disable_schedule(
                            schedule_controls: _RestartScheduleControls = controls,
                        ) -> None:
                            await _run_schedule_mutation(
                                controls=schedule_controls,
                                action=lambda: self._remote_update_restart_schedule_async(
                                    node, schedule_controls.target, None, None, user
                                ),
                                error_prefix="Unable to disable schedule",
                                success_message=lambda _: "Schedule disabled.",
                            )

                        async def _skip_schedule(
                            schedule_controls: _RestartScheduleControls = controls,
                        ) -> None:
                            await _run_schedule_mutation(
                                controls=schedule_controls,
                                action=lambda: self._remote_skip_restart_schedule_async(
                                    node, schedule_controls.target, user
                                ),
                                error_prefix="Unable to skip restart",
                                success_message=lambda _: "Next restart skipped.",
                            )

                        save_button.on("click", _save_schedule)
                        skip_button.on("click", _skip_schedule)
                        disable_button.on("click", _disable_schedule)

    @staticmethod
    def _node_display_subtitle(*, label: str, node_name: str) -> str | None:
        if label.strip().casefold() == node_name.strip().casefold():
            return None
        return node_name

    def _home_node_display_label(self, node: ModWebNodeLink) -> str:
        bot = self._mod_web_bot()
        if bot is not None:
            user_id = self._node_bot_user_id(node_name=node.node_name, bot=bot)
            if user_id is not None:
                cached_member = bot.cache.get_member(config.DISCORD_GUILD, user_id)
                nickname = getattr(cached_member, "nickname", None)
                if isinstance(nickname, str) and nickname.strip():
                    return nickname.strip()
        snapshot = self._known_bot_snapshot_for_node(node_name=node.node_name)
        if snapshot is None:
            return node.label
        user_id = int(snapshot.profile.id)
        nickname = identity.Name_Cache().primary_guild_nickname(user_id)
        return nickname or node.label

    def _home_node_display_subtitle(self, *, node: ModWebNodeLink, display_label: str) -> str | None:
        if display_label.strip().casefold() != node.label.strip().casefold():
            return node.label
        return self._node_display_subtitle(label=node.label, node_name=node.node_name)

    @staticmethod
    def _bot_avatar_uri_fallback() -> str:
        resource_avatar_uri: str | None = mod_web_avatars._user_avatar_icon_data_uri(Power_Level.user)
        if resource_avatar_uri is not None:
            return resource_avatar_uri
        return mod_web_avatars._user_avatar_fallback_svg_data_uri(Power_Level.user)

    @staticmethod
    def _avatar_url_text(candidate: object | None) -> str | None:
        if candidate is None:
            return None
        for method_name in ("make_guild_avatar_url", "make_avatar_url"):
            avatar_factory = getattr(candidate, method_name, None)
            if not callable(avatar_factory):
                continue
            avatar_url = avatar_factory()
            if avatar_url is not None:
                return str(avatar_url)
        display_avatar_url = getattr(candidate, "display_avatar_url", None)
        if display_avatar_url is None:
            return None
        return str(display_avatar_url)

    def _node_bot_avatar_uri(self, *, node_name: str) -> str:
        bot = self._mod_web_bot()
        if bot is not None:
            target_user_id: int | None = self._node_bot_user_id(node_name=node_name, bot=bot)
            if target_user_id is not None:
                if node_name.casefold() == config.MOD_WEB_SERVER.node_name.casefold():
                    avatar_uri = self._avatar_url_text(bot.get_me())
                    if avatar_uri is not None:
                        return avatar_uri
                cached_user = bot.cache.get_user(target_user_id)
                avatar_uri = self._avatar_url_text(cached_user)
                if avatar_uri is not None:
                    return avatar_uri
                cached_member = bot.cache.get_member(config.DISCORD_GUILD, target_user_id)
                avatar_uri = self._avatar_url_text(cached_member)
                if avatar_uri is not None:
                    return avatar_uri
        snapshot = self._known_bot_snapshot_for_node(node_name=node_name)
        if snapshot is not None and snapshot.features.presentation is not None:
            avatar_uri = snapshot.features.presentation.avatar_uri
            if avatar_uri is not None:
                return avatar_uri
        return self._bot_avatar_uri_fallback()

    def _node_bot_avatar_markup(self, *, node_name: str, display_name: str, extra_class: str) -> str:
        avatar_alt = escape(f"{display_name} bot avatar", quote=True)
        avatar_uri = self._node_bot_avatar_uri(node_name=node_name)
        return (
            "<img"
            f' class="mod-user-avatar {escape(extra_class, quote=True)}" src="{escape(avatar_uri, quote=True)}"'
            f' alt="{avatar_alt}" loading="lazy" referrerpolicy="no-referrer">'
        )

    def _home_section_avatar_markup(self, *, node_name: str, display_name: str) -> str:
        return self._node_bot_avatar_markup(
            node_name=node_name,
            display_name=display_name,
            extra_class="mod-home-section-avatar",
        )

    @staticmethod
    def _node_status_badge_text(section: ModWebNodeAppSection) -> str:
        if section.is_connecting:
            return f"{section.node.label}: Connecting"
        return f"{section.node.label}: {'Alive' if section.error is None else 'Down'}"

    @staticmethod
    def _node_capability_badges(
        *,
        app_links: tuple[ModWebAppLink, ...],
        unavailable_count: int = 0,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        badges: list[_ModWebBadgeSpec] = [
            _ModWebBadgeSpec(
                text=f"{sum(1 for app in app_links if app.supports_mods)} Modly",
                tone="purple",
            ),
            _ModWebBadgeSpec(
                text=f"{sum(1 for app in app_links if app.supports_saves)} Savely",
                tone="black",
            ),
            _ModWebBadgeSpec(
                text=f"{sum(1 for app in app_links if app.supports_configs)} Configy",
                tone="black",
            ),
            _ModWebBadgeSpec(
                text=f"{sum(1 for app in app_links if app.supports_console_actions)} Consolely",
                tone="black",
            ),
            _ModWebBadgeSpec(
                text=f"{sum(1 for app in app_links if app.supports_chat)} Chatty",
                tone="purple",
            ),
        ]
        if unavailable_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{unavailable_count} unavailable", tone="red"))
        return tuple(badges)

    @staticmethod
    def _app_count_badge(*, app_count: int) -> _ModWebBadgeSpec:
        return _ModWebBadgeSpec(text=str(app_count), tone="black", icon=_HOME_APPS_ICON, tooltip_text="Apps")

    @classmethod
    def _node_resource_point_badges(
        cls,
        node_summary: ModWebHomeNodeSummary | None,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        if node_summary is None or node_summary.system_summary is None:
            return ()
        return cls._system_resource_point_badges(node_summary.system_summary)

    @classmethod
    def _system_resource_point_badges(
        cls,
        system_summary: NodeSystemSummary,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        cpu_badge = cls._node_resource_point_badge(
            available_points=system_summary.cpu_points_available,
            capacity_points=system_summary.cpu_points_capacity,
            icon="speed",
            tooltip_text="CPU",
        )
        ram_badge = cls._node_resource_point_badge(
            available_points=system_summary.ram_points_available,
            capacity_points=system_summary.ram_points_capacity,
            icon="memory",
            tooltip_text="RAM",
        )
        return tuple(badge for badge in (cpu_badge, ram_badge) if badge is not None)

    @staticmethod
    def _node_resource_point_badge(
        *,
        available_points: int | None,
        capacity_points: int | None,
        icon: str,
        tooltip_text: str,
    ) -> _ModWebBadgeSpec | None:
        if available_points is None or capacity_points is None or capacity_points <= 0:
            return None
        if available_points <= 0:
            tone: BadgeTone = "red"
        elif available_points * 4 <= capacity_points:
            tone = "warn"
        else:
            tone = "black"
        return _ModWebBadgeSpec(text=f"{available_points}/{capacity_points}", tone=tone, icon=icon, tooltip_text=tooltip_text)

    @staticmethod
    def _home_node_badge_initial_text(section: ModWebNodeAppSection) -> str:
        if section.error is not None:
            return ModWebHomeMixin._node_status_badge_text(section)
        return f"{section.node.label}: ..."

    def _home_node_latency_badge_spec(
        self,
        *,
        badge_element: Element,
        text_element: Element,
        tooltip_element: Tooltip,
        section: ModWebNodeAppSection,
        extra_classes: str,
    ) -> _ModWebNodePresenceBadgeSpec | None:
        badge_element_id = getattr(badge_element, "id", None)
        text_element_id = getattr(text_element, "id", None)
        tooltip_element_id = getattr(tooltip_element, "id", None)
        if section.error is None and (not isinstance(badge_element_id, int) or not isinstance(text_element_id, int)):
            raise RuntimeError(f"Healthy node badge text element is missing its id: {section.node.node_name}")
        if not isinstance(badge_element_id, int) or not isinstance(text_element_id, int):
            return None
        pending_text = self._home_node_badge_initial_text(section)
        return _ModWebNodePresenceBadgeSpec(
            node_name=section.node.node_name,
            badge_element_id=badge_element_id,
            text_element_id=text_element_id,
            node_label=section.node.label,
            pending_text=pending_text,
            alive_text=f"{section.node.label}: Alive",
            down_text=f"{section.node.label}: Down",
            presence_stream_url=(
                section.node.presence_stream_url if section.node.is_current and section.error is None else None
            ),
            direct_latency_probe_url=(
                section.node.latency_probe_url if not section.node.is_current and section.error is None else None
            ),
            presence_health_url=(
                section.node.presence_health_url if section.node.is_current and section.error is None else None
            ),
            portal_node_latencies_url=(
                section.node.portal_node_latencies_url if section.node.is_current and section.error is None else None
            ),
            pending_class_name=ModWebUiHelpersMixin._badge_class_name(
                tone=self._node_status_badge_tone(section),
                extra_classes=extra_classes,
            ),
            healthy_class_name=ModWebUiHelpersMixin._badge_class_name(tone="black", extra_classes=extra_classes),
            unhealthy_class_name=ModWebUiHelpersMixin._badge_class_name(tone="red", extra_classes=extra_classes),
            tooltip_element_id=tooltip_element_id if isinstance(tooltip_element_id, int) else None,
            show_latency=section.error is None,
            tooltip_mode=self._home_node_badge_tooltip_mode(section),
        )

    def _home_node_badge_tooltip_mode(self, section: ModWebNodeAppSection) -> Literal["basic", "discord", "portal"]:
        if self._node_is_portal(section.node):
            return "portal"
        if self._node_has_discord_bot(section.node):
            return "discord"
        return "basic"

    @classmethod
    def _run_home_node_latency_badges_javascript(
        cls,
        *,
        ui: ModWebUi,
        badge_specs: tuple[_ModWebNodePresenceBadgeSpec, ...],
    ) -> None:
        ModWebUiHelpersMixin._run_node_presence_badges_javascript(
            ui=ui,
            badge_specs=badge_specs,
            controller_key="modWebHomeNodeLatency",
        )

    @classmethod
    def _home_node_latency_badges_javascript(
        cls,
        badge_specs: tuple[_ModWebNodePresenceBadgeSpec, ...],
    ) -> str:
        return ModWebUiHelpersMixin._node_presence_badges_javascript(
            badge_specs=badge_specs,
            controller_key="modWebHomeNodeLatency",
        )

    @staticmethod
    def _node_status_badge_tone(section: ModWebNodeAppSection) -> BadgeTone:
        if section.is_connecting:
            return "warn"
        if section.error is not None:
            return "red"
        return "black"

    def _render_home_node_status_badge(
        self,
        *,
        ui: ModWebUi,
        section: ModWebNodeAppSection,
        on_click: Callable[[object | None], object] | None,
        extra_classes: str,
    ) -> tuple[Element, Label, Tooltip]:
        badge_text = self._home_node_badge_initial_text(section)
        badge = ui.element("span").classes(self._badge_class_name(tone=self._node_status_badge_tone(section), extra_classes=extra_classes))
        if on_click is not None:
            badge.on("click", on_click)
        with badge:
            tooltip = ui.tooltip(badge_text).classes("whitespace-pre-line")
            text_label = ui.label(badge_text).classes("mod-home-node-status-badge-text")
        return badge, text_label, tooltip

    @staticmethod
    def _login_node_status_badge_text(status: ModWebNodeStatus) -> str:
        return f"{status.node.label}: {'Alive' if status.alive else 'Down'}"

    @staticmethod
    def _login_node_status_badge_tone(status: ModWebNodeStatus) -> BadgeTone:
        if not status.alive:
            return "red"
        return "black"

    def _render_app_card_content(
        self,
        *,
        ui: ModWebUi,
        app: ModWebAppLink,
        show_api_actions: bool = False,
    ) -> None:
        runtime_badge: _ModWebBadgeSpec | None = self._app_card_runtime_badge(app)
        with ui.row().classes("mod-app-card-shell w-full items-center justify-between gap-2 p-3 flex-wrap"):
            with ui.column().classes("mod-app-card-main min-w-0 gap-0"):
                title_label = ui.label(app.friendly).classes(self._app_card_title_classes(app))
                self._attach_text_tooltip(ui=ui, target=title_label, text=app.friendly)
            with ui.row().classes("mod-app-card-actions items-center justify-end gap-3 flex-wrap"):
                if runtime_badge is not None:
                    runtime_badge_classes = "mod-app-runtime-chip"
                    if app.runtime_changed:
                        runtime_badge_classes = f"{runtime_badge_classes} mod-app-runtime-chip-live"
                    runtime_badge_label = self._badge(
                        ui=ui,
                        text=runtime_badge.text,
                        tone=runtime_badge.tone,
                        extra_classes=runtime_badge_classes,
                    )
                    if app.runtime_fault is not None:
                        fault_lines = [app.runtime_fault.summary or app.runtime_fault.status_label]
                        if app.runtime_fault.remediation is not None:
                            fault_lines.append(f"Next step: {app.runtime_fault.remediation}")
                        self._attach_text_tooltip(
                            ui=ui,
                            target=runtime_badge_label,
                            text="\n".join(fault_lines),
                        )
                    else:
                        runtime_badge_tooltip_html: str | None = self._player_count_tooltip_html(
                            connected_player_names=app.connected_player_names,
                            fallback_text=(
                                runtime_badge.text
                                if runtime_badge.text
                                == self._player_count_snapshot_text(
                                    player_count=app.player_count,
                                    player_capacity=app.player_capacity,
                                )
                                else None
                            ),
                        )
                        if runtime_badge_tooltip_html is not None:
                            self._attach_html_tooltip(ui=ui, target=runtime_badge_label, html=runtime_badge_tooltip_html)
                with ui.row().classes("mod-app-card-badges items-center gap-3 flex-wrap"):
                    for badge in self._app_card_badges(app):
                        badge_target: str | None = self._app_card_badge_target(
                            app=app,
                            badge=badge,
                            show_api_actions=show_api_actions,
                        )
                        shift_target: str | None = (
                            self._app_list_view_url(app.chat_url, show_api_actions=show_api_actions)
                            if badge.tab_id == "chat" and app.chat_url is not None
                            else None
                        )
                        if badge_target is None:
                            self._badge(ui=ui, text=badge.text, tone=badge.tone)
                        else:
                            self._badge_link(
                                ui=ui,
                                text=badge.text,
                                tone=badge.tone,
                                url=badge_target,
                                shift_url=shift_target,
                                stop_propagation=True,
                                extra_classes="mod-app-card-tab-link",
                                tooltip_text=(
                                    f"Open {badge.text} section"
                                    if shift_target is None
                                    else f"Open {badge.text} section. Shift-click opens the chat popout."
                                ),
                            )
                api_actions: tuple[_ModWebLinkSpec, ...] | tuple[()] = (
                    self._app_card_api_actions(app) if show_api_actions else ()
                )
                if api_actions:
                    self._render_app_card_api_pill(ui=ui, actions=api_actions)
                open_corner = ui.element("span").classes("mod-app-card-open-corner")
                self._attach_text_tooltip(ui=ui, target=open_corner, text=f"Open {app.friendly}")

    def _app_card_badges(self, app: ModWebAppLink) -> tuple[_ModWebAppCardBadgeSpec, ...]:
        badges: list[_ModWebAppCardBadgeSpec] = []
        for tab in self._app_link_tabs(app):
            if tab.show_on_app_card:
                badges.append(
                    _ModWebAppCardBadgeSpec(
                        text=tab.label,
                        tone=tab.app_card_tone,
                        tab_id=tab.tab_id,
                    )
                )
            if tab.app_card_badge_handler_name is None:
                continue
            badge_handler = getattr(self, tab.app_card_badge_handler_name, None)
            if badge_handler is None:
                raise ValueError(f"Unknown app tab app-card badge handler: {tab.app_card_badge_handler_name}")
            badges.extend(badge_handler(app=app, tab=tab))
        return tuple(badges)

    @staticmethod
    def _blueprint_app_card_badges(
        *,
        app: ModWebAppLink,
        tab: "ModWebAppTabDefinition",
    ) -> tuple[_ModWebAppCardBadgeSpec, ...]:
        del app
        return (_ModWebAppCardBadgeSpec(text=tab.label, tone=tab.app_card_tone, tab_id=tab.tab_id),)

    def _app_card_badge_target(
        self,
        *,
        app: ModWebAppLink,
        badge: _ModWebAppCardBadgeSpec,
        show_api_actions: bool,
    ) -> str | None:
        if badge.tab_id is None or not app.url:
            return None
        base_url: str = self._app_list_view_url(app.url, show_api_actions=show_api_actions)
        return self._request_url_with_query_values(
            base_url,
            param_name=_APP_SECTION_QUERY_PARAM,
            values=(badge.tab_id,),
        )

    @staticmethod
    def _player_count_snapshot_text(*, player_count: int | None, player_capacity: int | None) -> str | None:
        if player_count is None or player_capacity is None:
            return None
        player_capacity_text: str | None = _format_player_capacity(player_capacity)
        if player_capacity_text is None:
            return None
        return f"{player_count} / {player_capacity_text}"

    @classmethod
    def _chat_player_count_badge(cls, app_stats: NodeAppRuntimeSummary | None) -> _ModWebBadgeSpec | None:
        if app_stats is None:
            return None
        player_snapshot_text: str | None = cls._player_count_snapshot_text(
            player_count=app_stats.player_count,
            player_capacity=app_stats.player_capacity,
        )
        if player_snapshot_text is None:
            return None
        if app_stats.player_count is None:
            raise RuntimeError("Player count unexpectedly missing for chat player badge.")
        return _ModWebBadgeSpec(
            text=player_snapshot_text,
            tone="purple" if app_stats.player_count > 0 else "grey",
        )

    @staticmethod
    def _set_badge_state(label: Label, text: str, tone: BadgeTone, *, extra_classes: str = "") -> None:
        label.set_text(text)
        label.classes(replace=f"{mod_web_badge_class(tone)} {extra_classes}".strip())
        label.style(remove="display: none;")

    @classmethod
    def _set_optional_badge_state(
        cls,
        label: Label,
        badge: _ModWebBadgeSpec | None,
        *,
        extra_classes: str = "",
    ) -> None:
        if badge is None:
            label.style(add="display: none;")
            return
        cls._set_badge_state(label, badge.text, badge.tone, extra_classes=extra_classes)

    @staticmethod
    def _app_card_runtime_badge(app: ModWebAppLink) -> _ModWebBadgeSpec | None:
        if app.transition_state is NodeAppTransitionState.STOPPING:
            return _ModWebBadgeSpec(text="Stopping", tone="warn")
        if app.transition_state is NodeAppTransitionState.STARTING:
            return _ModWebBadgeSpec(text="Starting", tone="purple")
        if app.running:
            player_snapshot_text: str | None = ModWebHomeMixin._player_count_snapshot_text(
                player_count=app.player_count,
                player_capacity=app.player_capacity,
            )
            if player_snapshot_text is not None:
                if app.player_count is None:
                    raise RuntimeError("Player count unexpectedly missing for runtime badge.")
                return _ModWebBadgeSpec(
                    text=player_snapshot_text,
                    tone="black",
                )
            return _ModWebBadgeSpec(text="Running", tone="black")
        if not app.enabled:
            return _ModWebBadgeSpec(text="Disabled", tone="red")
        if app.runtime_fault is not None:
            return _ModWebBadgeSpec(text=app.runtime_fault.status_label, tone="red")
        return None

    @staticmethod
    def _app_card_api_actions(app: ModWebAppLink) -> tuple[_ModWebLinkSpec, ...]:
        actions: list[_ModWebLinkSpec] = []
        if app.supports_mods:
            if app.api_url is None:
                raise ValueError("App mod support requires an api_url.")
            actions.append(_ModWebLinkSpec(label="Mods", url=app.api_url))
        elif app.api_url is not None:
            raise ValueError("Unexpected api_url for app without mod support.")
        if app.supports_configs:
            if app.configs_api_url is not None:
                actions.append(_ModWebLinkSpec(label="Configs", url=app.configs_api_url))
        elif app.configs_api_url is not None:
            raise ValueError("Unexpected configs_api_url for app without config support.")
        if app.supports_saves:
            if app.saves_api_url is None:
                raise ValueError("App save support requires a saves_api_url.")
            actions.append(_ModWebLinkSpec(label="Saves", url=app.saves_api_url))
        elif app.saves_api_url is not None:
            raise ValueError("Unexpected saves_api_url for app without save support.")
        if app.supports_settings:
            if app.settings_api_url is None:
                raise ValueError("App settings support requires a settings_api_url.")
            actions.append(_ModWebLinkSpec(label="Settings", url=app.settings_api_url))
        elif app.settings_api_url is not None:
            raise ValueError("Unexpected settings_api_url for app without settings support.")
        return tuple[_ModWebLinkSpec, ...](actions)

    def _render_app_card_api_pill(self, *, ui: ModWebUi, actions: tuple[_ModWebLinkSpec, ...]) -> None:
        with ui.element("div").classes("mod-app-card-api-pill"):
            for index, action in enumerate[_ModWebLinkSpec](actions):
                if index > 0:
                    ui.element("span").classes("mod-app-card-api-separator")
                ui.link(action.label, action.url).classes("mod-app-card-api-link").on(
                    "click",
                    js_handler="(event) => event.stopPropagation()",
                )

    @staticmethod
    def _attach_text_tooltip(*, ui: ModWebUi, target: "Element", text: str) -> None:
        if not hasattr(ui, "tooltip"):
            return
        with target:
            ui.tooltip(text)

    def _app_card_link_classes(self, app: ModWebAppLink) -> str:
        classes = "mod-card mod-app-card mod-app-card-link w-full"
        runtime_state_class: str | None = self._app_runtime_state_class(
            running=app.running,
            transition_state=app.transition_state,
            class_prefix="mod-app-card",
        )
        if runtime_state_class is not None:
            classes = f"{classes} {runtime_state_class}"
        if app.runtime_changed:
            classes = f"{classes} mod-app-card-live"
        if not app.enabled:
            return f"{classes} mod-app-card-disabled"
        if app.runtime_fault is not None:
            return f"{classes} mod-app-card-crashed"
        return classes

    @staticmethod
    def _app_card_link_style(app: ModWebAppLink) -> str:
        if app.color_hex is None:
            return ""
        return f"--mod-app-strip-color: {app.color_hex};"

    @staticmethod
    def _app_card_title_classes(app: ModWebAppLink) -> str:
        classes = "text-xl font-bold mod-title-small mod-app-card-title"
        if not app.enabled:
            return f"{classes} mod-app-card-title-disabled"
        return classes

    @staticmethod
    def _app_runtime_state(app: ModWebAppLink) -> _ModWebAppRuntimeState:
        return _ModWebAppRuntimeState(
            running=app.running,
            enabled=app.enabled,
            transition_state=app.transition_state,
            player_count=app.player_count,
            player_capacity=app.player_capacity,
            connected_player_names=app.connected_player_names,
            runtime_fault=app.runtime_fault,
        )

    @classmethod
    def _with_runtime_change_flag(cls, *, app: ModWebAppLink, previous_app: ModWebAppLink | None) -> ModWebAppLink:
        runtime_changed: bool = previous_app is not None and cls._app_runtime_state(
            previous_app
        ) != cls._app_runtime_state(app)
        return replace(app, runtime_changed=runtime_changed)

    @classmethod
    def _app_link_without_runtime_change_flag(cls, app: ModWebAppLink) -> ModWebAppLink:
        return replace(app, runtime_changed=False)

    @classmethod
    def _section_without_runtime_change_flags(cls, section: ModWebNodeAppSection) -> ModWebNodeAppSection:
        return replace(
            section,
            app_links=tuple[ModWebAppLink, ...](
                cls._app_link_without_runtime_change_flag(app) for app in section.app_links
            ),
        )

    @classmethod
    def _sections_equal_for_card_render(
        cls,
        left: tuple[ModWebNodeAppSection, ...],
        right: tuple[ModWebNodeAppSection, ...],
    ) -> bool:
        return tuple[ModWebNodeAppSection, ...](
            cls._section_without_runtime_change_flags(section) for section in left
        ) == tuple(cls._section_without_runtime_change_flags(section) for section in right)

    @classmethod
    def _mark_runtime_changes(
        cls,
        *,
        previous_apps: tuple[ModWebAppLink, ...],
        updated_apps: tuple[ModWebAppLink, ...],
    ) -> tuple[ModWebAppLink, ...]:
        previous_by_key: dict[tuple[str, str], ModWebAppLink] = {
            (app.node_name.casefold(), app.name.casefold()): app for app in previous_apps
        }
        return tuple[ModWebAppLink, ...](
            cls._with_runtime_change_flag(
                app=app,
                previous_app=previous_by_key.get((app.node_name.casefold(), app.name.casefold())),
            )
            for app in updated_apps
        )

    def _app_link_with_runtime(self, app: ModWebAppLink, app_stats: NodeAppRuntimeSummary) -> ModWebAppLink:
        updated_app: ModWebAppLink = replace(
            app,
            running=app_stats.running,
            enabled=app_stats.enabled,
            transition_state=app_stats.transition_state,
            player_count=app_stats.player_count,
            player_capacity=app_stats.player_capacity,
            connected_player_names=app_stats.connected_player_names,
            runtime_fault=app_stats.runtime_fault,
        )
        return self._app_link_with_tabs(ModWebHomeMixin._with_runtime_change_flag(app=updated_app, previous_app=app))

    def _model_with_runtime_state(
        self,
        model: ModWebBasePageModel,
        *,
        app_stats: NodeAppRuntimeSummary | None,
        app_start_blocked: bool,
        update_info: AppUpdateInfo | None | object = _KEEP_PAGE_MODEL_VALUE,
        update_status: AppUpdateStatus | None | object = _KEEP_PAGE_MODEL_VALUE,
    ) -> ModWebBasePageModel:
        next_update_info: AppUpdateInfo | None = (
            model.update_info if update_info is _KEEP_PAGE_MODEL_VALUE else cast(AppUpdateInfo | None, update_info)
        )
        next_update_status: AppUpdateStatus | None = (
            model.update_status
            if update_status is _KEEP_PAGE_MODEL_VALUE
            else cast(AppUpdateStatus | None, update_status)
        )
        return self._page_model_with_tabs(
            replace(
                model,
                app_stats=app_stats,
                app_start_blocked=app_start_blocked,
                update_info=next_update_info,
                update_status=next_update_status,
            )
        )

    async def _refresh_runtime_model(self, *, model: ModWebBasePageModel, user: ModWebUser) -> ModWebBasePageModel:
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        app_entry, app_stats, system_summary = await asyncio.gather(
            self._remote_app_entry_async(node, model.app_name, user),
            self._remote_app_runtime_summary_async(node, model.app_name, user),
            self._remote_node_system_summary_or_none_async(
                node,
                user,
                error_context="Remote mod web runtime model system summary failed",
            ),
        )
        return self._model_with_runtime_state(
            model,
            app_stats=app_stats,
            app_start_blocked=self._app_start_blocked_remote(
                app_name=model.app_name,
                app_stats=app_stats,
                start_blocked_app_ids=() if system_summary is None else system_summary.start_blocked_app_ids,
            ),
            update_info=app_entry.update_info,
            update_status=app_entry.update_status,
        )

    def _app_link_from_entry(self, *, entry: NodeAppEntry, user: ModWebUser, node_name: str) -> ModWebAppLink:
        color_hex = self._resolved_app_color_hex(
            app_name=entry.name,
            scope=entry.scope,
            color_hex=entry.color_hex,
        )
        encoded_node_name: str = quote(node_name, safe="")
        encoded_app_name: str = quote(entry.name, safe="")
        url: str = self.node_app_path(node_name, entry.name)
        api_url: str | None = (
            f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{encoded_node_name}/apps/{encoded_app_name}/mods"
            if entry.supports_mods
            else None
        )
        configs_api_url: str | None = (
            f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{encoded_node_name}/apps/{encoded_app_name}/configs"
            if entry.supports_configs and self._user_has_level(user, entry.config_read_level)
            else None
        )
        saves_api_url: str | None = (
            f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{encoded_node_name}/apps/{encoded_app_name}/saves"
            if entry.supports_saves
            else None
        )
        settings_api_url: str | None = (
            f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{encoded_node_name}/apps/{encoded_app_name}/settings"
            if entry.supports_settings
            else None
        )
        chat_url: str | None = self.node_app_chat_path(node_name, entry.name) if entry.supports_chat else None
        return self._app_link_with_tabs(
            ModWebAppLink(
                name=entry.name,
                friendly=entry.friendly,
                node_name=node_name,
                running=entry.running,
                enabled=entry.enabled,
                color_hex=color_hex,
                supports_mods=entry.supports_mods,
                supports_configs=entry.supports_configs,
                supports_saves=entry.supports_saves,
                supports_settings=entry.supports_settings,
                url=url,
                api_url=api_url,
                configs_api_url=configs_api_url,
                transition_state=entry.transition_state,
                player_count=entry.player_count,
                player_capacity=entry.player_capacity,
                connected_player_names=entry.connected_player_names,
                runtime_fault=entry.runtime_fault,
                app_scope=entry.scope,
                saves_api_url=saves_api_url,
                settings_api_url=settings_api_url,
                map_url=entry.map_url,
                supports_map=entry.supports_map,
                supports_blueprints=entry.supports_blueprints,
                supports_console_actions=entry.supports_console_actions,
                supports_chat=entry.supports_chat,
                supports_updates=entry.supports_updates,
                chat_url=chat_url,
                update_status=entry.update_status,
            )
        )
