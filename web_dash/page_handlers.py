from __future__ import annotations

from apps._mod_catalog import ModAction, ModSourceKind
from apps._name_files import NAMES_EDITOR_APP_SCOPES
from web_api.status_content import exception_detail_text

from .constants import log, traffic_log
from .models import ModWebModelsMixin
from .nicegui_protocols import ModWebUi
from .node_access import HttpNodeAppAccess
from .page_data import AppPageData
from .runtime_imports import (
    App,
    Awaitable,
    Callable,
    ConfigCatalogue,
    ModWebUser,
    NodeAppEntry,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeBlueprintList,
    NodeConsoleActionList,
    NodeFactorioModSettings,
    NodeModList,
    NodeModSummary,
    NodeSaveList,
    NodeSettingList,
    NodeSystemSummary,
    Power_Level,
    Request,
    TypeVar,
    asyncio,
    cast,
    config,
    quote,
    replace,
    urlencode,
)
from .tabs import ModWebTabsMixin
from .types import (
    ModWebBasePageModel,
    ModWebNodeLink,
    ModWebOverviewPageModel,
    ModWebPageLoadWarning,
    ModWebPageModel,
)
from .utils import _resolve_app_scope

PageSection = TypeVar("PageSection")


class ModWebPageHandlersMixin(ModWebModelsMixin, ModWebTabsMixin):
    @staticmethod
    def _requested_app_tab_id(
        *, request: Request, app_entry: NodeAppEntry, can_manage_app: bool, show_blueprints: bool = False,
    ) -> str:
        available_tab_ids: list[str] = []
        if app_entry.supports_mods:
            available_tab_ids.append("mods")
        if app_entry.supports_configs:
            available_tab_ids.append("configs")
        if app_entry.supports_settings and can_manage_app:
            available_tab_ids.append("settings")
        if app_entry.supports_saves and can_manage_app:
            available_tab_ids.append("saves")
        if show_blueprints:
            available_tab_ids.append("blueprints")
        if app_entry.supports_console_actions and can_manage_app:
            available_tab_ids.append("console")
        if app_entry.supports_chat:
            available_tab_ids.append("chat")

        query_params = getattr(request, "query_params", None)
        get_query_value = getattr(query_params, "get", None)
        raw_requested_tab_id = get_query_value("tab") if callable(get_query_value) else None
        requested_tab_id = raw_requested_tab_id.strip().casefold() if isinstance(raw_requested_tab_id, str) else ""
        app_scope = _resolve_app_scope(app_name=app_entry.name, app_scope=app_entry.scope)
        if requested_tab_id == "names" and app_entry.supports_mods and app_scope in NAMES_EDITOR_APP_SCOPES:
            return requested_tab_id
        if requested_tab_id in available_tab_ids:
            return requested_tab_id
        return available_tab_ids[0] if available_tab_ids else ""

    @staticmethod
    def _empty_remote_mod_list(
        *,
        app_entry: NodeAppEntry,
        node: ModWebNodeLink,
        app_stats: NodeAppRuntimeSummary | None = None,
    ) -> NodeModList:
        return NodeModList(
            app_name=app_entry.name,
            app_friendly=app_entry.friendly,
            node=node.node_name,
            summary=NodeModSummary(
                total_count=0,
                enabled_count=0,
                disabled_count=0,
                coremod_count=0,
                downloadable_count=0,
                non_downloadable_count=0,
            ),
            mods=(),
            app_stats=app_stats,
        )

    @staticmethod
    def _empty_remote_save_list(*, app_entry: NodeAppEntry, node: ModWebNodeLink) -> NodeSaveList:
        return NodeSaveList(
            app_name=app_entry.name,
            app_friendly=app_entry.friendly,
            node=node.node_name,
            roots=(),
            saves=(),
        )

    @staticmethod
    def _empty_remote_blueprint_list(*, app_entry: NodeAppEntry, node: ModWebNodeLink) -> NodeBlueprintList:
        return NodeBlueprintList(
            app_name=app_entry.name,
            app_friendly=app_entry.friendly,
            node=node.node_name,
            blueprints=(),
        )

    @staticmethod
    def _empty_remote_setting_list(*, app_entry: NodeAppEntry, node: ModWebNodeLink) -> NodeSettingList:
        return NodeSettingList(
            app_name=app_entry.name,
            app_friendly=app_entry.friendly,
            node=node.node_name,
            editable_count=0,
            restricted_count=0,
            has_pending_changes=False,
            pending_change_count=0,
            required_save_level_name=Power_Level.user.name,
            required_reload_level_name=Power_Level.user.name,
            settings=(),
        )

    @staticmethod
    def _empty_remote_console_action_list(
        *, app_entry: NodeAppEntry, node: ModWebNodeLink
    ) -> NodeConsoleActionList:
        return NodeConsoleActionList(
            app_name=app_entry.name,
            app_friendly=app_entry.friendly,
            node=node.node_name,
            actions=(),
        )

    async def _safe_remote_optional_page_section(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str,
        section_label: str,
        fallback: PageSection,
        load_warnings: list[ModWebPageLoadWarning],
        operation: Callable[[], Awaitable[PageSection]],
    ) -> PageSection:
        try:
            return await operation()
        except Exception as xcp:
            self._warn_page_section_load_failure(
                context=f"Remote mod web app page: node={node.node_name} app={app_name} section={section_label}",
                section_label=section_label,
                error=xcp,
                load_warnings=load_warnings,
            )
            return fallback

    async def _render_mods_page(self, *, ui: ModWebUi, app_name: str, request: Request) -> None:
        await self._render_node_mods_page(
            ui=ui,
            node_name=self._default_mod_web_node_name(),
            app_name=app_name,
            request=request,
        )

    async def _load_remote_app_tab(
        self,
        *,
        tab_id: str,
        model: ModWebBasePageModel,
        node: ModWebNodeLink,
        app_entry: NodeAppEntry,
        app_name: str,
        user: ModWebUser,
    ) -> ModWebBasePageModel:
        normalized_tab_id: str = tab_id.strip().casefold()
        available_tab_ids: frozenset[str] = frozenset(tab.tab_id.casefold() for tab in model.tabs)
        if normalized_tab_id not in available_tab_ids:
            raise ValueError(f"Unknown app tab: {tab_id}")

        loaded_model: ModWebBasePageModel = replace(model, search_query="")
        load_warnings: list[ModWebPageLoadWarning] = list(model.load_warnings)
        if (
            normalized_tab_id == "configs"
            and model.supports_configs
            and self._user_has_level(user, model.config_read_level)
        ):
            empty_configs = self._empty_config_list(
                app_name=app_entry.name,
                app_friendly=app_entry.friendly,
                node_name=node.node_name,
            )
            configs = await self._safe_remote_optional_page_section(
                node=node,
                app_name=app_name,
                section_label="Configs",
                fallback=empty_configs,
                load_warnings=load_warnings,
                operation=lambda: self._remote_config_list_async(node, app_name, user),
            )
            factorio_mod_settings: NodeFactorioModSettings | None = None
            if configs.can_manage_mod_settings:
                factorio_mod_settings = await self._safe_remote_optional_page_section(
                    node=node,
                    app_name=app_name,
                    section_label="Factorio mod settings",
                    fallback=None,
                    load_warnings=load_warnings,
                    operation=lambda: self._remote_factorio_mod_settings_async(node, app_name, user),
                )
            loaded_model = replace(
                loaded_model,
                configs=configs,
                factorio_mod_settings=factorio_mod_settings,
            )
        elif normalized_tab_id == "saves" and model.saves is not None:
            saves = await self._safe_remote_optional_page_section(
                node=node,
                app_name=app_name,
                section_label="Saves",
                fallback=self._empty_remote_save_list(app_entry=app_entry, node=node),
                load_warnings=load_warnings,
                operation=lambda: self._remote_save_list_async(node, app_name, user),
            )
            loaded_model = replace(loaded_model, saves=saves)
        elif normalized_tab_id == "blueprints" and model.blueprints is not None:
            blueprints = await self._safe_remote_optional_page_section(
                node=node,
                app_name=app_name,
                section_label="Blueprints",
                fallback=self._empty_remote_blueprint_list(app_entry=app_entry, node=node),
                load_warnings=load_warnings,
                operation=lambda: self._remote_blueprint_list_async(node, app_name, user),
            )
            loaded_model = replace(loaded_model, blueprints=blueprints)
        elif normalized_tab_id == "settings" and model.settings is not None:
            settings = await self._safe_remote_optional_page_section(
                node=node,
                app_name=app_name,
                section_label="Settings",
                fallback=self._empty_remote_setting_list(app_entry=app_entry, node=node),
                load_warnings=load_warnings,
                operation=lambda: self._remote_setting_list_async(node, app_name, user),
            )
            loaded_model = replace(loaded_model, settings=settings)
        elif normalized_tab_id == "console" and model.console_actions is not None:
            console_actions, app_stats = await asyncio.gather(
                self._safe_remote_optional_page_section(
                    node=node,
                    app_name=app_name,
                    section_label="Console",
                    fallback=self._empty_remote_console_action_list(app_entry=app_entry, node=node),
                    load_warnings=load_warnings,
                    operation=lambda: self._remote_console_action_list_async(node, app_name, user),
                ),
                self._safe_remote_optional_page_section(
                    node=node,
                    app_name=app_name,
                    section_label="Runtime",
                    fallback=model.app_stats,
                    load_warnings=load_warnings,
                    operation=lambda: self._remote_app_runtime_summary_async(node, app_name, user),
                ),
            )
            loaded_model = replace(loaded_model, console_actions=console_actions, app_stats=app_stats)
        elif normalized_tab_id == "mods" and isinstance(model, ModWebPageModel):
            mods, current_entry = await asyncio.gather(
                self._remote_mod_list_async(node, app_name, user),
                self._remote_app_entry_async(node, app_name, user),
            )
            app_api_url: str = model.download_all_url.partition("/mods/download")[0]
            loaded_model = replace(
                model,
                search_query="",
                mods=mods,
                app_stats=mods.app_stats,
                mod_download_urls={
                    mod.id: f"{app_api_url}/mods/{quote(mod.name, safe='')}/download"
                    for mod in mods.mods
                    if mod.source is ModSourceKind.LOCAL and mod.supports_action(ModAction.DOWNLOAD)
                },
            ).with_client_pack_state(current_entry)
        elif normalized_tab_id == "names" and self._user_has_level(user, model.config_read_level):
            groups = await HttpNodeAppAccess(reader=self, node=node, app_name=app_name, user=user).names()
            loaded_model = replace(loaded_model, name_groups=groups)

        if tuple(load_warnings) != loaded_model.load_warnings:
            loaded_model = replace(loaded_model, load_warnings=tuple(load_warnings))

        return loaded_model

    async def _render_node_mods_page(self, *, ui: ModWebUi, node_name: str, app_name: str, request: Request) -> None:
        user = await self._authorised_page_user(ui=ui, request=request, required_level=Power_Level.visitor)
        if user is None:
            return
        try:
            node = self._remote_node_link(node_name)
        except Exception as xcp:
            log.exception("Remote mod web mods page render failed: node=%s app=%s", node_name, app_name)
            self._render_error_page(
                ui=ui, title="Page unavailable", detail=str(xcp), app_name=app_name,
                exception=xcp, node_name=node_name,
            )
        try:
            app_entry = self._resolved_remote_app_entry(await self._remote_app_entry_async(node, app_name, user))
            can_manage_app = self._user_has_level(user, Power_Level.user)
            show_blueprints = self._can_use_blueprints(user, app_entry)
            can_read_configs = app_entry.supports_configs and self._user_has_level(user, app_entry.config_read_level)
            active_tab_id = self._requested_app_tab_id(
                request=request,
                app_entry=app_entry,
                can_manage_app=can_manage_app,
                show_blueprints=show_blueprints,
            )
            resolved_app_scope = _resolve_app_scope(app_name=app_entry.name, app_scope=app_entry.scope)
            load_warnings: list[ModWebPageLoadWarning] = []
            empty_configs = self._empty_config_list(
                app_name=app_entry.name,
                app_friendly=app_entry.friendly,
                node_name=node.node_name,
            )
            configs_job = (
                self._safe_remote_optional_page_section(
                    node=node,
                    app_name=app_name,
                    section_label="Configs",
                    fallback=empty_configs,
                    load_warnings=load_warnings,
                    operation=lambda: self._remote_config_list_async(node, app_name, user),
                )
                if can_read_configs and active_tab_id == "configs"
                else asyncio.sleep(0, result=empty_configs)
            )
            factorio_mod_settings_job = (
                self._safe_remote_optional_page_section(
                    node=node,
                    app_name=app_name,
                    section_label="Factorio mod settings",
                    fallback=None,
                    load_warnings=load_warnings,
                    operation=lambda: self._remote_factorio_mod_settings_async(node, app_name, user),
                )
                if app_entry.scope == config.AppScopes.factorio.value
                and self._user_has_level(user, Power_Level.sudo)
                and can_read_configs
                and active_tab_id == "configs"
                else asyncio.sleep(0, result=None)
            )
            if app_entry.supports_mods:
                empty_mods = self._empty_remote_mod_list(app_entry=app_entry, node=node)
                load_mods = active_tab_id in {"mods", "names"}
                mods_job = (
                    self._remote_mod_list_async(node, app_name, user)
                    if load_mods
                    else asyncio.sleep(0, result=empty_mods)
                )
                runtime_job = (
                    asyncio.sleep(0, result=None)
                    if load_mods
                    else self._remote_app_runtime_summary_async(node, app_name, user)
                )
                empty_saves = (
                    self._empty_remote_save_list(app_entry=app_entry, node=node)
                    if app_entry.supports_saves and can_manage_app
                    else None
                )
                empty_blueprints = (
                    self._empty_remote_blueprint_list(app_entry=app_entry, node=node)
                    if show_blueprints
                    else None
                )
                empty_settings = (
                    self._empty_remote_setting_list(app_entry=app_entry, node=node)
                    if app_entry.supports_settings and can_manage_app
                    else None
                )
                empty_console_actions = (
                    self._empty_remote_console_action_list(app_entry=app_entry, node=node)
                    if app_entry.supports_console_actions and can_manage_app
                    else None
                )
                saves_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Saves",
                        fallback=empty_saves,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_save_list_async(node, app_name, user),
                    )
                    if empty_saves is not None and active_tab_id == "saves"
                    else asyncio.sleep(0, result=empty_saves)
                )
                blueprints_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Blueprints",
                        fallback=empty_blueprints,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_blueprint_list_async(node, app_name, user),
                    )
                    if empty_blueprints is not None and active_tab_id == "blueprints"
                    else asyncio.sleep(0, result=empty_blueprints)
                )
                settings_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Settings",
                        fallback=empty_settings,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_setting_list_async(node, app_name, user),
                    )
                    if empty_settings is not None and active_tab_id == "settings"
                    else asyncio.sleep(0, result=empty_settings)
                )
                console_actions_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Console",
                        fallback=empty_console_actions,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_console_action_list_async(node, app_name, user),
                    )
                    if empty_console_actions is not None and active_tab_id == "console"
                    else asyncio.sleep(0, result=empty_console_actions)
                )
                remote_results = await asyncio.gather(
                    mods_job,
                    configs_job,
                    saves_job,
                    blueprints_job,
                    settings_job,
                    console_actions_job,
                    factorio_mod_settings_job,
                    self._remote_node_system_summary_or_none_async(
                        node,
                        user,
                        error_context="Remote mod web app system summary failed",
                    ),
                    runtime_job,
                )
                mods = cast(NodeModList, remote_results[0])
                configs = cast(ConfigCatalogue, remote_results[1])
                saves = cast(NodeSaveList | None, remote_results[2])
                blueprints = cast(NodeBlueprintList | None, remote_results[3])
                settings = cast(NodeSettingList | None, remote_results[4])
                console_actions = cast(NodeConsoleActionList | None, remote_results[5])
                factorio_mod_settings = cast(NodeFactorioModSettings | None, remote_results[6])
                system_summary = cast(NodeSystemSummary | None, remote_results[7])
                if remote_results[8] is not None:
                    mods = replace(mods, app_stats=cast(NodeAppRuntimeSummary, remote_results[8]))
                name_groups = () if app_entry.supports_names else None
                if (
                    app_entry.supports_names
                    and active_tab_id == "names"
                    and self._user_has_level(user, app_entry.config_read_level)
                ):
                    name_groups = await self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Names",
                        fallback=(),
                        load_warnings=load_warnings,
                        operation=lambda: HttpNodeAppAccess(
                            reader=self, node=node, app_name=app_name, user=user
                        ).names(),
                    )
                model = self._mods_page_model(
                    node=node,
                    page_data=AppPageData(
                        app_entry=app_entry,
                        configs=configs,
                        saves=saves,
                        blueprints=blueprints,
                        settings=settings,
                        console_actions=console_actions,
                        mods=mods,
                        app_start_blocked=self._app_start_blocked_remote(
                            app_name=app_entry.name,
                            app_stats=mods.app_stats,
                            start_blocked_app_ids=() if system_summary is None else system_summary.start_blocked_app_ids,
                        ),
                        load_warnings=tuple(load_warnings),
                        factorio_mod_settings=factorio_mod_settings,
                        name_groups=name_groups,
                    ),
                    chat_url=(self.node_app_chat_path(node.node_name, app_entry.name) if app_entry.supports_chat else None),
                )
            else:
                empty_saves = (
                    self._empty_remote_save_list(app_entry=app_entry, node=node)
                    if app_entry.supports_saves and can_manage_app
                    else None
                )
                empty_blueprints = (
                    self._empty_remote_blueprint_list(app_entry=app_entry, node=node)
                    if show_blueprints
                    else None
                )
                empty_settings = (
                    self._empty_remote_setting_list(app_entry=app_entry, node=node)
                    if app_entry.supports_settings and can_manage_app
                    else None
                )
                empty_console_actions = (
                    self._empty_remote_console_action_list(app_entry=app_entry, node=node)
                    if app_entry.supports_console_actions and can_manage_app
                    else None
                )
                saves_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Saves",
                        fallback=empty_saves,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_save_list_async(node, app_name, user),
                    )
                    if empty_saves is not None and active_tab_id == "saves"
                    else asyncio.sleep(0, result=empty_saves)
                )
                blueprints_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Blueprints",
                        fallback=empty_blueprints,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_blueprint_list_async(node, app_name, user),
                    )
                    if empty_blueprints is not None and active_tab_id == "blueprints"
                    else asyncio.sleep(0, result=empty_blueprints)
                )
                settings_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Settings",
                        fallback=empty_settings,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_setting_list_async(node, app_name, user),
                    )
                    if empty_settings is not None and active_tab_id == "settings"
                    else asyncio.sleep(0, result=empty_settings)
                )
                console_actions_job = (
                    self._safe_remote_optional_page_section(
                        node=node,
                        app_name=app_name,
                        section_label="Console",
                        fallback=empty_console_actions,
                        load_warnings=load_warnings,
                        operation=lambda: self._remote_console_action_list_async(node, app_name, user),
                    )
                    if empty_console_actions is not None and active_tab_id == "console"
                    else asyncio.sleep(0, result=empty_console_actions)
                )
                remote_results = await asyncio.gather(
                    configs_job,
                    saves_job,
                    blueprints_job,
                    settings_job,
                    console_actions_job,
                    factorio_mod_settings_job,
                    self._remote_app_runtime_summary_async(node, app_name, user),
                    self._remote_node_system_summary_or_none_async(
                        node,
                        user,
                        error_context="Remote mod web overview system summary failed",
                    ),
                )
                configs = cast(ConfigCatalogue, remote_results[0])
                saves = cast(NodeSaveList | None, remote_results[1])
                blueprints = cast(NodeBlueprintList | None, remote_results[2])
                settings = cast(NodeSettingList | None, remote_results[3])
                console_actions = cast(NodeConsoleActionList | None, remote_results[4])
                factorio_mod_settings = cast(NodeFactorioModSettings | None, remote_results[5])
                app_stats = cast(NodeAppRuntimeSummary | None, remote_results[6])
                system_summary = cast(NodeSystemSummary | None, remote_results[7])
                model = self._overview_page_model(
                    node=node,
                    page_data=AppPageData(
                        app_entry=app_entry,
                        configs=configs,
                        saves=saves,
                        blueprints=blueprints,
                        settings=settings,
                        console_actions=console_actions,
                        mods=None,
                        runtime_summary=app_stats,
                        app_start_blocked=self._app_start_blocked_remote(
                            app_name=app_entry.name,
                            app_stats=app_stats,
                            start_blocked_app_ids=() if system_summary is None else system_summary.start_blocked_app_ids,
                        ),
                        load_warnings=tuple(load_warnings),
                        factorio_mod_settings=factorio_mod_settings,
                    ),
                    chat_url=(self.node_app_chat_path(node.node_name, app_entry.name) if app_entry.supports_chat else None),
                )

            async def _refresh_app_stats() -> NodeAppRuntimeSummary | None:
                return await self._remote_app_runtime_summary_async(node, app_name, user)

            async def _refresh_runtime_model() -> ModWebBasePageModel:
                return await self._refresh_runtime_model(model=model, user=user)

            async def _load_tab(tab_id: str) -> ModWebBasePageModel:
                return await self._load_remote_app_tab(
                    tab_id=tab_id,
                    model=model,
                    node=node,
                    app_entry=app_entry,
                    app_name=app_name,
                    user=user,
                )

            def _subscribe_app_state(
                on_update: Callable[[NodeAppStateStreamEvent], None],
            ) -> Callable[[], None]:
                return self._create_remote_app_state_subscription(
                    node=node,
                    app_name=app_name,
                    user=user,
                    on_update=on_update,
                )

            self._render_app_workspace(
                ui=ui,
                model=model,
                user=user,
                current_url=self._request_path(request),
                refresh_async_app_stats=_refresh_app_stats,
                refresh_async_runtime_model=_refresh_runtime_model,
                subscribe_app_state_updates=_subscribe_app_state,
                initial_system_summary=system_summary,
                load_tab=_load_tab,
            )
        except Exception as xcp:
            if self._remote_node_error_is_transient(xcp):
                detail = self._friendly_remote_node_error_text(xcp)
                log.info(
                    "Remote mod web app temporarily unavailable: node=%s app=%s reason=%s",
                    node_name,
                    app_name,
                    detail,
                )
            else:
                log.exception("Remote mod web app page render failed: node=%s app=%s", node_name, app_name)
            self._render_error_page(
                ui=ui, title="Page unavailable", detail=exception_detail_text(xcp), app_name=app_name,
                exception=xcp, node_name=node_name,
            )

    def _page_model_from_local_page_data(self, page_data: AppPageData) -> ModWebPageModel:
        if page_data.mods is None:
            raise ValueError(f"Local app page data for {page_data.app_entry.name!r} does not include mods.")
        current_node: ModWebNodeLink = self._current_node_link()
        mods: NodeModList = page_data.mods
        traffic_log.info(
            "Mod web page model built: app=%s mods=%s configs=%s saves=%s blueprints=%s settings=%s",
            page_data.app_entry.name,
            mods.summary.total_count,
            len(page_data.configs.configs),
            len(page_data.saves.saves) if page_data.saves is not None else 0,
            len(page_data.blueprints.blueprints) if page_data.blueprints is not None else 0,
            len(page_data.settings.settings) if page_data.settings is not None else 0,
        )
        return self._mods_page_model(
            node=current_node,
            page_data=page_data,
            chat_url=(self.app_chat_path(page_data.app_entry.name) if page_data.app_entry.supports_chat else None),
        )

    def _overview_model_from_local_page_data(self, page_data: AppPageData) -> ModWebOverviewPageModel:
        current_node: ModWebNodeLink = self._current_node_link()
        traffic_log.info(
            "Mod web overview model built: app=%s configs=%s saves=%s blueprints=%s settings=%s",
            page_data.app_entry.name,
            len(page_data.configs.configs),
            len(page_data.saves.saves) if page_data.saves is not None else 0,
            len(page_data.blueprints.blueprints) if page_data.blueprints is not None else 0,
            len(page_data.settings.settings) if page_data.settings is not None else 0,
        )
        return self._overview_page_model(
            node=current_node,
            page_data=page_data,
            chat_url=(self.app_chat_path(page_data.app_entry.name) if page_data.app_entry.supports_chat else None),
        )

    async def _build_page_model(self, app: App, *, user: ModWebUser) -> ModWebPageModel:
        page_data = await self._build_local_app_page_data(app, user=user)
        return self._page_model_from_local_page_data(page_data)

    async def _build_overview_page_model(self, app: App, *, user: ModWebUser) -> ModWebOverviewPageModel:
        page_data = await self._build_local_app_page_data(app, user=user)
        return self._overview_model_from_local_page_data(page_data)

    def _mods_page_model(
        self,
        *,
        node: ModWebNodeLink,
        page_data: AppPageData,
        chat_url: str | None,
    ) -> ModWebPageModel:
        if page_data.mods is None:
            raise ValueError("Mod page data must include mods.")
        entry = page_data.app_entry
        app_api_url: str = self._node_app_api_url(node, page_data.mods.app_name)
        return cast(
            ModWebPageModel,
            self._page_model_with_tabs(
                ModWebPageModel(
                    node_name=node.node_name,
                    app_name=page_data.mods.app_name,
                    app_friendly=page_data.mods.app_friendly,
                    app_color_hex=entry.color_hex,
                    app_scope=entry.scope,
                    install_profile=entry.install_profile,
                    supports_configs=entry.supports_configs,
                    config_read_level=entry.config_read_level,
                    config_write_level=entry.config_write_level,
                    mods=page_data.mods,
                    configs=page_data.configs,
                    saves=page_data.saves,
                    app_stats=page_data.app_stats,
                    app_start_blocked=page_data.app_start_blocked,
                    settings=page_data.settings,
                    app_title_font_preset=entry.title_font_preset,
                    console_actions=page_data.console_actions,
                    blueprints=page_data.blueprints,
                    map_url=entry.map_url,
                    supports_chat=entry.supports_chat,
                    chat_url=chat_url,
                    resource_points=entry.resource_points,
                    join_address=entry.join_address,
                    join_direct_ip_address=entry.join_direct_ip_address,
                    activity_providers=entry.activity_providers,
                    load_warnings=page_data.load_warnings,
                    name_groups=page_data.name_groups,
                    factorio_mod_settings=page_data.factorio_mod_settings,
                    download_all_url=f"{app_api_url}/mods/download?{urlencode({'enabled_only': 'false'})}",
                    download_enabled_url=f"{app_api_url}/mods/download?{urlencode({'enabled_only': 'true'})}",
                    mod_download_urls={
                        mod.id: f"{app_api_url}/mods/{quote(mod.name, safe='')}/download"
                        for mod in page_data.mods.mods
                        if mod.source is ModSourceKind.LOCAL and mod.supports_action(ModAction.DOWNLOAD)
                    },
                ).with_client_pack_state(entry),
            ),
        )

    def _overview_page_model(
        self,
        *,
        node: ModWebNodeLink,
        page_data: AppPageData,
        chat_url: str | None,
    ) -> ModWebOverviewPageModel:
        entry = page_data.app_entry
        return cast(
            ModWebOverviewPageModel,
            self._page_model_with_tabs(
                ModWebOverviewPageModel(
                    node_name=node.node_name,
                    app_name=entry.name,
                    app_friendly=entry.friendly,
                    app_color_hex=entry.color_hex,
                    app_scope=entry.scope,
                    install_profile=entry.install_profile,
                    supports_configs=entry.supports_configs,
                    config_read_level=entry.config_read_level,
                    config_write_level=entry.config_write_level,
                    configs=page_data.configs,
                    saves=page_data.saves,
                    app_stats=page_data.app_stats,
                    app_start_blocked=page_data.app_start_blocked,
                    settings=page_data.settings,
                    app_title_font_preset=entry.title_font_preset,
                    console_actions=page_data.console_actions,
                    blueprints=page_data.blueprints,
                    map_url=entry.map_url,
                    supports_chat=entry.supports_chat,
                    chat_url=chat_url,
                    resource_points=entry.resource_points,
                    join_address=entry.join_address,
                    join_direct_ip_address=entry.join_direct_ip_address,
                    activity_providers=entry.activity_providers,
                    load_warnings=page_data.load_warnings,
                    factorio_mod_settings=page_data.factorio_mod_settings,
                ),
            ),
        )

    def _model_with_runtime_state(
        self,
        model: ModWebBasePageModel,
        *,
        app_stats: NodeAppRuntimeSummary | None,
        app_start_blocked: bool,
    ) -> ModWebBasePageModel:
        return self._page_model_with_tabs(
            replace(
                model,
                app_stats=app_stats,
                activity_providers=app_stats.activity_providers
                if app_stats and app_stats.activity_providers
                else model.activity_providers,
                app_start_blocked=app_start_blocked,
            )
        )

    async def _refresh_runtime_model(self, *, model: ModWebBasePageModel, user: ModWebUser) -> ModWebBasePageModel:
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        app_stats, system_summary = await asyncio.gather(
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
        )
