from __future__ import annotations

import csv
import hashlib
from abc import ABC, abstractmethod
from functools import lru_cache
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from apps._config import (
    APP_FRIENDLY_NAME_MAX_LENGTH,
    app_title_font_default_label,
    app_title_font_options,
    mod_capabilities_for_scope,
    normalise_app_title_font,
    resolve_app_title_font,
)
from apps._mod_catalog import (
    ModSourceKind,
)
from apps._steam import STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL
from font_assets import font_assets
from mod_web_theme import mod_web_tooltip_css

from .app_page_factorio import ModWebAppPageFactorioMixin
from .app_page_minecraft import (
    ModWebAppPageMinecraftMixin,
    _MinecraftRecipeBrowserEntry,
    _MinecraftRecipeDragPayload,
    _MinecraftRecipeEditorArea,
    _MinecraftRecipeEditorIngredientKind,
    _MinecraftRecipeEditorIngredientState,
    _MinecraftRecipeEditorOperation,
    _MinecraftRecipeEditorSelection,
    _MinecraftRecipeEditorState,
)
from .app_page_names import ModWebAppPageNamesMixin
from .app_page_sevendays import ModWebAppPageSevenDaysMixin
from .app_page_updates import ModWebAppPageUpdateMixin
from .constants import (
    _APP_MOD_SORT_QUERY_PARAM,
    _APP_RUNTIME_REFRESH_INTERVAL_SECONDS,
    _APP_SEARCH_QUERY_PARAM,
    _APP_SECTION_QUERY_PARAM,
    _DOWNLOAD_FEEDBACK_DELAY_SECONDS,
    log,
)
from .links import mod_web_node_path
from .mod_page_context import (
    ModDependencySelectionSummary as _ModWebDependencySelectionSummary,
)
from .nicegui_protocols import (
    AsyncRefresh,
    ModWebUi,
    ModWebValueContainer,
    _value_as_object,
    _value_as_text,
)
from .notifications import (
    dismiss_operation_notification,
    finish_operation_notification,
    start_operation_notification,
)
from .runtime_imports import (
    AbstractEventLoop,
    AppVersionSource,
    Awaitable,
    BadgeTone,
    Button,
    Callable,
    Card,
    Checkbox,
    ClientPackKubeJsScript,
    ClientPackPolicy,
    Html,
    Input,
    Label,
    LiteralString,
    Mapping,
    ModPlacement,
    ModType,
    ModWebUser,
    NodeAppActivityProviderEntry,
    NodeAppMutationAction,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTransitionState,
    NodeConsoleActionList,
    NodeModDependencyEntry,
    NodeModDependencyResolutionResult,
    NodeModEntry,
    NodeModMutationAction,
    NodeModSourceStatus,
    NodeModSummary,
    NodeSaveList,
    NodeSettingList,
    NodeSystemSummary,
    PackFormat,
    Power_Level,
    Select,
    Timer,
    assert_never,
    asyncio,
    cast,
    dataclass,
    escape,
    json,
    parse_qsl,
    replace,
    required_app_mutation_level,
    urlencode,
    urlsplit,
)
from .service_base import ModWebServiceSupport
from .types import (
    ModWebAppSectionKind,
    ModWebAppTabDefinition,
    ModWebAppTabLoadResult,
    ModWebBasePageModel,
    ModWebModlistFormat,
    ModWebModSortOrder,
    ModWebOverviewPageModel,
    ModWebPageLoadWarning,
    ModWebPageModel,
    _ModWebAppHeroCornerBindings,
    _ModWebAppHeroRuntimeDetails,
    _ModWebBadgeSpec,
    _ModWebChatSurfaceConfig,
    _ModWebEnableableControl,
    _ModWebKillControlState,
    _ModWebModToolbarBindings,
    _ModWebNodePresenceBadgeSpec,
    _ModWebRuntimeToolbarBindings,
    _ModWebStartStopControlState,
    _ModWebTabActionSpec,
)
from .ui_helpers import ModWebUiHelpersMixin
from .utils import _format_player_capacity

if TYPE_CHECKING:
    from nicegui.element import Element
    from nicegui.elements.dialog import Dialog
    from nicegui.elements.notification import Notification
    from nicegui.elements.tabs import Tab
    from nicegui.elements.tooltip import Tooltip


_LEAFLET_VENDOR_DIRECTORY: Path = Path(__file__).resolve().parent.parent / "resources" / "vendor" / "leaflet"


@dataclass(frozen=True, slots=True)
class _ModWebSectionChromeBindings:
    endpoint_count_label: Label | None = None
    endpoint_count_tooltip: "Tooltip | None" = None
    endpoint_count_tooltip_content: Html | None = None
    mod_update_check_badge: Label | None = None


class _ModActionAvailability(Protocol):
    """The action mixin contract used by the aggregate mod list."""

    def _available_mod_actions(
        self,
        *,
        user: ModWebUser,
        entry: NodeModEntry,
    ) -> tuple[NodeModMutationAction, ...]: ...



__all__ = (
    "ModWebAppPageMixin",
    "_MinecraftRecipeBrowserEntry",
    "_MinecraftRecipeDragPayload",
    "_MinecraftRecipeEditorArea",
    "_MinecraftRecipeEditorIngredientKind",
    "_MinecraftRecipeEditorIngredientState",
    "_MinecraftRecipeEditorOperation",
    "_MinecraftRecipeEditorSelection",
    "_MinecraftRecipeEditorState",
)


@lru_cache(maxsize=1)
def _leaflet_vendor_asset(file_name: str) -> str:
    return (_LEAFLET_VENDOR_DIRECTORY / file_name).read_text(encoding="utf-8")


