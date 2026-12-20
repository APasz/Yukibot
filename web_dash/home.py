from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import identity

from . import avatars as mod_web_avatars
from .constants import (
    _APP_SECTION_QUERY_PARAM,
    _SAME_ORIGIN_NODE_PROXY_BASE,
    _TITLE_STATS_REFRESH_INTERVAL_SECONDS,
)
from .links import mod_web_node_system_path
from .nicegui_protocols import ModWebUi
from .remote_node_monitor import RemoteNodeAvailability, RemoteNodeMonitorSnapshot
from .runtime_imports import (
    AbstractEventLoop,
    AppUpdateInfo,
    AppUpdateStatus,
    Awaitable,
    BadgeTone,
    Callable,
    Card,
    Html,
    Label,
    ModWebUser,
    NodeAppEntry,
    NodeAppRuntimeSummary,
    NodeAppTransitionState,
    NodeSystemSummary,
    Power_Level,
    Request,
    Tooltip,
    asyncio,
    cast,
    config,
    dataclass,
    escape,
    mod_web_badge_class,
    quote,
    replace,
)
from .utils import _format_player_capacity

from .service_base import ModWebServiceSupport
from .types import (
    ModWebAppLink,
    ModWebAppTabDefinition,
    ModWebBasePageModel,
    ModWebHomeNodeSummary,
    ModWebNodeAppSection,
    ModWebNodeLink,
    _ModWebAppCardBadgeSpec,
    _ModWebAppRuntimeState,
    _ModWebBadgeSpec,
    _ModWebLinkSpec,
    _ModWebNodePresenceBadgeSpec,
)
from .ui_helpers import ModWebUiHelpersMixin

if TYPE_CHECKING:
    from nicegui.element import Element

_KEEP_PAGE_MODEL_VALUE = object()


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


_HOME_APPS_ICON: str = "apps"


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
        return mod_web_avatars._user_avatar_data_uri(Power_Level.user)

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
                activity_providers=app_stats.activity_providers
                if app_stats and app_stats.activity_providers
                else model.activity_providers,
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