class ModWebAppPageMixin(
    ModWebAppPageFactorioMixin,
    ModWebAppPageMinecraftMixin,
    ModWebAppPageNamesMixin,
    ModWebAppPageSevenDaysMixin,
    ModWebAppPageUpdateMixin,
    ModWebServiceSupport,
    ABC,
):
    @abstractmethod
    def _render_mods_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
        mod_update_check_badge: Label | None = None,
    ) -> None:
        """Render the mods feature supplied by the Portal composition root."""
        raise NotImplementedError

    def _render_page_load_warnings(
        self,
        *,
        ui: ModWebUi,
        load_warnings: tuple[ModWebPageLoadWarning, ...],
    ) -> None:
        if not load_warnings:
            return
        with ui.column().classes("w-full gap-3"):
            for warning in load_warnings:
                with ui.card().classes("w-full border border-amber-500/40 bg-[#23160a] text-amber-100"):
                    ui.label(warning.title).classes("text-sm font-semibold uppercase tracking-[0.22em] text-amber-300")
                    ui.label(warning.detail).classes("text-sm leading-6 text-amber-50/90")

    def _apply_live_app_state_update(
        self,
        *,
        model: ModWebBasePageModel,
        event: NodeAppStateStreamEvent,
        last_system_summary: NodeSystemSummary | None,
    ) -> tuple[ModWebBasePageModel, NodeSystemSummary | None]:
        next_app_stats: NodeAppRuntimeSummary | None = self._merged_runtime_summary(
            previous=model.app_stats, updated=event.app_stats
        )
        next_system_summary: NodeSystemSummary | None = (
            event.system_summary if event.system_summary is not None else last_system_summary
        )
        next_update_info = event.update_info if (event.is_initial or event.update_changed) else model.update_info
        next_update_status = event.update_status if (event.is_initial or event.update_changed) else model.update_status
        app_start_blocked: bool = self._app_start_blocked_remote(
            app_name=model.app_name,
            app_stats=next_app_stats,
            start_blocked_app_ids=() if next_system_summary is None else next_system_summary.start_blocked_app_ids,
        )
        return (
            self._model_with_runtime_state(
                model,
                app_stats=next_app_stats,
                app_start_blocked=app_start_blocked,
                update_info=next_update_info,
                update_status=next_update_status,
            ),
            next_system_summary,
        )

    @staticmethod
    def _merged_runtime_summary(
        *,
        previous: NodeAppRuntimeSummary | None,
        updated: NodeAppRuntimeSummary | None,
    ) -> NodeAppRuntimeSummary | None:
        if updated is None:
            return previous
        if previous is None:
            return updated
        return replace(
            updated,
            storage_percent=updated.storage_percent
            if updated.storage_percent is not None
            else previous.storage_percent,
            storage_free_bytes=(
                updated.storage_free_bytes if updated.storage_free_bytes is not None else previous.storage_free_bytes
            ),
            storage_total_bytes=(
                updated.storage_total_bytes if updated.storage_total_bytes is not None else previous.storage_total_bytes
            ),
            footprint_bytes=updated.footprint_bytes
            if updated.footprint_bytes is not None
            else previous.footprint_bytes,
        )

    @classmethod
    def _ensure_mod_list_dropzone_style(cls, *, ui: ModWebUi) -> None:
        ui.add_head_html(
            """
            <style>
            .mod-mod-list-dropzone {
              position: relative;
              width: 100%;
              max-height: none !important;
              border: none !important;
              background: transparent !important;
              box-shadow: none !important;
            }
            .mod-mod-list-dropzone.q-uploader {
              width: 100% !important;
              max-height: none !important;
            }
            .mod-mod-list-dropzone .q-uploader__header {
              display: none !important;
            }
            .mod-mod-list-dropzone .q-uploader__list {
              padding: 0 !important;
              min-height: 0 !important;
              max-height: none !important;
              overflow: visible !important;
              flex: 0 0 auto !important;
            }
            .mod-mod-list-dropzone .mod-mod-list-drop-shell {
              position: relative;
              min-height: 0;
            }
            .mod-mod-list-dropzone .mod-mod-list-drop-overlay {
              position: absolute;
              inset: 0;
              display: flex;
              align-items: center;
              justify-content: center;
              border-radius: 1.25rem;
              background: rgba(15, 23, 42, 0.78);
              border: 2px dashed rgba(255, 255, 255, 0.32);
              color: #ffffff;
              font-weight: 700;
              letter-spacing: 0.08em;
              text-transform: uppercase;
              opacity: 0;
              pointer-events: none;
              transition: opacity 120ms ease;
              z-index: 10;
            }
            .mod-mod-list-dropzone.q-uploader--dnd .mod-mod-list-drop-overlay {
              opacity: 1;
            }
            </style>
            """
        )

    def _render_page(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
        current_url: str,
        refresh_async_app_stats: Callable[[], Awaitable[NodeAppRuntimeSummary | None]] | None = None,
        refresh_async_runtime_model: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        subscribe_app_state_updates: Callable[
            [Callable[[NodeAppStateStreamEvent], None]],
            Callable[[], None],
        ]
        | None = None,
        initial_system_summary: NodeSystemSummary | None = None,
        chat_surface: _ModWebChatSurfaceConfig | None = None,
        load_tab: Callable[[str], Awaitable[ModWebAppTabLoadResult]] | None = None,
    ) -> None:
        if chat_surface is not None and not model.supports_chat:
            raise ValueError("App page received chat configuration for an app without chat support.")
        self._apply_theme_for_user(ui=ui, user=user)
        ModWebUiHelpersMixin._render_skip_link(ui=ui)
        current_model: ModWebBasePageModel = model
        last_system_summary: NodeSystemSummary | None = initial_system_summary
        with ui.column().classes(self._app_page_classes()).props("id=mod-main-content role=main tabindex=-1"):
            self._render_user_header(ui=ui, user=user)
            hero_card: Card = ui.card().classes(self._app_hero_card_classes(model.app_stats)).style(
                self._hero_card_style(model.app_color_hex)
            )
            hero_runtime_refresh = None if subscribe_app_state_updates is not None else refresh_async_app_stats
            with hero_card:
                hero_corner_bindings = self._render_app_hero_corner_badges(
                    ui=ui,
                    node_name=model.node_name,
                    top_badges=self._app_page_hero_badges(model),
                    initial_system_summary=initial_system_summary,
                    initial_app_stats=model.app_stats,
                )
                with ui.column().classes(self._app_page_hero_shell_classes()):
                    apply_app_hero_runtime: Callable[[NodeAppRuntimeSummary | None], None] = (
                        self._render_live_app_hero_runtime(
                            ui=ui,
                            hero_card=hero_card,
                            app_name=model.app_name,
                            title=model.app_friendly,
                            title_font_preset=model.app_title_font_preset,
                            join_address=model.join_address,
                            join_direct_ip_address=model.join_direct_ip_address,
                            activity_providers=self._enabled_app_activity_providers(model),
                            initial_app_stats=model.app_stats,
                            refresh_async_app_stats=hero_runtime_refresh,
                        )
                    )
                    toolbar_bindings: _ModWebRuntimeToolbarBindings = self._render_global_app_toolbar(
                        ui=ui,
                        model=model,
                        user=user,
                        refresh_async_runtime_model=refresh_async_runtime_model,
                        poll_runtime_model=subscribe_app_state_updates is None,
                    )
            self._render_app_active_operation_summary(
                ui=ui,
                user=user,
                node_name=model.node_name,
                app_name=model.app_name,
            )
            self._render_page_load_warnings(
                ui=ui,
                load_warnings=getattr(model, "load_warnings", ()),
            )
            tabs: tuple[ModWebAppTabDefinition, ...] = self._page_tabs_for_user(model=model, user=user)
            apply_section_runtime_model: Callable[[ModWebBasePageModel], None] | None = (
                self._render_tabbed_page_sections(
                    ui=ui,
                    model=model,
                    user=user,
                    current_url=current_url,
                    tabs=tabs,
                    chat_surface=chat_surface,
                    refresh_async_runtime_model=refresh_async_runtime_model,
                    load_tab=load_tab,
                )
            )
            if subscribe_app_state_updates is not None:
                page_closed = False
                loop: AbstractEventLoop = asyncio.get_running_loop()

                def _apply_update(event: NodeAppStateStreamEvent) -> None:
                    nonlocal current_model, last_system_summary
                    if page_closed:
                        return
                    current_model, last_system_summary = self._apply_live_app_state_update(
                        model=current_model,
                        event=event,
                        last_system_summary=last_system_summary,
                    )
                    hero_corner_bindings.apply_node_summary(last_system_summary)
                    hero_corner_bindings.apply_app_stats(current_model.app_stats)
                    apply_app_hero_runtime(current_model.app_stats)
                    if toolbar_bindings.apply_runtime_model is not None:
                        toolbar_bindings.apply_runtime_model(current_model)
                    if apply_section_runtime_model is not None:
                        apply_section_runtime_model(current_model)

                def _handle_update(event: NodeAppStateStreamEvent) -> None:
                    loop.call_soon_threadsafe(lambda: _apply_update(event))

                unsubscribe: Callable[[], None] = subscribe_app_state_updates(_handle_update)

                def _cleanup_live_updates() -> None:
                    nonlocal page_closed
                    page_closed = True
                    unsubscribe()

                self._register_client_cleanup(ui=ui, cleanup=_cleanup_live_updates)

    def _render_overview_page(
        self,
        *,
        ui: ModWebUi,
        model: ModWebOverviewPageModel,
        user: ModWebUser,
        current_url: str,
        refresh_async_app_stats: Callable[[], Awaitable[NodeAppRuntimeSummary | None]] | None = None,
        refresh_async_runtime_model: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        subscribe_app_state_updates: Callable[
            [Callable[[NodeAppStateStreamEvent], None]],
            Callable[[], None],
        ]
        | None = None,
        initial_system_summary: NodeSystemSummary | None = None,
        chat_surface: _ModWebChatSurfaceConfig | None = None,
        load_tab: Callable[[str], Awaitable[ModWebAppTabLoadResult]] | None = None,
    ) -> None:
        if chat_surface is not None and not model.supports_chat:
            raise ValueError("Overview page received chat configuration for an app without chat support.")
        self._apply_theme_for_user(ui=ui, user=user)
        ModWebUiHelpersMixin._render_skip_link(ui=ui)
        current_model: ModWebBasePageModel = model
        last_system_summary: NodeSystemSummary | None = initial_system_summary
        with ui.column().classes(self._app_page_classes()).props("id=mod-main-content role=main tabindex=-1"):
            self._render_user_header(ui=ui, user=user)
            hero_card: Card = ui.card().classes(self._app_hero_card_classes(model.app_stats)).style(
                self._hero_card_style(model.app_color_hex)
            )
            hero_runtime_refresh = None if subscribe_app_state_updates is not None else refresh_async_app_stats
            with hero_card:
                hero_corner_bindings = self._render_app_hero_corner_badges(
                    ui=ui,
                    node_name=model.node_name,
                    top_badges=self._app_page_hero_badges(model),
                    initial_system_summary=initial_system_summary,
                    initial_app_stats=model.app_stats,
                )
                with ui.column().classes(self._app_page_hero_shell_classes()):
                    apply_app_hero_runtime: Callable[[NodeAppRuntimeSummary | None], None] = (
                        self._render_live_app_hero_runtime(
                            ui=ui,
                            hero_card=hero_card,
                            app_name=model.app_name,
                            title=model.app_friendly,
                            title_font_preset=model.app_title_font_preset,
                            join_address=model.join_address,
                            join_direct_ip_address=model.join_direct_ip_address,
                            activity_providers=self._enabled_app_activity_providers(model),
                            initial_app_stats=model.app_stats,
                            refresh_async_app_stats=hero_runtime_refresh,
                        )
                    )
                    toolbar_bindings: _ModWebRuntimeToolbarBindings = self._render_global_app_toolbar(
                        ui=ui,
                        model=model,
                        user=user,
                        refresh_async_runtime_model=refresh_async_runtime_model,
                        poll_runtime_model=subscribe_app_state_updates is None,
                    )
            self._render_app_active_operation_summary(
                ui=ui,
                user=user,
                node_name=model.node_name,
                app_name=model.app_name,
            )
            self._render_page_load_warnings(
                ui=ui,
                load_warnings=getattr(model, "load_warnings", ()),
            )
            tabs: tuple[ModWebAppTabDefinition, ...] = self._page_tabs_for_user(model=model, user=user)
            if not tabs:
                apply_section_runtime_model = None
            else:
                apply_section_runtime_model: Callable[[ModWebBasePageModel], None] | None = (
                    self._render_tabbed_page_sections(
                        ui=ui,
                        model=model,
                        user=user,
                        current_url=current_url,
                        tabs=tabs,
                        chat_surface=chat_surface,
                        refresh_async_runtime_model=refresh_async_runtime_model,
                        load_tab=load_tab,
                    )
                )
            if subscribe_app_state_updates is not None:
                page_closed = False
                loop: AbstractEventLoop = asyncio.get_running_loop()

                def _apply_update(event: NodeAppStateStreamEvent) -> None:
                    nonlocal current_model, last_system_summary
                    if page_closed:
                        return
                    current_model, last_system_summary = self._apply_live_app_state_update(
                        model=current_model,
                        event=event,
                        last_system_summary=last_system_summary,
                    )
                    hero_corner_bindings.apply_node_summary(last_system_summary)
                    hero_corner_bindings.apply_app_stats(current_model.app_stats)
                    apply_app_hero_runtime(current_model.app_stats)
                    if toolbar_bindings.apply_runtime_model is not None:
                        toolbar_bindings.apply_runtime_model(current_model)
                    if apply_section_runtime_model is not None:
                        apply_section_runtime_model(current_model)

                def _handle_update(event: NodeAppStateStreamEvent) -> None:
                    loop.call_soon_threadsafe(lambda: _apply_update(event))

                unsubscribe: Callable[[], None] = subscribe_app_state_updates(_handle_update)

                def _cleanup_live_updates() -> None:
                    nonlocal page_closed
                    page_closed = True
                    unsubscribe()

                self._register_client_cleanup(ui=ui, cleanup=_cleanup_live_updates)
            if not tabs:
                with ui.card().classes("mod-card mod-card-empty w-full"):
                    ui.label(
                        "This app does not currently expose mods, chat, saves, settings, console actions, or config files through mod web."
                    ).classes("p-8 text-lg mod-subtitle")
                return

    def _app_hero_runtime_details(self, app_stats: NodeAppRuntimeSummary | None) -> _ModWebAppHeroRuntimeDetails:
        if app_stats is None:
            relay_badge = _ModWebBadgeSpec(text="Unknown", tone="grey", tooltip_text="Chat bridge support")
            version_badge = _ModWebBadgeSpec(
                text="Unknown",
                tone="black",
                tooltip_text=self._app_version_badge_tooltip(AppVersionSource.STARTUP),
            )
            return _ModWebAppHeroRuntimeDetails(
                status_text="Unknown",
                status_tone="grey",
                relay_badge=relay_badge,
                version_badge=version_badge,
            )

        if app_stats.transition_state is NodeAppTransitionState.STOPPING:
            status_text = "Stopping"
            status_tone = "warn"
        elif app_stats.transition_state is NodeAppTransitionState.STARTING:
            status_text = "Starting"
            status_tone = "purple"
        elif app_stats.running:
            status_text = "Running"
            status_tone = "purple"
        elif not app_stats.enabled:
            status_text = "Disabled"
            status_tone = "red"
        elif app_stats.runtime_fault is not None:
            status_text = app_stats.runtime_fault.status_label
            status_tone = "red"
        elif app_stats.enabled:
            status_text = "Stopped"
            status_tone = "warn"
        else:
            status_text = "Stopped"
            status_tone = "warn"

        relay_badge = _ModWebBadgeSpec(
            text=f"{app_stats.relay_support.display_value}",
            tone="grey",
            tooltip_text="Chat bridge support",
        )
        version_badge = _ModWebBadgeSpec(
            text=f"{app_stats.version or 'Unknown'}",
            tone="black",
            tooltip_text=self._app_version_badge_tooltip(app_stats.version_source),
        )
        player_count_badge: _ModWebBadgeSpec | None = None
        if app_stats.player_count is not None and app_stats.player_capacity is not None:
            player_tone = "purple" if app_stats.player_count > 0 else "grey"
            player_capacity_text: str | None = _format_player_capacity(app_stats.player_capacity)
            if player_capacity_text is None:
                raise RuntimeError("Player capacity unexpectedly missing for runtime details badge.")
            player_count_badge = _ModWebBadgeSpec(
                text=f"{app_stats.player_count} / {player_capacity_text}",
                tone=player_tone,
            )
        return _ModWebAppHeroRuntimeDetails(
            status_text=status_text,
            status_tone=status_tone,
            relay_badge=relay_badge,
            version_badge=version_badge,
            player_count_badge=player_count_badge,
        )

    def _app_page_hero_badges(self, model: ModWebBasePageModel) -> tuple[_ModWebBadgeSpec, ...]:
        return self._app_resource_point_badges(model)

    @staticmethod
    def _app_version_badge_tooltip(version_source: AppVersionSource) -> str:
        if version_source is AppVersionSource.INSTALLED_FILES:
            return "Game version updated live"
        return "Game version updated upon start"

    @staticmethod
    def _enabled_app_activity_providers(model: ModWebBasePageModel) -> tuple[NodeAppActivityProviderEntry, ...]:
        return tuple(provider for provider in model.activity_providers if provider.enabled)

    @staticmethod
    def _visible_app_activity_providers(
        *,
        app_stats: NodeAppRuntimeSummary | None,
        activity_providers: tuple[NodeAppActivityProviderEntry, ...],
    ) -> tuple[NodeAppActivityProviderEntry, ...]:
        if app_stats is None or not app_stats.running:
            return ()
        runtime_providers_by_id: dict[str, NodeAppActivityProviderEntry] = {
            provider.provider_id.casefold(): provider
            for provider in app_stats.activity_providers
            if provider.enabled and provider.current_value is not None
        }
        visible_providers: list[NodeAppActivityProviderEntry] = []
        for provider in activity_providers:
            runtime_provider = runtime_providers_by_id.get(provider.provider_id.casefold())
            if runtime_provider is None or runtime_provider.current_value is None:
                continue
            visible_providers.append(runtime_provider)
        return tuple(visible_providers)

    @classmethod
    def _visible_app_activity_provider_badges(
        cls,
        *,
        app_stats: NodeAppRuntimeSummary | None,
        activity_providers: tuple[NodeAppActivityProviderEntry, ...],
    ) -> tuple[str, ...]:
        return tuple(
            cls._app_activity_provider_badge_markup(
                provider_id=provider.provider_id,
                label=provider.label,
                current_value=provider.current_value,
            )
            for provider in cls._visible_app_activity_providers(
                app_stats=app_stats,
                activity_providers=activity_providers,
            )
            if provider.current_value is not None
        )

    def _app_activity_provider_tooltip_html(
        self,
        *,
        provider: NodeAppActivityProviderEntry,
        connected_player_names: tuple[str, ...] = (),
    ) -> str:
        current_value: str = provider.current_value or "Unavailable"
        lines: list[str] = [provider.label]
        detail_value: str | None = provider.detail_value
        provider_id: str = provider.provider_id.casefold()
        if detail_value is not None:
            lines.extend(tuple(line for line in detail_value.splitlines() if line.strip()))
        elif provider_id == "day" and current_value.startswith("D") and current_value[1:].isdigit():
            lines.append(f"Current day: {int(current_value[1:])}")
        elif provider_id == "stage":
            tier_text, separator, schematic_name = current_value.partition(":")
            if tier_text.startswith("T") and tier_text[1:].isdigit():
                lines.append(f"Current tier: {int(tier_text[1:])}")
                if separator and schematic_name.strip():
                    lines.append(f"Schematic: {schematic_name.strip()}")
            else:
                lines.append(f"Current value: {current_value}")
        elif provider_id == "time":
            is_blood_moon: bool = current_value.startswith("!")
            raw_value: str = current_value[1:] if is_blood_moon else current_value
            if raw_value.startswith("D") and "/H" in raw_value:
                day_text, hour_text = raw_value[1:].split("/H", 1)
                if day_text.isdigit() and hour_text.isdigit():
                    lines.extend((f"Day: {int(day_text)}", f"Hour: {int(hour_text)}"))
                    if is_blood_moon:
                        lines.append("Blood moon active")
                else:
                    lines.append(f"Current value: {current_value}")
            else:
                lines.append(f"Current value: {current_value}")
        else:
            lines.append(f"Current value: {current_value}")
        if provider_id in {"player", "players"}:
            lines.append("Connected players:" if connected_player_names else "No players connected")
            lines.extend(connected_player_names)
        return self._tooltip_lines_html(tuple(lines)) or provider.label

    @staticmethod
    def _app_activity_provider_badge_markup(*, provider_id: str, label: str, current_value: str) -> str:
        if provider_id.casefold() == "day" and current_value.startswith("D") and current_value[1:].isdigit():
            return escape(f"Day {int(current_value[1:])}")
        if provider_id.casefold() == "map_age":
            return escape(current_value)
        if provider_id.casefold() == "stage":
            tier_prefix = current_value
            schematic_name = ""
            if ":" in current_value:
                tier_prefix, schematic_name = (part.strip() for part in current_value.split(":", 1))
            if tier_prefix.startswith("T") and tier_prefix[1:].isdigit():
                tier_text = f"Tier {int(tier_prefix[1:])}"
                if schematic_name:
                    return escape(f"{tier_text}: {schematic_name}")
                return escape(tier_text)
        if provider_id.casefold() == "time":
            is_blood_moon = current_value.startswith("!")
            raw_value = current_value[1:] if is_blood_moon else current_value
            if raw_value.startswith("D") and "/H" in raw_value:
                day_text, hour_text = raw_value[1:].split("/H", 1)
                if day_text.isdigit() and hour_text.isdigit():
                    day_markup = (
                        f'<span class="mod-app-activity-alert">{escape(str(int(day_text)))}</span>'
                        if is_blood_moon
                        else escape(str(int(day_text)))
                    )
                    return f"Day {day_markup} Hour {escape(str(int(hour_text)))}"
        return escape(f"{label}: {current_value}")

    @classmethod
    def _app_resource_point_badges(cls, model: ModWebBasePageModel) -> tuple[_ModWebBadgeSpec, ...]:
        resource_points = model.resource_points
        if resource_points is None:
            return ()
        return (
            _ModWebBadgeSpec(
                text=cls._app_resource_point_badge_text(
                    running_points=resource_points.cpu_points_running,
                    startup_points=resource_points.cpu_points_startup,
                ),
                tone="black",
                icon="speed",
                tooltip_text=cls._app_resource_point_badge_tooltip(
                    resource_name="CPU",
                    running_points=resource_points.cpu_points_running,
                    startup_points=resource_points.cpu_points_startup,
                ),
            ),
            _ModWebBadgeSpec(
                text=cls._app_resource_point_badge_text(
                    running_points=resource_points.ram_points_running,
                    startup_points=resource_points.ram_points_startup,
                ),
                tone="black",
                icon="memory",
                tooltip_text=cls._app_resource_point_badge_tooltip(
                    resource_name="RAM",
                    running_points=resource_points.ram_points_running,
                    startup_points=resource_points.ram_points_startup,
                ),
            ),
        )

    @staticmethod
    def _app_resource_point_badge_tooltip(
        *,
        resource_name: str,
        running_points: int,
        startup_points: int,
    ) -> str:
        if startup_points == running_points:
            return f"{resource_name} points required for running"
        return f"{resource_name} points required for running (starting)"

    @staticmethod
    def _app_resource_point_badge_text(*, running_points: int, startup_points: int) -> str:
        if startup_points == running_points:
            return str(running_points)
        return f"{running_points} ({startup_points})"

    @staticmethod
    def _app_page_hero_mod_badge(summary: NodeModSummary) -> _ModWebBadgeSpec:
        total_count: int = summary.total_count
        server_loadable_count: int = summary.server_loadable_count
        enabled_count: int = summary.server_enabled_count
        if total_count == 1 and enabled_count == total_count:
            text = "1 Mod"
        elif summary.client_only_count > 0:
            text = f"{server_loadable_count} server · {summary.client_only_count} client"
        elif enabled_count != server_loadable_count:
            text = f"{enabled_count}/{server_loadable_count} Mods"
        elif total_count == 1:
            text = "1 Mod"
        else:
            text = f"{total_count} Mods"
        return _ModWebBadgeSpec(text=text, tone="black")

    def _app_hero_card_classes(self, app_stats: NodeAppRuntimeSummary | None) -> str:
        classes = self._hero_card_classes()
        if app_stats is None:
            return classes
        runtime_state_class: str | None = self._app_runtime_state_class(
            running=app_stats.running,
            transition_state=app_stats.transition_state,
            class_prefix="mod-app-hero",
        )
        if runtime_state_class is None:
            return classes
        return f"{classes} {runtime_state_class}"

    def _page_tabs_for_user(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
    ) -> tuple[ModWebAppTabDefinition, ...]:
        tabs: tuple[ModWebAppTabDefinition, ...] = self._page_tabs(model)
        if not self._can_open_app_properties(user=user):
            return tabs
        if any(tab.tab_id == "properties" for tab in tabs):
            raise ValueError("App properties tab conflicts with an existing tab.")
        return (*tabs, self._app_properties_tab_definition())

    def _can_open_app_properties(self, *, user: ModWebUser) -> bool:
        return self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.ENABLE)
        ) or self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.UPDATE_DETAILS)
        )

    @staticmethod
    def _app_properties_tab_definition() -> ModWebAppTabDefinition:
        return ModWebAppTabDefinition.custom(
            tab_id="properties",
            label="Properties",
            page_order=700,
            app_card_order=700,
            app_card_tone="grey",
            icon="tune",
            show_on_app_card=False,
            render_handler_name="_render_app_properties_section",
        )

    @staticmethod
    def _is_local_app_properties_tab(tab: ModWebAppTabDefinition) -> bool:
        return tab.render_handler_name == "_render_app_properties_section"

    def _render_app_hero_corner_badges(
        self,
        *,
        ui: ModWebUi,
        node_name: str,
        top_badges: tuple[_ModWebBadgeSpec, ...],
        initial_system_summary: NodeSystemSummary | None,
        initial_app_stats: NodeAppRuntimeSummary | None,
    ) -> _ModWebAppHeroCornerBindings:
        initial_runtime_details = self._app_hero_runtime_details(initial_app_stats)
        presence_stream_url = self._app_page_node_presence_stream_url(node_name=node_name)
        initial_node_badge_tone: BadgeTone = (
            "black"
            if presence_stream_url is not None
            else self._app_page_node_badge_tone(
                node_name=node_name,
                system_summary=initial_system_summary,
            )
        )
        with ui.element("div").classes("mod-app-node-badge-wrap"):
            with ui.row().classes("mod-app-node-badge-row"):
                node_badge = self._badge(
                    ui=ui,
                    text=node_name,
                    tone=initial_node_badge_tone,
                    extra_classes="mod-app-corner-badge mod-app-node-badge",
                    tooltip_text="Node owning this app",
                )
                if color_hex := self._node_role_color_hex(node_name=node_name):
                    node_badge.style(self._node_badge_style(color_hex))
                relay_badge = self._badge(
                    ui=ui,
                    text=initial_runtime_details.relay_badge.text,
                    tone=initial_runtime_details.relay_badge.tone,
                    extra_classes="mod-app-corner-badge",
                    tooltip_text=initial_runtime_details.relay_badge.tooltip_text,
                )
                version_badge = self._badge(
                    ui=ui,
                    text=initial_runtime_details.version_badge.text,
                    tone=initial_runtime_details.version_badge.tone,
                    extra_classes="mod-app-corner-badge",
                    tooltip_text=initial_runtime_details.version_badge.tooltip_text,
                )
                for badge in top_badges:
                    self._badge_spec(ui=ui, badge=badge, extra_classes="mod-app-corner-badge")
        node_badge_spec = self._app_page_node_presence_badge_spec(
            node_name=node_name,
            badge_element=node_badge,
            presence_stream_url=presence_stream_url,
        )
        if node_badge_spec is not None:
            self._run_node_presence_badges_javascript(
                ui=ui,
                badge_specs=(node_badge_spec,),
                controller_key="modWebAppHeroNodePresence",
            )

        def _apply_node_summary(system_summary: NodeSystemSummary | None) -> None:
            if node_badge_spec is not None:
                return
            self._set_badge_state(
                node_badge,
                node_name,
                self._app_page_node_badge_tone(
                    node_name=node_name,
                    system_summary=system_summary,
                ),
                extra_classes="mod-app-corner-badge mod-app-node-badge",
            )

        def _apply_app_stats(app_stats: NodeAppRuntimeSummary | None) -> None:
            runtime_details = self._app_hero_runtime_details(app_stats)
            self._set_badge_state(
                relay_badge,
                runtime_details.relay_badge.text,
                runtime_details.relay_badge.tone,
                extra_classes="mod-app-corner-badge",
            )
            self._set_badge_state(
                version_badge,
                runtime_details.version_badge.text,
                runtime_details.version_badge.tone,
                extra_classes="mod-app-corner-badge",
            )

        return _ModWebAppHeroCornerBindings(
            apply_node_summary=_apply_node_summary,
            apply_app_stats=_apply_app_stats,
        )

    @staticmethod
    def _app_page_node_badge_tone(
        *,
        node_name: str,
        system_summary: NodeSystemSummary | None,
    ) -> BadgeTone:
        del node_name
        if system_summary is not None:
            return "black"
        return "red"

    def _app_page_node_presence_stream_url(self, *, node_name: str) -> str | None:
        node = self._remote_node_link(node_name)
        return node.presence_stream_url if node.is_current else None

    @classmethod
    def _app_page_node_presence_badge_spec(
        cls,
        *,
        node_name: str,
        badge_element: Label,
        presence_stream_url: str | None,
    ) -> _ModWebNodePresenceBadgeSpec | None:
        if presence_stream_url is None:
            return None
        badge_element_id = getattr(badge_element, "id", None)
        if not isinstance(badge_element_id, int):
            return None
        extra_classes = "mod-app-corner-badge mod-app-node-badge"
        healthy_class_name = ModWebUiHelpersMixin._badge_class_name(tone="black", extra_classes=extra_classes)
        return _ModWebNodePresenceBadgeSpec(
            node_name=node_name,
            badge_element_id=badge_element_id,
            text_element_id=None,
            node_label=node_name,
            pending_text=node_name,
            alive_text=node_name,
            down_text=node_name,
            presence_stream_url=presence_stream_url,
            pending_class_name=healthy_class_name,
            healthy_class_name=healthy_class_name,
            unhealthy_class_name=ModWebUiHelpersMixin._badge_class_name(tone="red", extra_classes=extra_classes),
            show_latency=False,
        )

    @staticmethod
    def _app_scope_from_name(app_name: str) -> str | None:
        scope, separator, _instance_key = app_name.partition("_")
        if not separator or not scope.strip():
            return None
        return scope

    @classmethod
    def _app_title_font_style(
        cls,
        *,
        app_name: str,
        title_font_preset: str,
    ) -> str | None:
        resolved_font = resolve_app_title_font(
            value=title_font_preset,
            scope=cls._app_scope_from_name(app_name),
        )
        if resolved_font.css_font_family is None:
            return None
        if resolved_font.is_builtin:
            return f"font-family: {resolved_font.css_font_family} !important;"
        return (
            f"font-family: {resolved_font.css_font_family} !important;"
            "font-weight: 400 !important;"
            "font-style: normal !important;"
        )

    @classmethod
    def _app_title_font_options(cls, *, app_name: str, selected_value: str | None = None) -> dict[str, str]:
        return app_title_font_options(
            custom_font_families=font_assets.available_font_families(scope=cls._app_scope_from_name(app_name)),
            selected_value=selected_value,
        )

    @classmethod
    def _app_title_font_default_label(cls, *, app_name: str) -> str:
        return app_title_font_default_label(scope=cls._app_scope_from_name(app_name))

    def _render_live_app_hero_runtime(
        self,
        *,
        ui: ModWebUi,
        hero_card: Card,
        app_name: str,
        title: str,
        title_font_preset: str,
        activity_providers: tuple[NodeAppActivityProviderEntry, ...],
        initial_app_stats: NodeAppRuntimeSummary | None,
        join_address: str | None = None,
        join_direct_ip_address: str | None = None,
        refresh_async_app_stats: Callable[[], Awaitable[NodeAppRuntimeSummary | None]] | None = None,
    ) -> Callable[[NodeAppRuntimeSummary | None], None]:
        initial_runtime_details = self._app_hero_runtime_details(initial_app_stats)
        with ui.column().classes("w-full gap-3"):
            with ui.row().classes("w-full items-start justify-between gap-3 flex-wrap"):
                with ui.column().classes(self._hero_header_main_classes()):
                    title_label = ui.label(title).classes(self._hero_title_classes())
                    title_style = self._app_title_font_style(
                        app_name=app_name,
                        title_font_preset=title_font_preset,
                    )
                    if title_style is not None:
                        title_label.style(title_style)
                with ui.column().classes("mod-app-hero-status gap-1"):
                    status_value_label = ui.label(initial_runtime_details.status_text).classes(
                        f"mod-app-hero-status-value mod-app-hero-status-value-{initial_runtime_details.status_tone}"
                    )
                    if join_address is not None:
                        with ui.column().classes("mod-app-hero-join-addresses gap-0"):
                            ui.label(join_address).classes("mod-app-hero-join-address")
                            if join_direct_ip_address is not None:
                                ui.label(join_direct_ip_address).classes("mod-app-hero-join-address-direct")
            runtime_badge_row = ui.row().classes(f"{self._hero_badge_row_classes(fill=True)} w-full")
            with runtime_badge_row:
                player_badge = ui.label(
                    initial_runtime_details.player_count_badge.text
                    if initial_runtime_details.player_count_badge is not None
                    else ""
                ).classes(
                    self._badge_class_name(
                        tone=initial_runtime_details.player_count_badge.tone
                        if initial_runtime_details.player_count_badge is not None
                        else "grey"
                    )
                )
                player_badge_tooltip, player_badge_tooltip_content = self._attach_html_tooltip(
                    ui=ui,
                    target=player_badge,
                    html=(
                        self._player_count_tooltip_html(
                            connected_player_names=initial_app_stats.connected_player_names
                            if initial_app_stats is not None
                            else (),
                            fallback_text=(
                                initial_runtime_details.player_count_badge.text
                                if initial_runtime_details.player_count_badge is not None
                                else None
                            ),
                        )
                        or ""
                    ),
                )
                initial_activity_badges = self._visible_app_activity_provider_badges(
                    app_stats=initial_app_stats,
                    activity_providers=activity_providers,
                )
                initial_visible_activity_providers = self._visible_app_activity_providers(
                    app_stats=initial_app_stats,
                    activity_providers=activity_providers,
                )
                activity_badge_bindings: list[tuple[Element, Html]] = []
                for index, _provider in enumerate(activity_providers):
                    with ui.element("span").classes(self._badge_class_name(tone="black")) as activity_badge_wrapper:
                        activity_badge_content = cast(
                            Html,
                            ui.html(initial_activity_badges[index] if index < len(initial_activity_badges) else ""),
                        )
                    activity_badge_bindings.append((activity_badge_wrapper, activity_badge_content))
                activity_badges: tuple[Element, ...] = tuple(binding[0] for binding in activity_badge_bindings)
                activity_badge_contents: tuple[Html, ...] = tuple(binding[1] for binding in activity_badge_bindings)
                activity_badge_tooltips = tuple(
                    self._attach_html_tooltip(
                        ui=ui,
                        target=activity_badge,
                        html=(
                            self._app_activity_provider_tooltip_html(
                                provider=initial_visible_activity_providers[index],
                                connected_player_names=(
                                    initial_app_stats.connected_player_names
                                    if initial_app_stats is not None
                                    else ()
                                ),
                            )
                            if index < len(initial_visible_activity_providers)
                            else ""
                        ),
                    )
                    for index, activity_badge in enumerate(activity_badges)
                )
            with ui.element("div").classes("mod-app-runtime-fault w-full") as runtime_fault_panel:
                with ui.column().classes("w-full gap-1"):
                    runtime_fault_title = ui.label("").classes("mod-app-runtime-fault-title")
                    runtime_fault_summary = ui.label("").classes("mod-app-runtime-fault-summary")
                    runtime_fault_remediation = ui.label("").classes("mod-app-runtime-fault-remediation")

        current_runtime_details: _ModWebAppHeroRuntimeDetails = initial_runtime_details

        def _apply_runtime(app_stats: NodeAppRuntimeSummary | None) -> None:
            nonlocal current_runtime_details
            hero_card.classes(replace=self._app_hero_card_classes(app_stats))
            runtime_details = self._app_hero_runtime_details(app_stats)
            status_changed: bool = (
                runtime_details.status_text != current_runtime_details.status_text
                or runtime_details.status_tone != current_runtime_details.status_tone
            )
            if runtime_details.status_text != current_runtime_details.status_text:
                status_value_label.set_text(runtime_details.status_text)
            status_value_label.classes(
                replace=f"mod-app-hero-status-value mod-app-hero-status-value-{runtime_details.status_tone}"
            )
            if status_changed:
                self._pulse_live_value(status_value_label)
            runtime_fault = None if app_stats is None else app_stats.runtime_fault
            if runtime_fault is None:
                self._set_element_visibility(runtime_fault_panel, visible=False)
            else:
                runtime_fault_title.set_text(runtime_fault.status_label)
                runtime_fault_summary.set_text(runtime_fault.summary or "No diagnostic summary is available.")
                self._set_element_visibility(runtime_fault_remediation, visible=runtime_fault.remediation is not None)
                if runtime_fault.remediation is not None:
                    runtime_fault_remediation.set_text(f"Next step: {runtime_fault.remediation}")
                self._set_element_visibility(runtime_fault_panel, visible=True)
            self._set_optional_badge_state(player_badge, runtime_details.player_count_badge)
            self._set_html_tooltip_state(
                player_badge_tooltip,
                player_badge_tooltip_content,
                self._player_count_tooltip_html(
                    connected_player_names=app_stats.connected_player_names if app_stats is not None else (),
                    fallback_text=(
                        runtime_details.player_count_badge.text
                        if runtime_details.player_count_badge is not None
                        else None
                    ),
                )
                or "",
            )
            visible_activity_badges = self._visible_app_activity_provider_badges(
                app_stats=app_stats,
                activity_providers=activity_providers,
            )
            visible_activity_providers = self._visible_app_activity_providers(
                app_stats=app_stats,
                activity_providers=activity_providers,
            )
            for index, (activity_badge, activity_badge_content, activity_badge_markup, activity_provider) in enumerate(
                zip(
                    activity_badges,
                    activity_badge_contents,
                    visible_activity_badges,
                    visible_activity_providers,
                    strict=False,
                )
            ):
                activity_badge_content.set_content(activity_badge_markup)
                activity_badge_content.update()
                activity_tooltip, activity_tooltip_content = activity_badge_tooltips[index]
                self._set_html_tooltip_state(
                    activity_tooltip,
                    activity_tooltip_content,
                    self._app_activity_provider_tooltip_html(
                        provider=activity_provider,
                        connected_player_names=app_stats.connected_player_names if app_stats is not None else (),
                    ),
                )
                self._set_element_visibility(activity_badge, visible=True)
            for index, activity_badge in enumerate(
                activity_badges[len(visible_activity_badges) :],
                start=len(visible_activity_badges),
            ):
                activity_tooltip, activity_tooltip_content = activity_badge_tooltips[index]
                self._set_html_tooltip_state(activity_tooltip, activity_tooltip_content, "")
                self._set_element_visibility(activity_badge, visible=False)
            self._set_element_visibility(
                runtime_badge_row,
                visible=runtime_details.player_count_badge is not None or bool(visible_activity_badges),
            )
            current_runtime_details = runtime_details

        _apply_runtime(initial_app_stats)
        if refresh_async_app_stats is None:
            return _apply_runtime
        refresh_async: AsyncRefresh = self._build_async_refreshable_updater(
            refresh_async_value=refresh_async_app_stats,
            apply_value=_apply_runtime,
            error_context="Mod web app hero runtime",
        )
        refresh_timer: Timer = ui.timer(
            _APP_RUNTIME_REFRESH_INTERVAL_SECONDS,
            lambda: asyncio.create_task(refresh_async()),
        )
        self._register_timer_cleanup(ui=ui, timer=refresh_timer)
        return _apply_runtime

    @staticmethod
    def _set_element_visibility(element: Label | Element, *, visible: bool) -> None:
        if visible:
            element.style(remove="display: none;")
            return
        element.style(add="display: none;")

    def _page_section_badges(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        if tab.builtin_kind is None:
            if tab.badge_handler_name is None:
                return ()
            badge_handler = getattr(self, tab.badge_handler_name, None)
            if badge_handler is None:
                raise ValueError(f"Unknown app tab badge handler: {tab.badge_handler_name}")
            return badge_handler(model=model, user=user, tab=tab)

        match tab.builtin_kind:
            case ModWebAppSectionKind.UPDATE:
                return self._update_section_badges(model=model)
            case ModWebAppSectionKind.MODS:
                if not isinstance(model, ModWebPageModel):
                    raise TypeError("The Mods section requires a full mod page model.")
                return self._mods_header_badges(
                    model.mods.summary,
                    mods=model.mods.mods,
                    client_pack_version=self._supported_client_pack_version(model),
                )
            case ModWebAppSectionKind.CONFIGS:
                return self._config_section_badges(model=model, user=user)
            case ModWebAppSectionKind.SETTINGS:
                return self._settings_section_badges(model=model)
            case ModWebAppSectionKind.SAVES:
                return self._save_section_badges(model=model, user=user)
            case ModWebAppSectionKind.CONSOLE:
                return self._console_section_badges(model=model)
            case ModWebAppSectionKind.CHAT:
                return ()
            case _:
                assert_never(tab.builtin_kind)

    def _page_tab_actions(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
        chat_surface: _ModWebChatSurfaceConfig | None,
    ) -> tuple[_ModWebTabActionSpec, ...]:
        if tab.builtin_kind is ModWebAppSectionKind.CHAT:
            if chat_surface is None or chat_surface.popout_url is None:
                return ()
            return (
                _ModWebTabActionSpec(
                    label="Pop Out",
                    url=chat_surface.popout_url,
                    new_tab=True,
                    extra_classes="mod-action-border-accent",
                ),
            )
        if tab.action_handler_name is None:
            return ()
        action_handler = getattr(self, tab.action_handler_name, None)
        if action_handler is None:
            raise ValueError(f"Unknown app tab action handler: {tab.action_handler_name}")
        return action_handler(model=model, user=user, tab=tab)

    def _config_section_badges(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        can_read: bool = self._user_has_level(user, model.config_read_level)
        can_write: bool = (
            any(self._user_has_level(user, entry.write_power_level) for entry in model.configs.configs)
            if model.configs.configs
            else self._user_has_level(user, model.config_write_level)
        )
        if not can_read:
            return (_ModWebBadgeSpec(text="Locked", tone="grey"),)
        return (
            _ModWebBadgeSpec(text=f"{len(model.configs.configs)} files", tone="grey"),
            _ModWebBadgeSpec(
                text="Write" if can_write else "Read only",
                tone="red" if can_write else "grey",
            ),
        )

    @staticmethod
    def _mod_dependency_entries_by_id(
        resolution: NodeModDependencyResolutionResult,
    ) -> dict[str, NodeModDependencyEntry]:
        return {entry.mod_id: entry for entry in resolution.dependencies}

    @staticmethod
    def _mod_dependency_selected_ids(
        *,
        resolution: NodeModDependencyResolutionResult,
        dependency_checkboxes: Mapping[str, Checkbox],
    ) -> tuple[str, ...]:
        selected_ids: list[str] = [resolution.root_mod_id]
        for entry in resolution.dependencies:
            if entry.is_root:
                continue
            checkbox = dependency_checkboxes.get(entry.mod_id)
            if checkbox is not None and bool(_value_as_object(checkbox)):
                selected_ids.append(entry.mod_id)
        return tuple(selected_ids)

    @staticmethod
    def _mod_dependency_selection_summary(
        *,
        resolution: NodeModDependencyResolutionResult,
        dependency_checkboxes: Mapping[str, Checkbox],
    ) -> _ModWebDependencySelectionSummary:
        dependency_entries = tuple(entry for entry in resolution.dependencies if not entry.is_root)
        selected_count = sum(
            1
            for entry in dependency_entries
            if (
                bool(_value_as_object(checkbox))
                if (checkbox := dependency_checkboxes.get(entry.mod_id)) is not None
                else entry.selected_by_default and not entry.installed
            )
        )
        installed_count = sum(1 for entry in dependency_entries if entry.installed)
        return _ModWebDependencySelectionSummary(
            dependency_count=len(dependency_entries),
            selected_count=selected_count,
            installed_count=installed_count,
        )

    @staticmethod
    def _settings_section_badges(*, model: ModWebBasePageModel) -> tuple[_ModWebBadgeSpec, ...]:
        settings: NodeSettingList | None = model.settings
        if settings is None:
            return ()
        badges: list[_ModWebBadgeSpec] = [
            _ModWebBadgeSpec(
                text=f"{len(settings.settings)} settings",
                tone="black" if settings.settings else "grey",
            ),
        ]
        if settings.pending_change_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{settings.pending_change_count} drafts", tone="grey"))
        if settings.settings:
            badges.append(_ModWebBadgeSpec(text=f"{settings.editable_count} editable", tone="purple"))
        if settings.restricted_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{settings.restricted_count} restricted", tone="warn"))
        return tuple[_ModWebBadgeSpec, ...](badges)

    def _save_section_badges(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        saves: NodeSaveList | None = model.saves
        if saves is None:
            return ()
        badges: list[_ModWebBadgeSpec] = [
            _ModWebBadgeSpec(
                text=f"{len(saves.saves)} saves",
                tone="black" if saves.saves else "grey",
            ),
        ]
        directory_count: int = sum(1 for save in saves.saves if save.kind == "directory")
        if directory_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{directory_count} folders", tone="grey"))
        if (model.supports_save_uploads or model.supports_save_rename) and not self._user_has_level(
            user, model.save_write_level
        ):
            badges.append(_ModWebBadgeSpec(text=f"{model.save_write_level.name.title()} write", tone="warn"))
        return tuple[_ModWebBadgeSpec, ...](badges)

    @staticmethod
    def _blueprint_section_badges(
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        del user
        blueprints = model.blueprints
        if blueprints is None:
            return ()
        config_count: int = sum(1 for blueprint in blueprints.blueprints if blueprint.config_file is not None)
        badges: list[_ModWebBadgeSpec] = [
            _ModWebBadgeSpec(
                text=f"{len(blueprints.blueprints)} blueprints",
                tone="black" if blueprints.blueprints else "grey",
            ),
        ]
        if config_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{config_count} with config", tone="grey"))
        return tuple(badges)

    @staticmethod
    def _console_section_badges(*, model: ModWebBasePageModel) -> tuple[_ModWebBadgeSpec, ...]:
        console_actions: NodeConsoleActionList | None = model.console_actions
        if console_actions is None:
            return ()
        action_count: int = len(console_actions.actions)
        return (
            _ModWebBadgeSpec(
                text=f"{action_count} actions",
                tone="black" if action_count > 0 else "grey",
            ),
        )

    def _blueprint_tab_badges(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        del tab
        return self._blueprint_section_badges(model=model, user=user)

    @staticmethod
    def _map_tab_actions(
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> tuple[_ModWebTabActionSpec, ...]:
        del tab
        if model.map_url is None:
            return ()
        return (_ModWebTabActionSpec(label="Open Public", url=model.map_url, new_tab=True),)

    def _render_map_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> None:
        del user, tab
        if model.map_api_url is None:
            raise ValueError("The Map tab requires a map_api_url.")
        self._ensure_map_client_assets(ui)
        container_id = self._map_container_id(model)
        canvas_id = f"{container_id}-canvas"
        canvas_frame_id = f"{container_id}-canvas-frame"
        world_id = f"{container_id}-world"
        color_id = f"{container_id}-color"
        snap_id = f"{container_id}-snap"
        status_id = f"{container_id}-status"
        notice_id = f"{container_id}-notice"
        players_id = f"{container_id}-players"
        coordinates_id = f"{container_id}-coordinates"
        prompt_id = f"{container_id}-prompt"
        prompt_title_id = f"{container_id}-prompt-title"
        prompt_form_id = f"{container_id}-prompt-form"
        prompt_input_id = f"{container_id}-prompt-input"
        prompt_submit_id = f"{container_id}-prompt-submit"
        refresh_id = f"{container_id}-refresh"
        marker_id = f"{container_id}-marker"
        line_id = f"{container_id}-line"
        read_only_note = (
            ""
            if model.can_write_map_annotations
            else (
                '<div class="mod-card mod-card-plain mod-map-note">'
                '<div class="mod-map-readonly mod-subtitle">Sign in with a `User` level account to add shared annotations.</div>'
                "</div>"
            )
        )
        navigation_controls = (
            '<div class="mod-map-toolbar-pair mod-map-toolbar-pair-tools">'
            f'<button id="{refresh_id}" type="button" class="mod-list-button secondary mod-toolbar-button mod-map-button">Refresh</button>'
            '<button type="button" data-map-action="fit" class="mod-list-button secondary mod-map-button">Fit terrain</button>'
            "</div>"
        )
        write_toolbar_controls = (
            ""
            if not model.can_write_map_annotations
            else (
                f'<div class="mod-map-toolbar-group mod-map-toolbar-group-dimension">'
                f'<select id="{world_id}" class="mod-map-select" aria-label="Map world or save"></select>'
                f'<div class="mod-map-toolbar-pair mod-map-toolbar-pair-dimension">'
                f'<input id="{color_id}" class="mod-map-color" type="color" value="#22C55E" aria-label="Annotation colour">'
                f'<label class="mod-map-toggle" for="{snap_id}"><input id="{snap_id}" type="checkbox" checked>45°</label>'
                f"</div>"
                f"</div>"
                f'<div class="mod-map-toolbar-group mod-map-toolbar-group-tools">'
                f'<div class="mod-map-toolbar-pair mod-map-toolbar-pair-tools">'
                f'<button id="{marker_id}" type="button" class="mod-list-button secondary mod-toolbar-button mod-map-button">Point</button>'
                f'<button id="{line_id}" type="button" class="mod-list-button secondary mod-toolbar-button mod-map-button">Line</button>'
                f"</div>"
                f"{navigation_controls}"
                f"</div>"
            )
        )
        map_html = ui.html(
            f"""
            <div id="{container_id}" class="mod-map-shell">
              <div class="mod-card mod-card-plain mod-tab-toolbar mod-tab-toolbar-surface mod-map-toolbar">
                <div class="mod-tab-toolbar-actions mod-map-toolbar-actions">
                  {write_toolbar_controls}
                  {"" if model.can_write_map_annotations else f'<select id="{world_id}" class="mod-map-select" aria-label="Map world or save"></select>{navigation_controls}'}
                </div>
                <div class="mod-map-draft-actions" hidden>
                  <button type="button" data-map-action="finish" class="mod-list-button mod-map-button">Finish</button>
                  <button type="button" data-map-action="undo" class="mod-list-button secondary mod-map-button">Undo point</button>
                  <button type="button" data-map-action="cancel" class="mod-list-button secondary mod-map-button">Cancel</button>
                  <span class="mod-subtitle">Click or tap to add points. Escape cancels.</span>
                </div>
              </div>
              {read_only_note}
              <div class="mod-card mod-card-plain mod-map-status-panel">
                <div id="{notice_id}" class="mod-map-notice mod-subtitle" role="status" aria-live="polite"></div>
                <div id="{status_id}" class="mod-map-status mod-subtitle" role="status" aria-live="polite">Loading map…</div>
                <div class="mod-map-live-row">
                  <div id="{players_id}" class="mod-map-players" aria-label="Online players" hidden></div>
                  <output id="{coordinates_id}" class="mod-map-coordinates mod-subtitle" aria-label="Map coordinates">Centre: —</output>
                </div>
                <form class="mod-map-coordinate-form">
                  <label>North <input name="north" type="number" step="any" required placeholder="N + / S −"></label>
                  <label>East <input name="east" type="number" step="any" required placeholder="E + / W −"></label>
                  <button type="submit" data-map-action="go" class="mod-list-button secondary mod-map-button">Go to coordinates</button>
                </form>
              </div>
              <div class="mod-card mod-card-plain mod-map-stage">
                <div id="{canvas_frame_id}" class="mod-map-canvas-frame">
                  <div id="{canvas_id}" class="mod-map-canvas"></div>
                  <div id="{prompt_id}" class="mod-map-label-prompt" role="region" aria-label="Label annotation" hidden>
                    <div id="{prompt_title_id}" class="mod-map-label-prompt-title">Label annotation</div>
                    <form id="{prompt_form_id}" class="mod-map-label-prompt-form">
                      <input
                        id="{prompt_input_id}"
                        class="mod-map-label-input"
                        type="text"
                        maxlength="80"
                        autocomplete="off"
                      spellcheck="false"
                      aria-label="Annotation label">
                      <div class="mod-map-label-prompt-actions">
                        <button id="{prompt_submit_id}" type="submit" class="mod-list-button mod-toolbar-button mod-map-button">Save</button>
                        <button type="button" data-map-action="cancel-label" class="mod-list-button secondary mod-map-button">Cancel</button>
                      </div>
                    </form>
                  </div>
                </div>
              </div>
            </div>
            """
        )
        map_html.classes("w-full")
        ui.run_javascript(
            self._map_client_bootstrap_script(
                config_payload={
                    "containerId": container_id,
                    "canvasId": canvas_id,
                    "canvasFrameId": canvas_frame_id,
                    "worldSelectId": world_id,
                    "colorInputId": color_id,
                    "snapToggleId": snap_id,
                    "statusId": status_id,
                    "noticeId": notice_id,
                    "playersId": players_id,
                    "coordinatesId": coordinates_id,
                    "promptId": prompt_id,
                    "promptTitleId": prompt_title_id,
                    "promptFormId": prompt_form_id,
                    "promptInputId": prompt_input_id,
                    "promptSubmitId": prompt_submit_id,
                    "refreshButtonId": refresh_id,
                    "markerButtonId": marker_id,
                    "lineButtonId": line_id,
                    "appName": model.app_name,
                    "nodeName": model.node_name,
                    "mapApiUrl": model.map_api_url,
                    "clientErrorUrl": "/mod-web/client-errors/map",
                    "publicMapUrl": model.map_url,
                    "canWrite": model.can_write_map_annotations,
                }
            ),
            timeout=1.0,
        )
        return None

    @staticmethod
    def _map_container_id(model: ModWebBasePageModel) -> str:
        return (
            f"mod-map-{model.node_name}-{model.app_name}".replace("_", "-")
            .replace(" ", "-")
            .replace("/", "-")
            .casefold()
        )

    @staticmethod
    def _ensure_map_client_assets(ui: ModWebUi) -> None:
        version = ModWebAppPageMixin._map_client_asset_version()
        ui.add_head_html(
            f'<link rel="stylesheet" href="/mod-web/assets/map.css?v={version}">'
            f'<script type="module" src="/mod-web/assets/map.js?v={version}"></script>'
        )

    @staticmethod
    @lru_cache(maxsize=1)
    def _map_client_stylesheet() -> str:
        directory = Path(__file__).resolve().parents[1] / "frontend" / "dist"
        return "\n".join((
            _leaflet_vendor_asset("leaflet.css"), mod_web_tooltip_css(),
            (directory / "map.css").read_text(encoding="utf-8"),
        ))

    @staticmethod
    @lru_cache(maxsize=1)
    def _map_client_script() -> str:
        path = Path(__file__).resolve().parents[1] / "frontend" / "dist" / "map.js"
        return path.read_text(encoding="utf-8")

    @staticmethod
    @lru_cache(maxsize=1)
    def _map_client_asset_version() -> str:
        content = (ModWebAppPageMixin._map_client_stylesheet() + ModWebAppPageMixin._map_client_script()).encode("utf-8")
        return hashlib.sha256(content).hexdigest()[:12]

    @staticmethod
    def _map_client_assets_html() -> str:
        return (
            f"<style>{ModWebAppPageMixin._map_client_stylesheet()}</style>"
            f'<script type="module">{ModWebAppPageMixin._map_client_script()}</script>'
        )

    @staticmethod
    def _map_client_bootstrap_script(*, config_payload: dict[str, object]) -> str:
        return """
            (() => {
              const config = __CONFIG__;
              if (window.modWebMap) {
                window.modWebMap.mount(config);
              } else {
                window.addEventListener("yukibot-map-ready", () => window.modWebMap?.mount(config), { once: true });
              }
            })();
            """.replace("__CONFIG__", json.dumps(config_payload))

    @classmethod
    def _initial_page_tab_id(
        cls,
        *,
        current_url: str,
        tabs: tuple[ModWebAppTabDefinition, ...],
    ) -> str:
        if not tabs:
            raise ValueError("Page sections are required to resolve an initial app tab.")

        query_by_key: dict[str, str] = {
            key: value for key, value in parse_qsl(urlsplit(current_url).query, keep_blank_values=True)
        }
        raw_tab_id: str | None = query_by_key.get(_APP_SECTION_QUERY_PARAM)
        if raw_tab_id is not None:
            requested_tab_id: str = raw_tab_id.strip().casefold()
            for tab in tabs:
                if tab.tab_id.casefold() == requested_tab_id:
                    return tab.tab_id
        return tabs[0].tab_id

    @staticmethod
    def _initial_page_search_query(current_url: str) -> str:
        query_by_key: dict[str, str] = {
            key: value for key, value in parse_qsl(urlsplit(current_url).query, keep_blank_values=True)
        }
        return query_by_key.get(_APP_SEARCH_QUERY_PARAM, "").strip()

    @staticmethod
    def _initial_page_mod_sort_order(current_url: str) -> ModWebModSortOrder:
        query_by_key: dict[str, str] = {
            key: value for key, value in parse_qsl(urlsplit(current_url).query, keep_blank_values=True)
        }
        raw_order: str = query_by_key.get(_APP_MOD_SORT_QUERY_PARAM, "").strip()
        try:
            return ModWebModSortOrder(raw_order)
        except ValueError:
            return ModWebModSortOrder.NEWEST

    @staticmethod
    def _replace_browser_query_value(*, ui: ModWebUi, param_name: str, value: str) -> None:
        encoded_value: str = json.dumps(value.strip())
        encoded_param: str = json.dumps(param_name)
        ui.run_javascript(
            f"""
            (() => {{
              const url = new URL(window.location.href);
              const value = {encoded_value};
              if (value) {{
                url.searchParams.set({encoded_param}, value);
              }} else {{
                url.searchParams.delete({encoded_param});
              }}
              window.history.replaceState(window.history.state, '', `${{url.pathname}}${{url.search}}${{url.hash}}`);
            }})();
            """
        )

    @classmethod
    def _replace_browser_search_query(cls, *, ui: ModWebUi, search_query: str) -> None:
        cls._replace_browser_query_value(
            ui=ui,
            param_name=_APP_SEARCH_QUERY_PARAM,
            value=search_query,
        )

    @classmethod
    def _replace_browser_mod_sort_order(cls, *, ui: ModWebUi, order: ModWebModSortOrder) -> None:
        cls._replace_browser_query_value(
            ui=ui,
            param_name=_APP_MOD_SORT_QUERY_PARAM,
            value="" if order is ModWebModSortOrder.NEWEST else order.value,
        )

    @staticmethod
    def _page_tab_url(current_url: str, *, tab_id: str) -> str:
        query_by_key: dict[str, str] = {
            key: value for key, value in parse_qsl(urlsplit(current_url).query, keep_blank_values=True)
        }
        updated_url: str = ModWebUiHelpersMixin._request_url_with_query_values(
            current_url,
            param_name=_APP_SECTION_QUERY_PARAM,
            values=(tab_id,),
        )
        current_tab_id: str = query_by_key.get(_APP_SECTION_QUERY_PARAM, "").strip().casefold()
        if current_tab_id and current_tab_id != tab_id.casefold():
            return ModWebUiHelpersMixin._request_url_with_query_values(
                updated_url,
                param_name=_APP_SEARCH_QUERY_PARAM,
                values=(),
            )
        return updated_url

    @staticmethod
    def _replace_browser_url(*, ui: ModWebUi, target_url: str) -> None:
        encoded_url: str = json.dumps(target_url)
        ui.run_javascript(f"window.history.replaceState(window.history.state, '', {encoded_url});")

    def _render_tabbed_page_sections(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        current_url: str,
        tabs: tuple[ModWebAppTabDefinition, ...],
        chat_surface: _ModWebChatSurfaceConfig | None,
        refresh_async_runtime_model: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        load_tab: Callable[[str], Awaitable[ModWebAppTabLoadResult]] | None = None,
    ) -> Callable[[ModWebBasePageModel], None] | None:
        if not tabs:
            return None

        has_local_app_properties_tab: bool = any(self._is_local_app_properties_tab(tab) for tab in tabs)
        initial_tab_id: str = self._initial_page_tab_id(current_url=current_url, tabs=tabs)
        current_section_url: str = self._page_tab_url(current_url, tab_id=initial_tab_id)
        section_model: ModWebBasePageModel = replace(
            model,
            search_query=self._initial_page_search_query(current_url),
            mod_sort_order=self._initial_page_mod_sort_order(current_url),
        )
        tab_by_id: dict[str, Tab] = {}
        section_chrome_by_tab_id: dict[str, "Element"] = {}
        section_panel_by_tab_id: dict[str, "Element"] = {}
        section_runtime_appliers: list[Callable[[ModWebBasePageModel], None]] = []
        loaded_tab_ids: set[str] = {initial_tab_id}
        loading_tab_ids: set[str] = set()
        names_revision = 0

        def names_saved() -> None:
            nonlocal names_revision
            names_revision += 1
            loaded_tab_ids.discard("mods")

        def set_section_chrome_visibility(tab_id: str) -> None:
            for chrome_tab_id, chrome in section_chrome_by_tab_id.items():
                if chrome_tab_id == tab_id:
                    chrome.style(remove="display: none;")
                else:
                    chrome.style(add="display: none;")

        def render_section_chrome(
            *,
            tab: ModWebAppTabDefinition,
            tab_model: ModWebBasePageModel,
            tab_chat_surface: _ModWebChatSurfaceConfig | None,
        ) -> _ModWebSectionChromeBindings:
            section_actions: tuple[_ModWebTabActionSpec, ...] = self._page_tab_actions(
                model=tab_model,
                user=user,
                tab=tab,
                chat_surface=tab_chat_surface,
            )
            if tab.builtin_kind is ModWebAppSectionKind.CHAT:
                if tab_chat_surface is None:
                    raise ValueError("The Chat tab requires a chat surface configuration.")
                with ui.row().classes("mod-section-chrome-badge-row items-center justify-start gap-2 flex-wrap"):
                    if tab_chat_surface.map_url is not None:
                        self._badge_link(
                            ui=ui,
                            text="Map",
                            tone="purple",
                            url=tab_chat_surface.map_url,
                            new_tab=True,
                        )
                    endpoint_label, endpoint_tooltip, endpoint_tooltip_content = self._render_chat_endpoint_badge(
                        ui=ui,
                        snapshot=tab_chat_surface.panel.initial_snapshot,
                    )
                show_fake_chat = (
                    tab_chat_surface.publish_fake_event is not None
                    and self._user_has_level(user, Power_Level.root)
                )
                if section_actions or show_fake_chat:
                    with ui.row().classes("mod-section-chrome-actions items-center justify-start gap-2 flex-wrap"):
                        for action in section_actions:
                            self._action_link(
                                ui=ui,
                                label=action.label,
                                url=action.url,
                                compact=True,
                                extra_classes=action.extra_classes,
                                new_tab=action.new_tab,
                            )
                        if show_fake_chat:
                            assert tab_chat_surface.publish_fake_event is not None
                            self._render_fake_chat_preview_control(
                                ui=ui,
                                user=user,
                                app_name=tab_chat_surface.panel.initial_snapshot.room_id,
                                app_friendly=tab_chat_surface.app_friendly,
                                publish_event=tab_chat_surface.publish_fake_event,
                            )
                return _ModWebSectionChromeBindings(
                    endpoint_count_label=endpoint_label,
                    endpoint_count_tooltip=endpoint_tooltip,
                    endpoint_count_tooltip_content=endpoint_tooltip_content,
                )

            section_badges: tuple[_ModWebBadgeSpec, ...] = self._page_section_badges(
                model=tab_model,
                user=user,
                tab=tab,
            )
            if section_badges:
                with ui.row().classes("mod-section-chrome-badge-row items-center justify-start gap-2 flex-wrap"):
                    for badge in section_badges:
                        self._badge(ui=ui, text=badge.text, tone=badge.tone)
                    mod_update_check_badge: Label | None = None
                    if tab.builtin_kind is ModWebAppSectionKind.MODS:
                        mod_update_check_badge = self._badge(ui=ui, text="Checking", tone="grey")
                        self._set_element_visibility(mod_update_check_badge, visible=False)
            else:
                mod_update_check_badge = None
            if section_actions:
                with ui.row().classes("mod-section-chrome-actions items-center justify-start gap-2 flex-wrap"):
                    for action in section_actions:
                        self._action_link(
                            ui=ui,
                            label=action.label,
                            url=action.url,
                            compact=True,
                            extra_classes=action.extra_classes,
                            new_tab=action.new_tab,
                        )
            return _ModWebSectionChromeBindings(mod_update_check_badge=mod_update_check_badge)

        def render_section(
            *,
            tab: ModWebAppTabDefinition,
            tab_model: ModWebBasePageModel,
            tab_chat_surface: _ModWebChatSurfaceConfig | None,
        ) -> None:
            chrome = section_chrome_by_tab_id[tab.tab_id]
            chrome.clear()
            with chrome:
                chrome_bindings = render_section_chrome(
                    tab=tab,
                    tab_model=tab_model,
                    tab_chat_surface=tab_chat_surface,
                )

            panel = section_panel_by_tab_id[tab.tab_id]
            panel.clear()
            with panel:
                section_runtime_model = self._render_page_section(
                    ui=ui,
                    model=tab_model,
                    user=user,
                    tab=tab,
                    chat_surface=tab_chat_surface,
                    refresh_async_runtime_model=refresh_async_runtime_model,
                    chat_endpoint_count_label=chrome_bindings.endpoint_count_label,
                    chat_endpoint_tooltip=chrome_bindings.endpoint_count_tooltip,
                    chat_endpoint_tooltip_content=chrome_bindings.endpoint_count_tooltip_content,
                    mod_update_check_badge=chrome_bindings.mod_update_check_badge,
                    on_names_saved=names_saved,
                )
            if section_runtime_model is not None:
                section_runtime_appliers.append(section_runtime_model)

        async def sync_section(event: ModWebValueContainer) -> None:
            nonlocal current_section_url
            next_tab_id: str = _value_as_text(event).strip()
            if next_tab_id not in tab_by_id:
                return
            current_section_url = self._page_tab_url(current_section_url, tab_id=next_tab_id)
            self._replace_browser_url(ui=ui, target_url=current_section_url)
            set_section_chrome_visibility(next_tab_id)
            if next_tab_id in loaded_tab_ids or next_tab_id in loading_tab_ids:
                return
            next_tab = next(tab for tab in tabs if tab.tab_id == next_tab_id)
            if self._is_local_app_properties_tab(next_tab):
                render_section(
                    tab=next_tab,
                    tab_model=section_model,
                    tab_chat_surface=None,
                )
                loaded_tab_ids.add(next_tab_id)
                return
            if load_tab is None:
                ui.navigate.to(current_section_url)
                return

            loading_tab_ids.add(next_tab_id)
            target_panel = section_panel_by_tab_id[next_tab_id]
            target_panel.clear()
            with target_panel:
                ui.label("Loading tab…").classes("mod-subtitle text-sm mod-tab-loading").props(
                    "role=status aria-live=polite"
                )
            try:
                while True:
                    loading_names_revision = names_revision
                    loaded = await load_tab(next_tab_id)
                    if not self._ui_client_is_alive(ui=ui):
                        return
                    if next_tab_id != "mods" or loading_names_revision == names_revision:
                        break
                render_section(
                    tab=next_tab,
                    tab_model=loaded.model,
                    tab_chat_surface=loaded.chat_surface,
                )
                loaded_tab_ids.add(next_tab_id)
            except Exception as xcp:
                log.warning(
                    "App tab load failed: node=%s app=%s tab=%s error=%s",
                    model.node_name,
                    model.app_name,
                    next_tab_id,
                    xcp,
                )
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
                loading_tab_ids.discard(next_tab_id)

        with ui.column().classes("mod-section-layout w-full"):
            with ui.row().classes("mod-section-strip w-full items-start gap-3 flex-wrap"):
                with ui.element("div").classes("mod-section-tabs-shell"):
                    with (
                        ui.tabs(value=initial_tab_id, on_change=sync_section)
                        .classes("mod-section-tabs")
                        .props("aria-label=App sections")
                    ) as section_tabs:
                        for tab in tabs:
                            tab_element = ui.tab(tab.tab_id, label=tab.label, icon=tab.icon)
                            tab_by_id[tab.tab_id] = tab_element
                            self._attach_badge_tooltip(
                                ui=ui,
                                target=tab_element,
                                text=f"Open {tab.label} section",
                            )
            with ui.row().classes("mod-section-chrome w-full items-start justify-start gap-3 flex-wrap"):
                for tab in tabs:
                    chrome_classes = "mod-section-chrome-panel items-start justify-start gap-3 flex-wrap"
                    if tab.builtin_kind is ModWebAppSectionKind.CHAT:
                        chrome_classes += " mod-section-chrome-chat"
                    section_chrome_by_tab_id[tab.tab_id] = ui.row().classes(chrome_classes)
            with ui.tab_panels(
                section_tabs,
                value=initial_tab_id,
                animated=False,
            ).classes("mod-section-panels w-full"):
                for tab in tabs:
                    section_panel_by_tab_id[tab.tab_id] = (
                        ui.tab_panel(tab_by_id[tab.tab_id]).classes("mod-section-panel w-full")
                    )
            initial_tab = next(tab for tab in tabs if tab.tab_id == initial_tab_id)
            render_section(
                tab=initial_tab,
                tab_model=section_model,
                tab_chat_surface=chat_surface,
            )
            set_section_chrome_visibility(initial_tab_id)
        if current_url != current_section_url:
            self._replace_browser_url(ui=ui, target_url=current_section_url)
        if not section_runtime_appliers and not has_local_app_properties_tab:
            return None

        def apply_section_runtime_model(runtime_model: ModWebBasePageModel) -> None:
            nonlocal section_model
            section_model = runtime_model
            for apply_runtime_model in section_runtime_appliers:
                apply_runtime_model(runtime_model)

        return apply_section_runtime_model

    def _render_page_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
        chat_surface: _ModWebChatSurfaceConfig | None,
        refresh_async_runtime_model: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        chat_endpoint_count_label: Label | None = None,
        chat_endpoint_tooltip: Tooltip | None = None,
        chat_endpoint_tooltip_content: Html | None = None,
        mod_update_check_badge: Label | None = None,
        on_names_saved: Callable[[], None] | None = None,
    ) -> Callable[[ModWebBasePageModel], None] | None:
        if tab.builtin_kind is None:
            if tab.render_handler_name is None:
                raise ValueError(f"Custom app tab {tab.tab_id} is missing its render handler.")
            if tab.render_handler_name == "_render_names_section":
                self._render_names_section(ui=ui, model=model, user=user, tab=tab, on_saved=on_names_saved)
                return None
            render_handler = getattr(self, tab.render_handler_name, None)
            if render_handler is None:
                raise ValueError(f"Unknown app tab render handler: {tab.render_handler_name}")
            return render_handler(ui=ui, model=model, user=user, tab=tab)

        match tab.builtin_kind:
            case ModWebAppSectionKind.UPDATE:
                return self._render_update_section(
                    ui=ui,
                    model=model,
                    user=user,
                    refresh_async_runtime_model=refresh_async_runtime_model,
                )
            case ModWebAppSectionKind.MODS:
                if not isinstance(model, ModWebPageModel):
                    raise TypeError("The Mods section requires a full mod page model.")
                self._render_mods_section(
                    ui=ui,
                    model=model,
                    user=user,
                    mod_update_check_badge=mod_update_check_badge,
                )
                return None
            case ModWebAppSectionKind.CONFIGS:
                self._render_config_editor(ui=ui, model=model, user=user)
                return None
            case ModWebAppSectionKind.SETTINGS:
                self._render_settings_editor(ui=ui, model=model, user=user)
                return None
            case ModWebAppSectionKind.SAVES:
                self._render_saves_editor(ui=ui, model=model, user=user)
                return None
            case ModWebAppSectionKind.CONSOLE:
                return self._render_console_editor(ui=ui, model=model, user=user)
            case ModWebAppSectionKind.CHAT:
                if chat_surface is None:
                    raise ValueError("The Chat section requires a chat surface configuration.")
                return self._render_chat_section(
                    ui=ui,
                    chat_surface=chat_surface,
                    endpoint_count_label=chat_endpoint_count_label,
                    endpoint_count_tooltip=chat_endpoint_tooltip,
                    endpoint_count_tooltip_content=chat_endpoint_tooltip_content,
                )
            case _:
                assert_never(tab.builtin_kind)

    def _render_blueprints_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> None:
        del tab
        self._render_blueprints_editor(ui=ui, model=model, user=user)
        return None

    @staticmethod
    def _resolve_client_pack_mod_names(
        *,
        mods: tuple[NodeModEntry, ...],
        optional_ids: frozenset[str],
        choice_ids: dict[str, str],
    ) -> tuple[str, ...]:
        client_pack_entries = tuple(
            entry
            for entry in mods
            if entry.source is ModSourceKind.LOCAL and entry.client_pack_eligible
        )
        optional_entries: dict[str, NodeModEntry] = {
            entry.id: entry
            for entry in client_pack_entries
            if entry.client_pack.policy is ClientPackPolicy.OPTIONAL
        }
        unknown_optional_ids: frozenset[str] = optional_ids.difference(optional_entries)
        if unknown_optional_ids:
            raise ValueError(f"Unknown optional client-pack mods: {', '.join(sorted(unknown_optional_ids))}")

        choice_groups: dict[str, frozenset[str]] = {}
        for entry in client_pack_entries:
            if entry.client_pack.policy is not ClientPackPolicy.ALTERNATIVE:
                continue
            group_name: str | None = entry.client_pack.choice_group
            if group_name is None:
                raise ValueError(f"Alternative client-pack mod {entry.name!r} has no choice group.")
            choice_groups[group_name] = choice_groups.get(group_name, frozenset()).union({entry.id})
        if choice_ids.keys() != choice_groups.keys():
            raise ValueError("Every client-pack choice group requires one selection.")
        for group_name, selected_id in choice_ids.items():
            if selected_id not in choice_groups[group_name]:
                raise ValueError(f"Invalid selection {selected_id!r} for client-pack group {group_name!r}.")

        return tuple(
            entry.name
            for entry in client_pack_entries
            if (
                entry.client_pack.policy is ClientPackPolicy.REQUIRED
                or (entry.client_pack.policy is ClientPackPolicy.OPTIONAL and entry.id in optional_ids)
                or (
                    entry.client_pack.policy is ClientPackPolicy.ALTERNATIVE
                    and entry.client_pack.choice_group is not None
                    and choice_ids[entry.client_pack.choice_group] == entry.id
                )
            )
        )

    @staticmethod
    def _mod_download_url(*, model: ModWebPageModel, entry: NodeModEntry) -> str | None:
        """Return an ID-keyed local download URL, preserving old local models."""

        if entry.source is not ModSourceKind.LOCAL:
            return None
        url = model.mod_download_urls.get(entry.id)
        if url is not None:
            return url
        return model.mod_download_urls.get(entry.name)

    @staticmethod
    def _client_pack_format_options(app_scope: str | None) -> dict[str, str]:
        options: dict[str, str] = {}
        if mod_capabilities_for_scope(app_scope).supports_launcher_formats:
            options.update(
                {
                    PackFormat.MODRINTH.value: "Modrinth (.mrpack)",
                    PackFormat.CURSEFORGE.value: "CurseForge ZIP",
                }
            )
        options[PackFormat.GENERIC_ZIP.value] = "Generic ZIP"
        return options

    @staticmethod
    def _default_client_pack_format(app_scope: str | None) -> PackFormat:
        if mod_capabilities_for_scope(app_scope).supports_launcher_formats:
            return PackFormat.MODRINTH
        return PackFormat.GENERIC_ZIP

    @staticmethod
    def _supported_client_pack_version(model: ModWebPageModel) -> str | None:
        if not mod_capabilities_for_scope(model.app_scope).supports_client_pack:
            return None
        return model.client_pack_published_version

    @staticmethod
    def _supports_client_pack(model: ModWebPageModel) -> bool:
        return mod_capabilities_for_scope(model.app_scope).supports_client_pack

    @staticmethod
    def _render_modlist(
        mods: tuple[NodeModEntry, ...],
        *,
        instance_name: str,
        pack_version: str | None,
        output_format: ModWebModlistFormat,
        include_version: bool,
        include_filename: bool,
        include_pack_version: bool = True,
        include_disabled: bool = False,
        include_builtin: bool = False,
        include_client: bool = True,
    ) -> str:
        ordered_mods = tuple(
            sorted(
                (
                    entry
                    for entry in mods
                    if (include_disabled or entry.placement is not ModPlacement.SERVER_DISABLED)
                    and (include_builtin or entry.mod_type is not ModType.BUILTIN)
                    and (include_client or entry.mod_type is not ModType.CLIENT)
                ),
                key=lambda entry: (entry.friendly.casefold(), entry.name.casefold()),
            )
        )

        def is_optional(entry: NodeModEntry) -> bool:
            client_requirement = ModWebServiceSupport._mod_client_requirement(entry)
            if client_requirement is not None:
                return client_requirement == "Optional"
            return entry.client_pack.policy is ClientPackPolicy.OPTIONAL

        def structured_item(entry: NodeModEntry) -> dict[str, object]:
            item: dict[str, object] = {"name": entry.friendly}
            if include_version:
                item["version"] = entry.version
            if include_filename:
                item["filename"] = entry.archive_name
            if is_optional(entry):
                item["optional"] = True
            return item

        def display_line(entry: NodeModEntry, escape_text: Callable[[str], str]) -> str:
            parts: list[str] = [escape_text(entry.friendly)]
            if is_optional(entry):
                parts.append("[Optional]")
            if include_version:
                parts.append(f"[{escape_text(entry.version or 'Unknown')}]")
            if include_filename:
                parts.append(f"({escape_text(entry.archive_name)})")
            return " ".join(parts)

        def markdown_text(value: str) -> str:
            escaped = value.replace("\\", "\\\\").replace("\n", " ")
            for character in "`*_[]<>":
                escaped = escaped.replace(character, f"\\{character}")
            return escaped

        def discord_text(value: str) -> str:
            escaped = value.replace("\\", "\\\\").replace("\n", " ")
            for character in "*_~|":
                escaped = escaped.replace(character, f"\\{character}")
            return escaped

        def discord_code(value: str) -> str:
            delimiter = "`"
            while delimiter in value:
                delimiter += "`"
            return f"{delimiter}{value}{delimiter}"

        version_label = pack_version or "Unpublished"
        plaintext_heading = f"{instance_name} [{version_label}]" if include_pack_version else instance_name

        match output_format:
            case ModWebModlistFormat.PLAINTEXT:
                body = "\n".join(display_line(entry, lambda value: value) for entry in ordered_mods)
                return f"{plaintext_heading}\n\n{body}" if body else plaintext_heading
            case ModWebModlistFormat.JSON:
                payload = [structured_item(entry) for entry in ordered_mods]
                return json.dumps(payload, ensure_ascii=False, indent=4)
            case ModWebModlistFormat.JSONL:
                return "\n".join(json.dumps(structured_item(entry), ensure_ascii=False) for entry in ordered_mods)
            case ModWebModlistFormat.CSV:
                columns = ["name"]
                if include_version:
                    columns.append("version")
                if include_filename:
                    columns.append("filename")
                if any(is_optional(entry) for entry in ordered_mods):
                    columns.append("optional")
                output = StringIO(newline="")
                writer = csv.writer(output, lineterminator="\n")
                writer.writerow(columns)
                for entry in ordered_mods:
                    item = structured_item(entry)
                    row: list[object] = []
                    for column in columns:
                        value = item.get(column)
                        row.append(value if value is not None else "")
                    writer.writerow(row)
                return output.getvalue().rstrip("\n")
            case ModWebModlistFormat.MARKDOWN_GFM:

                def markdown_cell(value: str) -> str:
                    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")

                columns = ["Name"]
                if include_version:
                    columns.append("Version")
                if include_filename:
                    columns.append("Filename")
                header = f"| {' | '.join(columns)} |"
                separator = f"| {' | '.join('---' for _column in columns)} |"
                rows: list[str] = [header, separator]
                for entry in ordered_mods:
                    display_name = markdown_cell(entry.friendly)
                    if is_optional(entry):
                        display_name = f"{display_name} [Optional]"
                    cells = [display_name]
                    if include_version:
                        cells.append(markdown_cell(entry.version or "Unknown"))
                    if include_filename:
                        cells.append(markdown_cell(entry.archive_name))
                    rows.append(f"| {' | '.join(cells)} |")
                heading = (
                    f"# {markdown_text(instance_name)} [{markdown_text(version_label)}]"
                    if include_pack_version
                    else f"# {markdown_text(instance_name)}"
                )
                body = "\n".join(rows)
                return f"{heading}\n\n{body}"
            case ModWebModlistFormat.MARKDOWN_COMMONMARK:
                body = "\n".join(f"- {display_line(entry, markdown_text)}" for entry in ordered_mods)
                heading = (
                    f"# {markdown_text(instance_name)} [{markdown_text(version_label)}]"
                    if include_pack_version
                    else f"# {markdown_text(instance_name)}"
                )
                return f"{heading}\n\n{body}" if body else heading
            case ModWebModlistFormat.DISCORD:
                lines: list[str] = []
                for entry in ordered_mods:
                    parts = [f"**{discord_text(entry.friendly)}**"]
                    if is_optional(entry):
                        parts.append("[Optional]")
                    if include_version:
                        parts.append(f"[{discord_code(entry.version or 'Unknown')}]")
                    if include_filename:
                        parts.append(f"({discord_code(entry.archive_name)})")
                    lines.append(f"- {' '.join(parts)}")
                heading = (
                    f"**{discord_text(instance_name)} [{discord_text(version_label)}]**"
                    if include_pack_version
                    else f"**{discord_text(instance_name)}**"
                )
                body = "\n".join(lines)
                return f"{heading}\n\n{body}" if body else heading
            case _:
                assert_never(output_format)

    @staticmethod
    def _show_client_pack_kubejs_toggle(
        app_scope: str | None,
        scripts: tuple[ClientPackKubeJsScript, ...],
    ) -> bool:
        return (
            app_scope is not None and app_scope.casefold() == "minecraft" and any(script.included for script in scripts)
        )


    def _render_gmod_workshop_source_panel(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
        source_status: NodeModSourceStatus,
    ) -> None:
        """Render GMod's source-owned Workshop controls above its mod rows."""

        workshop_state = source_status.gmod_workshop_state
        if source_status.source is not ModSourceKind.STEAM_WORKSHOP or workshop_state is None:
            return
        collection_id = workshop_state.collection_id
        collection_title = workshop_state.collection_title
        collection_is_configured = collection_id is not None
        collection_label = (
            "Collection: Disabled"
            if collection_id is None
            else (
                f"Collection: {collection_id}"
                if collection_title is None
                else f"Collection: {collection_title} ({collection_id})"
            )
        )
        server_mounted_count = workshop_state.server_mounted_count
        auto_update_enabled = workshop_state.auto_update
        client_required_count = workshop_state.client_required_count
        can_manage = self._user_has_level(user, Power_Level.sudo)

        async def apply_refresh() -> None:
            try:
                await self._refresh_mod_source(
                    model=model,
                    source=ModSourceKind.STEAM_WORKSHOP,
                    user=user,
                )
            except Exception as xcp:
                ui.notify(f"Steam Workshop refresh failed: {xcp}", type="negative")
                return
            ui.notify("Steam Workshop refreshed.", type="positive")
            self._guarded_reload(ui=ui)

        async def save_collection(collection_value: str) -> None:
            try:
                await self._update_gmod_workshop_collection(
                    model=model,
                    collection_id=collection_value,
                    user=user,
                )
            except Exception as xcp:
                ui.notify(f"Workshop collection update failed: {xcp}", type="negative")
                return
            ui.notify("Collection saved; applies on next start.", type="positive")
            self._guarded_reload(ui=ui)

        async def add_client_content(item_reference: str) -> bool:
            try:
                await self._add_gmod_workshop_client_content(
                    model=model,
                    item_reference=item_reference,
                    user=user,
                )
            except Exception as xcp:
                ui.notify(f"Workshop item add failed: {xcp}", type="negative")
                return False
            ui.notify("Workshop item added as client content; manifest regenerated.", type="positive")
            self._guarded_reload(ui=ui)
            return True

        with ui.card().classes("mod-setting-card w-full"):
            with ui.column().classes("w-full flex-wrap gap-3").style(
                "flex-direction: row; align-items: center; justify-content: space-between;"
            ):
                with ui.row().classes("items-center gap-3 flex-wrap"):
                    ui.label("Steam Workshop").classes("text-lg font-black mod-title-small")
                    if not source_status.healthy:
                        ui.label("Warning").classes("mod-pill blocked")
                    if collection_is_configured:
                        collection_link = ui.link(
                            collection_label,
                            "https://steamcommunity.com/sharedfiles/filedetails/"
                            f"?{urlencode({'id': collection_id})}",
                            new_tab=True,
                        )
                        collection_link.classes("mod-subtitle text-sm underline")
                        collection_link.props('rel="noopener noreferrer"')
                    else:
                        ui.label(collection_label).classes("mod-subtitle text-sm")
                    if source_status.healthy:
                        if server_mounted_count:
                            ui.label(f"{server_mounted_count} mounted").classes("mod-pill")
                        if client_required_count:
                            ui.label(f"{client_required_count} client entries").classes("mod-pill")
                        if not server_mounted_count and not client_required_count:
                            ui.label("No Workshop content configured.").classes("mod-subtitle text-sm")

                if source_status.gmod_workshop_state is not None:
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        if collection_is_configured:

                            async def update_auto_update(event: object) -> None:
                                enabled = _value_as_object(event)
                                if not isinstance(enabled, bool):
                                    raise TypeError("Workshop auto-update control returned an invalid value.")
                                try:
                                    await self._update_gmod_workshop_auto_update(
                                        model=model,
                                        enabled=enabled,
                                        user=user,
                                    )
                                except Exception as xcp:
                                    ui.notify(f"Workshop auto-update update failed: {xcp}", type="negative")
                                    return
                                ui.notify("Auto-update saved; applies on next start.", type="positive")
                                self._guarded_reload(ui=ui)

                            auto_update_control = ui.switch(
                                "Auto-update Workshop collection",
                                value=auto_update_enabled,
                                on_change=update_auto_update,
                            ).classes("mod-app-details-toggle")
                            if not can_manage:
                                auto_update_control.disable()

                        with ui.dialog() as collection_dialog:
                            with ui.card().classes("mod-card mod-dialog-card"):
                                with ui.column().classes("w-full gap-4 p-5"):
                                    ui.label("Edit Workshop Collection").classes(
                                        "text-xl font-black mod-title-small"
                                    )
                                    ui.label("Leave blank to disable the collection.").classes(
                                        "mod-subtitle text-sm"
                                    )
                                    collection_input = ui.input(
                                        "Collection ID",
                                        value="" if collection_id is None else collection_id,
                                    ).classes("w-full mod-config-input")

                                    async def submit_collection() -> None:
                                        await save_collection(_value_as_text(collection_input))

                                    with ui.row().classes("w-full justify-end gap-2"):
                                        ui.button("Cancel", on_click=collection_dialog.close).classes(
                                            "mod-list-button secondary"
                                        )
                                        collection_save_button = ui.button(
                                            "Save collection",
                                            on_click=submit_collection,
                                        ).classes("mod-list-button")
                                        if not can_manage:
                                            collection_save_button.disable()
                        collection_button = ui.button(
                            "Edit collection" if collection_is_configured else "Set collection",
                            on_click=collection_dialog.open,
                        ).classes("mod-list-button secondary")
                        if not can_manage:
                            collection_button.disable()

                        with ui.dialog() as add_client_content_dialog:
                            with ui.card().classes("mod-card mod-dialog-card"):
                                with ui.column().classes("w-full gap-4 p-5"):
                                    ui.label("Add Workshop Item").classes(
                                        "text-xl font-black mod-title-small"
                                    )
                                    ui.label(
                                        "Adds client-required content without changing the collection."
                                    ).classes("mod-subtitle text-sm")
                                    add_input = ui.input(
                                        "Workshop ID or URL",
                                        placeholder=(
                                            "123456789 or https://steamcommunity.com/sharedfiles/filedetails/?id=123456789"
                                        ),
                                    ).classes("w-full mod-config-input")

                                    async def submit_client_content_item() -> None:
                                        item_reference = _value_as_text(add_input)
                                        if not item_reference.strip():
                                            ui.notify("Enter a Workshop ID or URL.", type="warning")
                                            return
                                        if await add_client_content(item_reference):
                                            add_client_content_dialog.close()

                                    with ui.row().classes("w-full justify-end gap-2"):
                                        ui.button("Cancel", on_click=add_client_content_dialog.close).classes(
                                            "mod-list-button secondary"
                                        )
                                        add_button = ui.button(
                                            "Add item",
                                            on_click=submit_client_content_item,
                                        ).classes("mod-list-button")
                                        if not can_manage:
                                            add_button.disable()
                        add_client_content_button = ui.button(
                            "Add Workshop item",
                            on_click=add_client_content_dialog.open,
                        ).classes("mod-list-button secondary")
                        if not can_manage:
                            add_client_content_button.disable()

                        refresh_button = ui.button("Refresh", on_click=apply_refresh).classes("mod-list-button")
                        if not can_manage:
                            refresh_button.disable()
                if source_status.warning is not None:
                    ui.label(source_status.warning).classes("w-full mod-subtitle text-sm")
                if not can_manage:
                    ui.label("Sudo access is required to manage Workshop content.").classes(
                        "w-full mod-subtitle text-sm"
                    )

    @staticmethod
    def _restore_virtual_mod_scroll_position(
        *,
        ui: ModWebUi,
        node_name: str,
        app_name: str,
    ) -> None:
        storage_key: str = f"mod-web:mods-scroll:{node_name}:{app_name}"
        encoded_storage_key: str = json.dumps(storage_key)
        ui.run_javascript(
            f"""
            (() => {{
              const storageKey = {encoded_storage_key};
              const selector = '.mod-virtual-mod-table .q-table__middle';
              const readPosition = () => {{
                try {{
                  const stored = window.sessionStorage.getItem(storageKey);
                  const position = stored === null ? 0 : Number(stored);
                  return Number.isFinite(position) && position >= 0 ? position : 0;
                }} catch (_error) {{
                  return 0;
                }}
              }};
              const writePosition = (position) => {{
                try {{
                  window.sessionStorage.setItem(storageKey, String(position));
                }} catch (_error) {{
                  // Storage can be unavailable in privacy-restricted browser contexts.
                }}
              }};
              const restore = () => {{
                const scroller = document.querySelector(selector);
                if (!(scroller instanceof HTMLElement)) return false;
                if (scroller.dataset.modScrollStorageKey !== storageKey) {{
                  scroller.dataset.modScrollStorageKey = storageKey;
                  scroller.addEventListener(
                    'scroll',
                    () => writePosition(scroller.scrollTop),
                    {{ passive: true }},
                  );
                }}
                scroller.scrollTop = readPosition();
                return true;
              }};
              if (!restore()) requestAnimationFrame(restore);
              setTimeout(restore, 120);
            }})();
            """
        )

    def _render_app_properties_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> Callable[[ModWebBasePageModel], None] | None:
        del tab
        can_manage_app_state: bool = self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.ENABLE)
        )
        can_edit_app_details: bool = self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.UPDATE_DETAILS)
        )
        can_delete_instance: bool = self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.DELETE)
        )
        steam_game_server_login_token_status = model.steam_game_server_login_token_status
        can_manage_steam_game_server_login_token: bool = (
            steam_game_server_login_token_status is not None
            and self._user_has_level(
                user,
                required_app_mutation_level(NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN),
            )
        )
        if not can_manage_app_state and not can_edit_app_details:
            self._render_flat_tab_empty_state(
                ui=ui,
                title="Properties",
                description="App properties are unavailable for this user.",
            )
            return None

        friendly_name_input: Input | None = None
        title_font_select: Select | None = None
        notes_input: Input | None = None
        running_cpu_points_input: Input | None = None
        running_ram_points_input: Input | None = None
        startup_cpu_points_input: Input | None = None
        startup_ram_points_input: Input | None = None
        steam_update_enabled_checkbox: Checkbox | None = None
        steam_update_branch_select: Select | None = None
        steam_game_server_login_token_input: Input | None = None
        steam_game_server_login_token_save_button: Button | None = None
        steam_game_server_login_token_clear_dialog: Dialog | None = None
        steam_game_server_login_token_clear_submit_button: Button | None = None
        lifecycle_started_checkbox: Checkbox | None = None
        lifecycle_stopped_checkbox: Checkbox | None = None
        lifecycle_crashed_checkbox: Checkbox | None = None
        relay_notice_player_session_checkbox: Checkbox | None = None
        relay_notice_player_death_checkbox: Checkbox | None = None
        relay_notice_progress_checkbox: Checkbox | None = None
        relay_advancements_checkbox: Checkbox | None = None
        factorio_chat_relay_use_shout_checkbox: Checkbox | None = None
        rcon_requires_online_players_checkbox: Checkbox | None = None
        save_properties_button: Button | None = None
        instance_state_button: Button | None = None
        delete_instance_dialog: Dialog | None = None
        delete_instance_submit_button: Button | None = None
        activity_provider_checkboxes: list[tuple[str, Checkbox]] = []
        current_runtime_model: ModWebBasePageModel = model
        steam_update_preset = self._details_steam_update_preset(model.app_name) if model.steam_update_supported else None
        steam_update_branch_options = self._details_steam_update_branch_options(
            app_name=model.app_name,
            update_info=model.update_info,
        )
        steam_update_selected_branch = self._details_steam_update_selected_branch(
            app_name=model.app_name,
            update_info=model.update_info,
        )
        steam_update_app_id = self._details_steam_update_app_id(
            app_name=model.app_name,
            update_info=model.update_info,
        )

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

        def _parse_optional_positive_int(*, raw_value: str, field_label: str) -> int | None:
            value = raw_value.strip()
            if not value:
                return None
            try:
                parsed = int(value)
            except ValueError as xcp:
                raise ValueError(f"{field_label} must be a whole number.") from xcp
            if parsed < 0:
                raise ValueError(f"{field_label} must not be negative.")
            return None if parsed == 0 else parsed

        def _sync_steam_update_controls() -> None:
            if steam_update_enabled_checkbox is None or steam_update_branch_select is None:
                return
            if bool(_value_as_object(steam_update_enabled_checkbox)):
                steam_update_branch_select.enable()
                return
            steam_update_branch_select.disable()

        def _properties_toggle(
            *,
            label: str,
            value: bool,
            on_change: Callable[[object], object] | None = None,
        ) -> Checkbox:
            return ui.checkbox(label, value=value, on_change=on_change).props("dense").classes("mod-app-details-toggle")

        async def _submit_steam_game_server_login_token() -> None:
            token_input = steam_game_server_login_token_input
            if token_input is None:
                raise RuntimeError("Steam game server login token input was not rendered.")
            token = _value_as_text(token_input).strip()
            if not token:
                ui.notify("Steam game server login token must not be empty.", type="negative")
                return
            try:
                result = await self._mutate_app(
                    model=current_runtime_model,
                    action=NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN,
                    user=user,
                    steam_game_server_login_token=token,
                )
            except Exception as xcp:
                log.warning(
                    "Steam game server login token update failed: node=%s app=%s error_type=%s",
                    current_runtime_model.node_name,
                    current_runtime_model.app_name,
                    type(xcp).__name__,
                )
                ui.notify("Unable to update the Steam game server login token.", type="negative")
                return
            token_input.set_value("")
            ui.notify(result.message, type="positive")
            self._guarded_reload(ui=ui)

        async def _handle_steam_game_server_login_token_save(_: object | None = None) -> None:
            if steam_game_server_login_token_save_button is None:
                raise RuntimeError("Steam game server login token Save button was not rendered.")
            await self._run_with_loading_button(
                button=steam_game_server_login_token_save_button,
                action=_submit_steam_game_server_login_token,
            )

        async def _clear_steam_game_server_login_token() -> None:
            try:
                result = await self._mutate_app(
                    model=current_runtime_model,
                    action=NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN,
                    user=user,
                )
            except Exception as xcp:
                log.warning(
                    "Steam game server login token removal failed: node=%s app=%s error_type=%s",
                    current_runtime_model.node_name,
                    current_runtime_model.app_name,
                    type(xcp).__name__,
                )
                ui.notify("Unable to remove the Steam game server login token.", type="negative")
                return
            if steam_game_server_login_token_clear_dialog is not None:
                steam_game_server_login_token_clear_dialog.close()
            ui.notify(result.message, type="positive")
            self._guarded_reload(ui=ui)

        async def _handle_steam_game_server_login_token_clear(_: object | None = None) -> None:
            if steam_game_server_login_token_clear_submit_button is None:
                raise RuntimeError("Steam game server login token removal button was not rendered.")
            await self._run_with_loading_button(
                button=steam_game_server_login_token_clear_submit_button,
                action=_clear_steam_game_server_login_token,
            )

        def _open_steam_game_server_login_token_clear_dialog() -> None:
            nonlocal steam_game_server_login_token_clear_dialog
            nonlocal steam_game_server_login_token_clear_submit_button
            if steam_game_server_login_token_clear_dialog is None:
                with ui.dialog() as created_dialog:
                    steam_game_server_login_token_clear_dialog = created_dialog
                    with ui.card().classes("mod-card mod-dialog-card"):
                        with ui.column().classes("w-full gap-4 p-5"):
                            with ui.column().classes("gap-1"):
                                ui.label("Remove Steam game server login token?").classes(
                                    "text-xl font-black mod-title-small"
                                )
                                ui.label(
                                    "The app will use anonymous Steam server login after its next restart."
                                ).classes("mod-subtitle text-sm")
                            with ui.row().classes("w-full justify-end gap-2"):
                                ui.button("Cancel", on_click=created_dialog.close).classes("mod-list-button secondary")
                                steam_game_server_login_token_clear_submit_button = ui.button(
                                    "Remove Token",
                                    on_click=_handle_steam_game_server_login_token_clear,
                                ).classes("mod-list-button danger")
            steam_game_server_login_token_clear_dialog.open()

        async def _submit_properties() -> None:
            if (
                friendly_name_input is None
                or title_font_select is None
                or notes_input is None
                or running_cpu_points_input is None
                or running_ram_points_input is None
                or startup_cpu_points_input is None
                or startup_ram_points_input is None
                or lifecycle_started_checkbox is None
                or lifecycle_stopped_checkbox is None
                or lifecycle_crashed_checkbox is None
            ):
                raise RuntimeError("App property controls were not rendered.")
            next_friendly_name: str = _value_as_text(friendly_name_input).strip()
            if not next_friendly_name:
                ui.notify("Friendly name must not be empty.", type="negative")
                return
            if len(next_friendly_name) > APP_FRIENDLY_NAME_MAX_LENGTH:
                ui.notify(
                    f"Friendly name must be {APP_FRIENDLY_NAME_MAX_LENGTH} characters or fewer.",
                    type="negative",
                )
                return
            try:
                next_title_font_preset = normalise_app_title_font(_value_as_text(title_font_select))
                next_running_cpu_points = _parse_required_non_negative_int(
                    raw_value=_value_as_text(running_cpu_points_input),
                    field_label="Running CPU points",
                )
                next_running_ram_points = _parse_required_non_negative_int(
                    raw_value=_value_as_text(running_ram_points_input),
                    field_label="Running RAM points",
                )
                next_startup_cpu_points = _parse_optional_positive_int(
                    raw_value=_value_as_text(startup_cpu_points_input),
                    field_label="Startup CPU points",
                )
                next_startup_ram_points = _parse_optional_positive_int(
                    raw_value=_value_as_text(startup_ram_points_input),
                    field_label="Startup RAM points",
                )
            except (TypeError, ValueError) as xcp:
                ui.notify(str(xcp) if str(xcp) else "Title font is invalid.", type="negative")
                return
            next_steam_update_enabled: bool | None = None
            next_steam_update_selected_branch: str | None = None
            if steam_update_preset is not None:
                if steam_update_enabled_checkbox is None or steam_update_branch_select is None:
                    raise RuntimeError("Steam update controls were not rendered.")
                next_steam_update_enabled = bool(_value_as_object(steam_update_enabled_checkbox))
                if next_steam_update_enabled:
                    next_steam_update_selected_branch = _value_as_text(steam_update_branch_select).strip()
                    if next_steam_update_selected_branch not in steam_update_branch_options:
                        ui.notify("Steam update version or beta is invalid.", type="negative")
                        return
            disabled_activity_provider_ids = tuple(
                provider_id
                for provider_id, checkbox in activity_provider_checkboxes
                if not bool(_value_as_object(checkbox))
            )
            try:
                result = await self._mutate_app(
                    model=current_runtime_model,
                    action=NodeAppMutationAction.UPDATE_DETAILS,
                    user=user,
                    friendly_name=next_friendly_name,
                    title_font_preset=next_title_font_preset,
                    notes=_value_as_text(notes_input),
                    lifecycle_notice_started=bool(_value_as_object(lifecycle_started_checkbox)),
                    lifecycle_notice_stopped=bool(_value_as_object(lifecycle_stopped_checkbox)),
                    lifecycle_notice_crashed=bool(_value_as_object(lifecycle_crashed_checkbox)),
                    relay_notice_player_session=(
                        None
                        if relay_notice_player_session_checkbox is None
                        else bool(_value_as_object(relay_notice_player_session_checkbox))
                    ),
                    relay_notice_player_death=(
                        None
                        if relay_notice_player_death_checkbox is None
                        else bool(_value_as_object(relay_notice_player_death_checkbox))
                    ),
                    relay_notice_progress=(
                        None
                        if relay_notice_progress_checkbox is None
                        else bool(_value_as_object(relay_notice_progress_checkbox))
                    ),
                    relay_advancements_enabled=(
                        None
                        if relay_advancements_checkbox is None
                        else bool(_value_as_object(relay_advancements_checkbox))
                    ),
                    factorio_chat_relay_use_shout=(
                        None
                        if factorio_chat_relay_use_shout_checkbox is None
                        else bool(_value_as_object(factorio_chat_relay_use_shout_checkbox))
                    ),
                    rcon_requires_online_players=(
                        None
                        if rcon_requires_online_players_checkbox is None
                        else bool(_value_as_object(rcon_requires_online_players_checkbox))
                    ),
                    disabled_activity_provider_ids=disabled_activity_provider_ids,
                    running_cpu_points=next_running_cpu_points,
                    running_ram_points=next_running_ram_points,
                    startup_cpu_points=next_startup_cpu_points,
                    startup_ram_points=next_startup_ram_points,
                    steam_update_enabled=next_steam_update_enabled,
                    steam_update_selected_branch=next_steam_update_selected_branch,
                )
            except Exception as xcp:
                log.warning(
                    "App properties update failed: node=%s app=%s error=%s",
                    current_runtime_model.node_name,
                    current_runtime_model.app_name,
                    xcp,
                )
                ui.notify(f"App properties update failed: {xcp}", type="negative")
                return
            ui.notify(result.message, type="positive")
            self._guarded_reload(ui=ui)

        async def _handle_property_save(_: object | None = None) -> None:
            if save_properties_button is None:
                raise RuntimeError("App properties Save button was not rendered.")
            await self._run_with_loading_button(button=save_properties_button, action=_submit_properties)

        async def _change_instance_state(_: object | None = None) -> None:
            if instance_state_button is None:
                raise RuntimeError("App properties state button was not rendered.")
            action = self._app_enable_disable_action(current_runtime_model)

            async def _mutate_state() -> None:
                try:
                    result = await self._mutate_app(model=current_runtime_model, action=action, user=user)
                except Exception as xcp:
                    log.warning(
                        "App properties state update failed: node=%s app=%s action=%s error=%s",
                        current_runtime_model.node_name,
                        current_runtime_model.app_name,
                        action.value,
                        xcp,
                    )
                    ui.notify(f"App state update failed: {xcp}", type="negative")
                    return
                ui.notify(result.message, type="positive")
                self._guarded_reload(ui=ui)

            await self._run_with_loading_button(button=instance_state_button, action=_mutate_state)

        async def _delete_instance() -> None:
            try:
                result = await self._mutate_app(
                    model=current_runtime_model,
                    action=NodeAppMutationAction.DELETE,
                    user=user,
                )
            except Exception as xcp:
                log.warning(
                    "App instance deletion failed: node=%s app=%s error=%s",
                    current_runtime_model.node_name,
                    current_runtime_model.app_name,
                    xcp,
                )
                ui.notify(f"App instance deletion failed: {xcp}", type="negative")
                return
            if delete_instance_dialog is not None:
                delete_instance_dialog.close()
            ui.notify(result.message, type="positive")
            ui.navigate.to(mod_web_node_path(current_runtime_model.node_name))

        async def _handle_instance_delete(_: object | None = None) -> None:
            if delete_instance_submit_button is None:
                raise RuntimeError("App instance Delete button was not rendered.")
            await self._run_with_loading_button(button=delete_instance_submit_button, action=_delete_instance)

        def _open_instance_delete_dialog() -> None:
            nonlocal delete_instance_dialog, delete_instance_submit_button
            if delete_instance_dialog is None:
                with ui.dialog() as created_dialog:
                    delete_instance_dialog = created_dialog
                    with ui.card().classes("mod-card mod-dialog-card"):
                        with ui.column().classes("w-full gap-4 p-5"):
                            with ui.column().classes("gap-1"):
                                ui.label(f"Delete {current_runtime_model.app_friendly}?").classes(
                                    "text-xl font-black mod-title-small"
                                )
                                ui.label(
                                    "Back up saves and mods first. This permanently removes the managed install "
                                    "directory and instance configuration; save data outside the install directory "
                                    "may need separate cleanup."
                                ).classes("mod-subtitle text-sm")
                            with ui.row().classes("w-full justify-end gap-2"):
                                ui.button("Cancel", on_click=created_dialog.close).classes("mod-list-button secondary")
                                delete_instance_submit_button = ui.button(
                                    "Delete Instance",
                                    on_click=_handle_instance_delete,
                                ).classes("mod-list-button danger")
            delete_instance_dialog.open()

        with ui.card().classes(f"{self._flat_tab_card_classes()} mod-app-properties-card"):
            with ui.column().classes("w-full gap-4 mod-app-details-layout"):
                with ui.column().classes("gap-1"):
                    ui.label("Properties").classes("text-xl font-black mod-title-small")
                    ui.label("Update instance-level details shown across web and relay surfaces.").classes(
                        "mod-subtitle text-sm"
                    )
                if can_edit_app_details:
                    resource_points = model.resource_points
                    running_cpu_points_value = "0" if resource_points is None else str(resource_points.cpu_points_running)
                    running_ram_points_value = "0" if resource_points is None else str(resource_points.ram_points_running)
                    startup_cpu_points_value = (
                        ""
                        if (
                            resource_points is None
                            or not resource_points.startup_defined
                            or resource_points.cpu_points_startup == resource_points.cpu_points_running
                        )
                        else str(resource_points.cpu_points_startup)
                    )
                    startup_ram_points_value = (
                        ""
                        if (
                            resource_points is None
                            or not resource_points.startup_defined
                            or resource_points.ram_points_startup == resource_points.ram_points_running
                        )
                        else str(resource_points.ram_points_startup)
                    )
                    with ui.column().classes("mod-app-details-section"):
                        friendly_name_input = (
                            ui.input("Friendly name", value=model.app_friendly)
                            .props(
                                "filled square dense clearable hide-bottom-space "
                                f"color=accent autofocus maxlength={APP_FRIENDLY_NAME_MAX_LENGTH}"
                            )
                            .classes("mod-app-details-field")
                        )
                        title_font_select = (
                            ui.select(
                                self._app_title_font_options(
                                    app_name=model.app_name,
                                    selected_value=model.app_title_font_preset,
                                ),
                                value=model.app_title_font_preset,
                                label=f"Title font [{self._app_title_font_default_label(app_name=model.app_name)}]",
                            )
                            .props("filled square dense hide-bottom-space color=accent options-dark")
                            .classes("mod-app-details-field")
                        )
                        notes_input = (
                            ui.input("Shared instance notes", value=model.app_notes or "")
                            .props("filled square type=textarea autogrow hide-bottom-space color=accent")
                            .classes("mod-app-details-field mod-app-details-notes")
                        )
                        if steam_update_preset is not None:
                            with ui.column().classes("mod-app-details-subsection"):
                                ui.label("Update Configuration").classes("mod-stat-label")
                                ui.label(
                                    "Enable Steam updates, then choose a listed release version or beta branch."
                                ).classes("mod-subtitle text-xs")
                                steam_update_enabled_checkbox = _properties_toggle(
                                    label="Enable Steam updates",
                                    value=model.update_info is not None,
                                    on_change=lambda _: _sync_steam_update_controls(),
                                )
                                steam_update_branch_select = (
                                    ui.select(
                                        steam_update_branch_options,
                                        value=steam_update_selected_branch,
                                        label="Configured target version / beta",
                                    )
                                    .props("filled square dense hide-bottom-space color=accent options-dark")
                                    .classes("mod-app-details-field")
                                )
                                _sync_steam_update_controls()
                        if steam_game_server_login_token_status is not None:
                            with ui.column().classes("mod-app-details-subsection"):
                                ui.label("Steam Game Server Login Token").classes("mod-stat-label")
                                ui.label(
                                    "Status: "
                                    + (
                                        "Configured"
                                        if steam_game_server_login_token_status.configured
                                        else "Not configured"
                                    )
                                ).classes("mod-subtitle text-xs")
                                ui.label(
                                    f"Game App ID: {steam_game_server_login_token_status.game_app_id}"
                                ).classes("mod-subtitle text-xs")
                                ui.link(
                                    "Manage tokens on Steam",
                                    STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL,
                                ).props('target="_blank" rel="noopener noreferrer"').classes(
                                    "mod-list-button secondary"
                                )
                                if can_manage_steam_game_server_login_token:
                                    steam_game_server_login_token_input = (
                                        ui.input(
                                            "Replace token"
                                            if steam_game_server_login_token_status.configured
                                            else "Login token",
                                            value="",
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent "
                                            "type=password autocomplete=off spellcheck=false autocorrect=off "
                                            "autocapitalize=off"
                                        )
                                        .classes("mod-app-details-field")
                                    )
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        steam_game_server_login_token_save_button = ui.button(
                                            "Save Token",
                                            on_click=_handle_steam_game_server_login_token_save,
                                        ).classes("mod-list-button")
                                        if steam_game_server_login_token_status.configured:
                                            ui.button(
                                                "Remove Token",
                                                on_click=_open_steam_game_server_login_token_clear_dialog,
                                            ).classes("mod-list-button danger")
                                else:
                                    ui.label("Root access is required to change this token.").classes(
                                        "mod-subtitle text-xs"
                                    )
                        with ui.column().classes("mod-app-details-subsection"):
                            ui.label("Resource Points").classes("mod-stat-label")
                            ui.label(
                                "Leave a startup field blank, or set it to 0, to use that resource's running points."
                            ).classes("mod-subtitle text-xs")
                            with ui.row().classes("w-full gap-2 flex-wrap"):
                                running_cpu_points_input = (
                                    ui.input("Running CPU", value=running_cpu_points_value)
                                    .props(
                                        "filled square dense hide-bottom-space color=accent "
                                        "type=number inputmode=numeric step=1 min=0"
                                    )
                                    .classes("mod-app-details-field mod-app-details-point-field")
                                )
                                running_ram_points_input = (
                                    ui.input("Running RAM", value=running_ram_points_value)
                                    .props(
                                        "filled square dense hide-bottom-space color=accent "
                                        "type=number inputmode=numeric step=1 min=0"
                                    )
                                    .classes("mod-app-details-field mod-app-details-point-field")
                                )
                            with ui.row().classes("w-full gap-2 flex-wrap"):
                                startup_cpu_points_input = (
                                    ui.input("Startup CPU", value=startup_cpu_points_value)
                                    .props(
                                        "filled square dense hide-bottom-space color=accent "
                                        "type=number inputmode=numeric step=1 min=0"
                                    )
                                    .classes("mod-app-details-field mod-app-details-point-field")
                                )
                                startup_ram_points_input = (
                                    ui.input("Startup RAM", value=startup_ram_points_value)
                                    .props(
                                        "filled square dense hide-bottom-space color=accent "
                                        "type=number inputmode=numeric step=1 min=0"
                                    )
                                    .classes("mod-app-details-field mod-app-details-point-field")
                                )
                        with ui.column().classes("mod-app-details-subsection"):
                            ui.label("Relay Notices").classes("mod-stat-label")
                            lifecycle_started_checkbox = _properties_toggle(
                                label="Started", value=model.lifecycle_notice_started
                            )
                            lifecycle_stopped_checkbox = _properties_toggle(
                                label="Stopped", value=model.lifecycle_notice_stopped
                            )
                            lifecycle_crashed_checkbox = _properties_toggle(
                                label="Crash / Unexpected Stop", value=model.lifecycle_notice_crashed
                            )
                            if model.relay_notice_player_session is not None:
                                relay_notice_player_session_checkbox = _properties_toggle(
                                    label="Player Join/Leave", value=model.relay_notice_player_session
                                )
                            if model.relay_notice_player_death is not None:
                                relay_notice_player_death_checkbox = _properties_toggle(
                                    label="Death", value=model.relay_notice_player_death
                                )
                            if model.relay_notice_progress is not None:
                                relay_notice_progress_checkbox = _properties_toggle(
                                    label=model.relay_notice_progress_label or "Progress",
                                    value=model.relay_notice_progress,
                                )
                            if model.relay_advancements_enabled is not None:
                                relay_advancements_checkbox = _properties_toggle(
                                    label=model.relay_advancement_term or "Advancement",
                                    value=model.relay_advancements_enabled,
                                )
                            if model.factorio_chat_relay_use_shout is not None:
                                factorio_chat_relay_use_shout_checkbox = _properties_toggle(
                                    label="Chat via /say or /shout",
                                    value=model.factorio_chat_relay_use_shout,
                                )
                            if model.rcon_requires_online_players is not None:
                                rcon_requires_online_players_checkbox = _properties_toggle(
                                    label="Gate RCON commands behind online players",
                                    value=model.rcon_requires_online_players,
                                )
                        if model.activity_providers:
                            with ui.column().classes("mod-app-details-subsection"):
                                ui.label("Activity Providers").classes("mod-stat-label")
                                for provider in model.activity_providers:
                                    checkbox = _properties_toggle(label=provider.label, value=provider.enabled)
                                    activity_provider_checkboxes.append((provider.provider_id, checkbox))
                if can_manage_app_state:
                    with ui.column().classes("mod-app-details-section"):
                        ui.label("Instance State").classes("mod-stat-label")
                        instance_state_button = ui.button(
                            self._app_enable_disable_label(model),
                            on_click=_change_instance_state,
                        ).classes(f"{self._app_enable_disable_button_classes(model)} mod-app-details-state-button")
                        if can_delete_instance:
                            ui.button("Delete Instance", on_click=_open_instance_delete_dialog).classes(
                                "mod-list-button danger mod-app-details-state-button"
                            )
                if can_edit_app_details:
                    with ui.row().classes("w-full justify-end gap-2 mod-app-details-actions"):
                        save_properties_button = ui.button("Save", on_click=_handle_property_save).classes(
                            "mod-list-button"
                        )

        if instance_state_button is None:
            return None

        def apply_runtime_model(runtime_model: ModWebBasePageModel) -> None:
            nonlocal current_runtime_model
            current_runtime_model = runtime_model
            instance_state_button.set_text(self._app_enable_disable_label(runtime_model))
            instance_state_button.classes(
                replace=f"{self._app_enable_disable_button_classes(runtime_model)} mod-app-details-state-button"
            )

        return apply_runtime_model

    def _render_global_app_toolbar(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        refresh_async_runtime_model: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        poll_runtime_model: bool = True,
    ) -> _ModWebRuntimeToolbarBindings:
        can_control_app_runtime: bool = self._user_has_level(
            user, required_app_mutation_level(NodeAppMutationAction.START)
        )
        can_kill_app_runtime: bool = self._user_has_level(user, required_app_mutation_level(NodeAppMutationAction.KILL))
        if not can_control_app_runtime and not can_kill_app_runtime:
            return _ModWebRuntimeToolbarBindings()

        start_stop_button: Button | None = None
        kill_button: Button | None = None
        current_runtime_model: ModWebBasePageModel = model
        start_stop_control_state: _ModWebStartStopControlState | None = None
        kill_control_state: _ModWebKillControlState | None = None

        def _set_button_disabled(*, button: Button, disabled: bool) -> None:
            if disabled:
                button.disable()
                return
            button.enable()

        def _apply_runtime_control_model(runtime_model: ModWebBasePageModel, *, force: bool = False) -> None:
            nonlocal current_runtime_model, start_stop_control_state, kill_control_state
            current_runtime_model = runtime_model
            if can_control_app_runtime and start_stop_button is not None:
                next_start_stop_state = self._start_stop_control_state(runtime_model)
                if force or next_start_stop_state != start_stop_control_state:
                    start_stop_button.set_text(next_start_stop_state.label)
                    start_stop_button.classes(replace=next_start_stop_state.button_classes)
                    _set_button_disabled(button=start_stop_button, disabled=next_start_stop_state.disabled)
                    start_stop_control_state = next_start_stop_state
            if can_kill_app_runtime and kill_button is not None:
                next_kill_state = self._kill_control_state(runtime_model)
                if force or next_kill_state != kill_control_state:
                    kill_button.set_text(next_kill_state.label)
                    kill_button.classes(replace="mod-list-button danger mod-toolbar-button")
                    _set_button_disabled(button=kill_button, disabled=next_kill_state.disabled)
                    kill_control_state = next_kill_state

        async def run_app_action(action: NodeAppMutationAction) -> None:
            pending_label = self._app_action_pending_label(action)
            pending_message = self._app_action_pending_message(action, model.app_friendly)
            if (
                start_stop_button is not None
                and action in {NodeAppMutationAction.START, NodeAppMutationAction.STOP}
                and pending_label is not None
            ):
                start_stop_button.set_text(pending_label)
                start_stop_button.disable()
            if kill_button is not None:
                if action is NodeAppMutationAction.START:
                    kill_button.enable()
                elif action is NodeAppMutationAction.KILL and pending_label is not None:
                    kill_button.set_text(pending_label)
                    kill_button.disable()
            notification: Notification | None = None
            try:
                if pending_message is not None:
                    notification = start_operation_notification(ui=ui, message=pending_message)
                result = await self._mutate_app(model=current_runtime_model, action=action, user=user)
            except asyncio.CancelledError:
                dismiss_operation_notification(notification)
                _apply_runtime_control_model(current_runtime_model, force=True)
                raise
            except Exception as xcp:
                log.warning(
                    "App mutation failed: node=%s app=%s action=%s error=%s",
                    current_runtime_model.node_name,
                    current_runtime_model.app_name,
                    action.value,
                    xcp,
                )
                _apply_runtime_control_model(current_runtime_model, force=True)
                finish_operation_notification(
                    ui=ui,
                    notification=notification,
                    message=f"App action failed: {xcp}",
                    tone="negative",
                )
                return
            completion_message = self._app_action_completion_message(
                pending_message=pending_message,
                result_message=result.message,
            )
            finish_operation_notification(
                ui=ui,
                notification=notification,
                message=result.message,
                tone="info" if completion_message is None else "positive",
            )
            await asyncio.sleep(_DOWNLOAD_FEEDBACK_DELAY_SECONDS)
            if refresh_async_runtime_model is not None:
                try:
                    _apply_runtime_control_model(await refresh_async_runtime_model(), force=True)
                except Exception as xcp:
                    log.warning(
                        "App runtime refresh failed after action: node=%s app=%s action=%s error=%s",
                        current_runtime_model.node_name,
                        current_runtime_model.app_name,
                        action.value,
                        xcp,
                    )
                return
            self._guarded_reload(ui=ui)

        def _create_app_action_handler(
            action: NodeAppMutationAction,
        ) -> Callable[[object | None], Awaitable[None]]:
            async def _handle_app_action(_: object | None = None) -> None:
                await run_app_action(action)

            return _handle_app_action

        with ui.column().classes("mod-hero-toolbar w-full mod-select-form"):
            with ui.row().classes("mod-list-toolbar mod-hero-toolbar-surface w-full"):
                with ui.row().classes("mod-list-actions"):
                    if can_control_app_runtime:

                        async def _handle_start_stop_click(_: object | None = None) -> None:
                            current_action = (
                                None if start_stop_control_state is None else start_stop_control_state.action
                            )
                            if current_action is None:
                                return
                            await run_app_action(current_action)

                        start_stop_button = ui.button(
                            "",
                            on_click=_handle_start_stop_click,
                        ).classes("mod-list-button mod-toolbar-button")
                        _apply_runtime_control_model(model, force=True)
                    if can_kill_app_runtime:
                        kill_button = ui.button(
                            "",
                            on_click=_create_app_action_handler(NodeAppMutationAction.KILL),
                        ).classes("mod-list-button danger mod-toolbar-button")
                        _apply_runtime_control_model(model, force=True)
        if poll_runtime_model and refresh_async_runtime_model is not None:
            refresh_runtime_control: AsyncRefresh = self._build_async_refreshable_updater(
                refresh_async_value=refresh_async_runtime_model,
                apply_value=lambda runtime_model: _apply_runtime_control_model(runtime_model, force=False),
                error_context="Mod web app runtime control",
            )
            refresh_runtime_control_timer: Timer = ui.timer(
                _APP_RUNTIME_REFRESH_INTERVAL_SECONDS,
                lambda: asyncio.create_task(refresh_runtime_control()),
            )
            self._register_timer_cleanup(ui=ui, timer=refresh_runtime_control_timer)
        return _ModWebRuntimeToolbarBindings(
            apply_runtime_model=lambda runtime_model: _apply_runtime_control_model(runtime_model, force=False),
        )

    def _render_mod_toolbar(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
        selection_mode: bool,
        select_all: Callable[[], None],
        clear_selection: Callable[[], None],
        cancel_selection: Callable[[], None],
        download_selected: Callable[[], Awaitable[None]] | None,
        delete_selected: Callable[[], None],
        start_selection: Callable[[], None] | None = None,
        open_client_pack: Callable[[], None] | None = None,
        open_modlist: Callable[[], None] | None = None,
        open_client_pack_config: Callable[[], None] | None = None,
        find_metadata: Callable[[], None] | None = None,
        check_all_updates: Callable[[], Awaitable[None]] | None = None,
        cancel_metadata: Callable[[], None] | None = None,
        upload_mod: Callable[[], object] | None = None,
        add_mod_link: Callable[[], object] | None = None,
        show_search: bool = False,
        search_query: str = "",
        on_search: Callable[[ModWebValueContainer], None] | None = None,
        show_sort: bool = False,
        sort_order: ModWebModSortOrder = ModWebModSortOrder.NEWEST,
        on_sort: Callable[[ModWebValueContainer], None] | None = None,
    ) -> _ModWebModToolbarBindings:
        can_upload_mod: bool = upload_mod is not None and self._user_has_level(user, Power_Level.user)
        can_add_mod_link: bool = add_mod_link is not None and self._user_has_level(user, Power_Level.user)
        mod_actions = cast(_ModActionAvailability, cast(object, self))
        can_delete_mods: bool = any(
            NodeModMutationAction.DELETE in mod_actions._available_mod_actions(user=user, entry=entry)
            for entry in model.mods.mods
        )
        show_bulk_mod_actions: bool = bool(model.mods.mods)
        if (
            not can_upload_mod
            and not can_add_mod_link
            and not show_bulk_mod_actions
            and not show_search
            and not show_sort
        ):
            return _ModWebModToolbarBindings(
                normal_action_buttons=(),
                select_all_button=None,
                clear_selection_button=None,
                selection_button=None,
                download_button=None,
                selection_delete_button=None,
                delete_control=None,
                result_count_label=None,
                metadata_status_button=None,
            )

        normal_action_buttons: list[Button] = []
        selection_button: Button | None = None
        select_all_button: Button | None = None
        clear_selection_button: Button | None = None
        download_button: Button | None = None
        selection_delete_button: Button | None = None
        delete_control: _ModWebEnableableControl | None = None
        result_count_label: Label | None = None
        metadata_status_button: Button | None = None
        menu_supported: bool = callable(getattr(ui, "menu", None)) and callable(getattr(ui, "menu_item", None))
        mobile_secondary_class: str = " mod-toolbar-mobile-secondary" if menu_supported else ""

        with ui.row().classes("mod-tab-toolbar mod-mods-toolbar w-full"):
            with ui.row().classes("mod-mods-toolbar-filters w-full"):
                if show_search:
                    if on_search is None:
                        raise ValueError("Mod search handler is not available.")
                    search_input: Input = (
                        ui.input(placeholder="Search mods", value=search_query)
                        .props("filled square dense clearable hide-bottom-space color=accent")
                        .classes("mod-config-search mod-settings-search mod-mods-toolbar-search")
                    )

                    def _submit_search() -> None:
                        on_search(search_input)

                    def _clear_search() -> None:
                        search_input.set_value("")
                        on_search(search_input)

                    search_input.on("keydown.enter", _submit_search)
                    search_input.on("clear", _clear_search)
                if show_sort:
                    if on_sort is None:
                        raise ValueError("Mod sort handler is not available.")
                    (
                        ui.select(
                            {order.value: order.label for order in ModWebModSortOrder},
                            value=sort_order.value,
                            on_change=on_sort,
                        )
                        .props("filled square dense hide-bottom-space color=accent options-dark")
                        .classes("mod-config-select mod-mods-toolbar-sort")
                    )
                result_count_label = ui.label(
                    self._mod_result_count_label(
                        visible_count=len(model.mods.mods),
                        total_count=len(model.mods.mods),
                    )
                ).classes("mod-mods-toolbar-result-count")
            with ui.row().classes("mod-tab-toolbar-actions mod-mods-toolbar-actions"):
                if find_metadata is not None:
                    if cancel_metadata is None:
                        raise ValueError("Metadata cancellation handler is not available.")
                    metadata_status_button = (
                        ui.button("Metadata: Running", on_click=cancel_metadata)
                        .props("flat no-caps aria-live=polite")
                        .classes(
                            "mod-list-button secondary mod-toolbar-button "
                            "mod-toolbar-status-button"
                        )
                    )
                    metadata_status_button.set_visibility(False)
                if show_bulk_mod_actions:
                    if open_client_pack is not None:
                        client_pack_button = ui.button("Download Client Pack", on_click=open_client_pack).classes(
                            "mod-list-button mod-toolbar-button mod-toolbar-button-fill mod-toolbar-primary"
                        )
                        normal_action_buttons.append(client_pack_button)
                    if start_selection is not None:
                        select_button_classes = (
                            "mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill"
                            f"{mobile_secondary_class}"
                            if open_client_pack is not None
                            else "mod-list-button mod-toolbar-button mod-toolbar-button-fill mod-toolbar-primary"
                        )
                        select_button = ui.button("Select", on_click=start_selection).classes(
                            select_button_classes
                        )
                        normal_action_buttons.append(select_button)
                    if start_selection is not None and download_selected is not None:
                        download_button = ui.button("", on_click=download_selected).classes(
                            "mod-list-button mod-toolbar-button mod-toolbar-button-fill "
                            "mod-toolbar-primary mod-toolbar-selection-action"
                        )
                        if can_delete_mods:
                            selection_delete_button = ui.button("", on_click=delete_selected).classes(
                                "mod-list-button danger mod-toolbar-button mod-toolbar-button-fill "
                                "mod-toolbar-selection-action"
                            )
                        select_all_button = ui.button("Select all", on_click=select_all).classes(
                            "mod-list-button secondary mod-toolbar-button "
                            "mod-toolbar-selection-utility"
                        )
                        clear_selection_button = ui.button("Clear", on_click=clear_selection).classes(
                            "mod-list-button secondary mod-toolbar-button "
                            "mod-toolbar-selection-utility"
                        )
                        selection_button = ui.button("", on_click=cancel_selection).classes(
                            "mod-list-button secondary mod-toolbar-button "
                            "mod-toolbar-selection-utility"
                        )
                        download_button.set_visibility(selection_mode)
                        if selection_delete_button is not None:
                            selection_delete_button.set_visibility(selection_mode)
                        select_all_button.set_visibility(selection_mode)
                        clear_selection_button.set_visibility(selection_mode)
                        selection_button.set_visibility(selection_mode)
                    if open_modlist is not None:
                        modlist_button = ui.button("Modlist", on_click=open_modlist).classes(
                            f"mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill{mobile_secondary_class}"
                        )
                        normal_action_buttons.append(modlist_button)
                if can_add_mod_link:
                    add_link_button = ui.button("Add Link", on_click=add_mod_link).classes(
                        f"mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill{mobile_secondary_class}"
                    )
                    normal_action_buttons.append(add_link_button)
                has_menu_actions = (
                    can_upload_mod
                    or start_selection is not None
                    or open_modlist is not None
                    or can_add_mod_link
                    or open_client_pack_config is not None
                    or find_metadata is not None
                    or check_all_updates is not None
                    or can_delete_mods
                )
                if has_menu_actions:
                    configure_label = "Configure <!>" if model.client_pack_content_dirty else "Configure"
                    if menu_supported:
                        menu_button = (
                            ui.button("")
                            .props("icon=menu flat aria-label=Mod actions")
                            .classes("mod-list-button secondary mod-toolbar-button mod-toolbar-menu-button")
                        )
                        normal_action_buttons.append(menu_button)
                        with menu_button:
                            with ui.menu().classes("mod-chat-entry-menu mod-toolbar-menu"):
                                if start_selection is not None:
                                    ui.menu_item("Select", on_click=start_selection).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item "
                                        "mod-toolbar-menu-mobile-only"
                                    )
                                if open_modlist is not None:
                                    ui.menu_item("Modlist", on_click=open_modlist).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item "
                                        "mod-toolbar-menu-mobile-only"
                                    )
                                if can_add_mod_link:
                                    ui.menu_item("Add Link", on_click=add_mod_link).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item "
                                        "mod-toolbar-menu-mobile-only"
                                    )
                                if can_upload_mod:
                                    ui.menu_item("Upload", on_click=upload_mod).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item"
                                    )
                                if open_client_pack_config is not None:
                                    ui.menu_item(configure_label, on_click=open_client_pack_config).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item"
                                    )
                                if find_metadata is not None:
                                    ui.menu_item("Find Metadata", on_click=find_metadata).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item"
                                    )
                                if check_all_updates is not None:
                                    ui.menu_item("Check All", on_click=check_all_updates).classes(
                                        "mod-chat-entry-menu-item mod-toolbar-menu-item"
                                    )
                                if can_delete_mods:
                                    delete_control = cast(
                                        _ModWebEnableableControl,
                                        cast(
                                            object,
                                            ui.menu_item("Delete", on_click=delete_selected).classes(
                                                "mod-chat-entry-menu-item mod-toolbar-menu-item "
                                                "mod-toolbar-menu-item-danger"
                                            ),
                                        ),
                                    )
                    else:
                        if can_upload_mod:
                            upload_button = ui.button("Upload", on_click=upload_mod).classes(
                                "mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill"
                            )
                            normal_action_buttons.append(upload_button)
                        if open_client_pack_config is not None:
                            configure_button = ui.button(configure_label, on_click=open_client_pack_config).classes(
                                "mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill"
                            )
                            normal_action_buttons.append(configure_button)
                        if find_metadata is not None:
                            find_metadata_button = ui.button("Find Metadata", on_click=find_metadata).classes(
                                "mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill"
                            )
                            normal_action_buttons.append(find_metadata_button)
                        if check_all_updates is not None:
                            check_all_button = ui.button("Check All", on_click=check_all_updates).classes(
                                "mod-list-button secondary mod-toolbar-button mod-toolbar-button-fill"
                            )
                            normal_action_buttons.append(check_all_button)
                        if can_delete_mods:
                            delete_button = ui.button("Delete", on_click=delete_selected).classes(
                                "mod-list-button danger mod-toolbar-button mod-toolbar-button-fill"
                            )
                            delete_control = delete_button
                            normal_action_buttons.append(delete_button)
        return _ModWebModToolbarBindings(
            normal_action_buttons=tuple(normal_action_buttons),
            select_all_button=select_all_button,
            clear_selection_button=clear_selection_button,
            selection_button=selection_button,
            download_button=download_button,
            selection_delete_button=selection_delete_button,
            delete_control=delete_control,
            result_count_label=result_count_label,
            metadata_status_button=metadata_status_button,
        )

    @staticmethod
    def _flat_tab_card_classes(*, notepad: bool = False) -> str:
        classes = "mod-card mod-card-plain w-full"
        if notepad:
            classes: LiteralString = f"{classes} mod-card-notepad"
        return classes

    @staticmethod
    def _tab_section_body_classes() -> str:
        return "w-full gap-3"

    def _render_flat_tab_header(
        self,
        *,
        ui: ModWebUi,
        title: str,
        description: str | None,
        secondary_description: str | None = None,
    ) -> tuple[Label | None, Label | None]:
        del title
        with ui.column().classes("mod-tab-header w-full"):
            with ui.column().classes("mod-tab-header-main w-full"):
                description_label: Label | None = None
                secondary_label: Label | None = None
                if description is not None:
                    description_label = ui.label(description).classes("mod-subtitle text-sm w-full")
                if secondary_description is not None:
                    secondary_label = ui.label(secondary_description).classes("mod-subtitle text-xs w-full")
        return description_label, secondary_label

    def _render_flat_tab_empty_state(
        self,
        *,
        ui: ModWebUi,
        title: str,
        description: str,
        detail_text: str | None = None,
        secondary_description: str | None = None,
        notepad: bool = False,
    ) -> None:
        with ui.card().classes(self._flat_tab_card_classes(notepad=notepad)):
            with ui.column().classes(self._tab_section_body_classes()):
                self._render_flat_tab_header(
                    ui=ui,
                    title=title,
                    description=description,
                    secondary_description=secondary_description,
                )
                if detail_text is not None:
                    ui.label(detail_text).classes("mod-subtitle text-sm mod-tab-empty-detail")

    @staticmethod
    def _settings_card_description() -> str:
        return "Review, edit, reload, and save app settings."

    @staticmethod
    def _config_card_description() -> str:
        return "Browse, edit, reload, and download app config files."

    @staticmethod
    def _mods_card_description(summary: NodeModSummary) -> str | None:
        if summary.total_count == 0:
            return "No mods are currently indexed."
        return None

    @staticmethod
    def _mods_header_badges(
        summary: NodeModSummary,
        *,
        mods: tuple[NodeModEntry, ...],
        client_pack_version: str | None = None,
    ) -> tuple[_ModWebBadgeSpec, ...]:
        mod_label = "mod" if summary.total_count == 1 else "mods"
        coremod_label = "coremod" if summary.coremod_count == 1 else "coremods"
        badges: list[_ModWebBadgeSpec] = [_ModWebBadgeSpec(text=f"{summary.total_count} {mod_label}", tone="black")]
        if client_pack_version is not None:
            badges.append(_ModWebBadgeSpec(text=f"pack {client_pack_version}", tone="grey"))
        blocked_count = sum(entry.download_is_policy_blocked for entry in mods)
        remote_count = sum(
            entry.source is not ModSourceKind.LOCAL
            and not entry.downloadable
            and not entry.download_is_policy_blocked
            for entry in mods
        )
        if blocked_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{blocked_count} blocked", tone="warn"))
        if remote_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{remote_count} remote", tone="grey"))
        if summary.downloadable_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{summary.downloadable_count} downloadable", tone="purple"))
        if summary.client_only_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{summary.client_only_count} client only", tone="purple"))
        if summary.coremod_count > 0:
            badges.append(_ModWebBadgeSpec(text=f"{summary.coremod_count} {coremod_label}", tone="red"))
        return tuple[_ModWebBadgeSpec, ...](badges)
