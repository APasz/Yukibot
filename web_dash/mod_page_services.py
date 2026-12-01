from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Literal, Protocol

from modmux.models import Provider
from nicegui.element import Element
from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.dialog import Dialog
from nicegui.elements.label import Label
from nicegui.events import ValueChangeEventArguments

from _security import Power_Level
from apps._config import (
    BulkLauncherMetadataDiscovery,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackPolicy,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    LauncherProviderUrls,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageDiscovery,
    ModPageLink,
    ModPlacement,
    ModType,
)
from apps._mod_catalog import ModAction
from apps.factorio.node_api import (
    NodeModDependencyEntry,
    NodeModDependencyResolutionResult,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
)
from apps.minecraft.pack_export import PackFormat, PackPurpose
from mod_web_auth import ModWebUser
from mod_web_theme import BadgeTone
from node_api.mod import (
    NodeBulkLauncherMetadataApplyResult,
    NodeModEntry,
    NodeModMutationAction,
    NodeModMutationResult,
    NodeModSourceStatus,
    NodeModSummary,
    NodeModUploadBatchResult,
)
from node_api.operation_service import NodeOperationView
from node_api.operations import NodeOperationKind
from node_auth import NodeApiScope

from .backend import ModWebDashboardBackend
from .mod_page_context import (
    ModDependencySelectionSummary as _ModWebDependencySelectionSummary,
)
from .nicegui_protocols import ModWebUi, ModWebValueContainer
from .types import (
    ModDownloadKind,
    ModWebBasePageModel,
    ModWebDirectUploadTarget,
    ModWebModlistFormat,
    ModWebModSortOrder,
    ModWebNodeLink,
    ModWebPageModel,
    ModWebSearchOption,
    _ModWebModToolbarBindings,
    _ModWebModUpdateBatchResult,
)


class ModInteractionServices(Protocol):
    def _register_client_cleanup(
        self, *, ui: ModWebUi, cleanup: Callable[[], None]
    ) -> None: ...

    def _register_element_cleanup(
        self, *, element: object, cleanup: Callable[[], None]
    ) -> None: ...

    def _available_mod_actions(
        self, *, user: ModWebUser, entry: NodeModEntry
    ) -> tuple[NodeModMutationAction, ...]: ...

    def _guarded_reload(self, *, ui: ModWebUi, reason: str = ...) -> None: ...

    def _mod_client_requirement(
        self, entry: NodeModEntry
    ) -> Literal["Required", "Optional"] | None: ...

    async def _mutate_mod(
        self,
        *,
        model: ModWebPageModel,
        mod_name: str | None = ...,
        entry: NodeModEntry | None = ...,
        action: NodeModMutationAction,
        user: ModWebUser,
    ) -> NodeModMutationResult: ...

    async def _run_with_loading_button(
        self, *, button: Button, action: Callable[[], Awaitable[None]]
    ) -> None: ...

    def _user_has_level(
        self, user: ModWebUser, required_level: Power_Level
    ) -> bool: ...

    def _is_builtin_mod(self, entry: NodeModEntry) -> bool: ...


class ModDownloadServices(Protocol):
    def _download_base_url(self, model: ModWebPageModel) -> str: ...

    def _download_feedback_message(
        self,
        *,
        kind: ModDownloadKind,
        app_friendly: str,
        mod_friendly: str | None = ...,
        selected_count: int | None = ...,
    ) -> str: ...

    def _download_query(
        self,
        *,
        enabled_only: bool,
        selected_only: bool,
        excluded_only: bool = ...,
        mod_names: tuple[str, ...],
        client_pack: bool = ...,
        pack_purpose: PackPurpose | None = ...,
        pack_format: PackFormat = ...,
        publish_client_pack: bool = ...,
        publish_changelog: str | None = ...,
        include_kubejs_scripts: bool = ...,
        include_servers_dat: bool = ...,
        include_options_txt: bool = ...,
    ) -> dict[str, object]: ...

    async def _start_download(
        self,
        *,
        ui: ModWebUi,
        user: ModWebUser,
        model: ModWebBasePageModel,
        url: str,
        message: str,
        filenames: tuple[str, ...],
    ) -> None: ...


class ModRemoteServices(Protocol):
    @property
    def _backend(self) -> ModWebDashboardBackend: ...

    async def _remote_json_async(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser | None,
        method: Literal["GET", "PUT", "POST", "DELETE"] = ...,
        json_payload: Mapping[str, object] | None = ...,
        timeout: float | tuple[float, float] = ...,
        passthrough_errors: bool = ...,
    ) -> dict[str, object]: ...

    def _remote_node_link(self, node_name: str) -> ModWebNodeLink: ...


class ModBrowserServices(ModInteractionServices, ModDownloadServices, Protocol):
    def _cached_mod_update_ids(
        self, *, model: ModWebPageModel, entries: tuple[NodeModEntry, ...]
    ) -> frozenset[str]: ...

    async def _check_all_mod_updates(
        self,
        *,
        model: ModWebPageModel,
        entries: tuple[NodeModEntry, ...],
        user: ModWebUser,
        on_checking: Callable[[NodeModEntry], None] | None = ...,
    ) -> _ModWebModUpdateBatchResult: ...

    def _delete_selection_label(self, *, selected_count: int) -> str: ...

    def _filter_mod_entries(
        self,
        *,
        mods: tuple[NodeModEntry, ...],
        options: tuple[ModWebSearchOption, ...],
        search_query: str,
    ) -> tuple[NodeModEntry, ...]: ...

    def _flat_tab_card_classes(self, *, notepad: bool = ...) -> str: ...

    def _mod_download_unavailable_label(self, entry: NodeModEntry) -> str: ...

    def _mod_download_url(
        self, *, model: ModWebPageModel, entry: NodeModEntry
    ) -> str | None: ...

    def _mod_options(
        self, mods: tuple[NodeModEntry, ...]
    ) -> tuple[ModWebSearchOption, ...]: ...

    def _mod_result_count_label(
        self, *, visible_count: int, total_count: int
    ) -> str: ...

    def _mod_source_page(self, entry: NodeModEntry) -> ModPageLink | None: ...

    def _mod_type_badge_tone(self, mod_type: ModType) -> BadgeTone: ...

    def _mods_card_description(self, summary: NodeModSummary) -> str | None: ...

    def _render_flat_tab_header(
        self,
        *,
        ui: ModWebUi,
        title: str,
        description: str | None,
        secondary_description: str | None = ...,
    ) -> tuple[Label | None, Label | None]: ...

    def _render_gmod_workshop_source_panel(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
        source_status: NodeModSourceStatus,
    ) -> None: ...

    def _render_mod_download_row(
        self,
        *,
        ui: ModWebUi,
        entry: NodeModEntry,
        download_url: str | None,
        on_change: Callable[["ValueChangeEventArguments[bool]"], None],
        can_select: bool,
        show_selection: bool,
        app_friendly: str,
        model: ModWebPageModel,
        user: ModWebUser,
        has_update: bool = ...,
    ) -> Checkbox | None: ...

    def _render_mod_info_dialog(
        self,
        *,
        ui: ModWebUi,
        entry: NodeModEntry,
        model: ModWebPageModel,
        user: ModWebUser,
    ) -> "Dialog": ...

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
        start_selection: Callable[[], None] | None = ...,
        open_client_pack: Callable[[], None] | None = ...,
        open_modlist: Callable[[], None] | None = ...,
        open_client_pack_config: Callable[[], None] | None = ...,
        find_metadata: Callable[[], None] | None = ...,
        check_all_updates: Callable[[], Awaitable[None]] | None = ...,
        cancel_metadata: Callable[[], None] | None = ...,
        upload_mod: Callable[[], object] | None = ...,
        add_mod_link: Callable[[], object] | None = ...,
        show_search: bool = ...,
        search_query: str = ...,
        on_search: Callable[[ModWebValueContainer], None] | None = ...,
        show_sort: bool = ...,
        sort_order: ModWebModSortOrder = ...,
        on_sort: Callable[[ModWebValueContainer], None] | None = ...,
    ) -> _ModWebModToolbarBindings: ...

    def _render_modlist(
        self,
        mods: tuple[NodeModEntry, ...],
        *,
        instance_name: str,
        pack_version: str | None,
        output_format: ModWebModlistFormat,
        include_version: bool,
        include_filename: bool,
        include_pack_version: bool = ...,
        include_disabled: bool = ...,
        include_builtin: bool = ...,
        include_client: bool = ...,
    ) -> str: ...

    def _replace_browser_mod_sort_order(
        self, *, ui: ModWebUi, order: ModWebModSortOrder
    ) -> None: ...

    def _replace_browser_search_query(
        self, *, ui: ModWebUi, search_query: str
    ) -> None: ...

    def _restore_virtual_mod_scroll_position(
        self, *, ui: ModWebUi, node_name: str, app_name: str
    ) -> None: ...

    def _set_element_visibility(
        self, element: Label | Element, *, visible: bool
    ) -> None: ...

    def _sort_mod_entries(
        self, mods: tuple[NodeModEntry, ...], order: ModWebModSortOrder
    ) -> tuple[NodeModEntry, ...]: ...

    def _supported_client_pack_version(self, model: ModWebPageModel) -> str | None: ...

    def _supports_client_pack(self, model: ModWebPageModel) -> bool: ...

    def _tab_section_body_classes(self) -> str: ...


class ModUploadServices(ModInteractionServices, ModRemoteServices, Protocol):
    def _direct_mod_upload_target(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        placement: ModPlacement = ...,
    ) -> ModWebDirectUploadTarget: ...

    def _ensure_mod_list_dropzone_style(self, *, ui: ModWebUi) -> None: ...

    async def _install_mod_link(
        self,
        *,
        model: ModWebPageModel,
        url_to_install: str,
        user: ModWebUser,
        selected_mod_ids: tuple[str, ...] | None = ...,
        version: str | None = ...,
    ) -> NodeModUploadBatchResult: ...

    def _mod_dependency_entries_by_id(
        self, resolution: NodeModDependencyResolutionResult
    ) -> dict[str, NodeModDependencyEntry]: ...

    def _mod_dependency_selected_ids(
        self,
        *,
        resolution: NodeModDependencyResolutionResult,
        dependency_checkboxes: Mapping[str, Checkbox],
    ) -> tuple[str, ...]: ...

    def _mod_dependency_selection_summary(
        self,
        *,
        resolution: NodeModDependencyResolutionResult,
        dependency_checkboxes: Mapping[str, Checkbox],
    ) -> _ModWebDependencySelectionSummary: ...

    async def _mod_link_versions(
        self, *, model: ModWebPageModel, url_to_install: str, user: ModWebUser
    ) -> NodeModPortalVersionList: ...

    def _register_timer_cleanup(self, *, ui: ModWebUi, timer: object) -> None: ...

    async def _resolve_mod_link(
        self,
        *,
        model: ModWebPageModel,
        url_to_install: str,
        user: ModWebUser,
        version: str | None = ...,
    ) -> NodeModDependencyResolutionResult: ...

    def _start_direct_upload_transfer(
        self,
        *,
        model: ModWebBasePageModel,
        user: ModWebUser,
        label: str,
        detail_text: str,
    ) -> int: ...


class ClientPackServices(
    ModInteractionServices, ModDownloadServices, ModRemoteServices, Protocol
):
    def _client_pack_format_options(self, app_scope: str | None) -> dict[str, str]: ...

    def _default_client_pack_format(self, app_scope: str | None) -> PackFormat: ...

    def _resolve_client_pack_mod_names(
        self,
        *,
        mods: tuple[NodeModEntry, ...],
        optional_ids: frozenset[str],
        choice_ids: dict[str, str],
    ) -> tuple[str, ...]: ...

    def _show_client_pack_kubejs_toggle(
        self, app_scope: str | None, scripts: tuple[ClientPackKubeJsScript, ...]
    ) -> bool: ...


class ModMetadataServices(ModInteractionServices, Protocol):
    async def _bulk_mod_metadata_apply_result(
        self, *, model: ModWebPageModel, operation_id: str, user: ModWebUser
    ) -> NodeBulkLauncherMetadataApplyResult: ...

    async def _bulk_mod_metadata_discovery_result(
        self, *, model: ModWebPageModel, operation_id: str, user: ModWebUser
    ) -> BulkLauncherMetadataDiscovery: ...

    async def _cancel_node_operation(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
        kind: NodeOperationKind,
        user: ModWebUser,
    ) -> NodeOperationView: ...

    async def _node_operation(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
        kind: NodeOperationKind,
        user: ModWebUser,
    ) -> NodeOperationView: ...

    async def _node_operations(
        self, *, model: ModWebPageModel, kind: NodeOperationKind, user: ModWebUser
    ) -> tuple[NodeOperationView, ...]: ...

    async def _start_bulk_mod_metadata_apply(
        self,
        *,
        model: ModWebPageModel,
        discovery_operation_id: str,
        mod_names: tuple[str, ...],
        apply_suggested_type_mod_names: tuple[str, ...] = ...,
        user: ModWebUser,
    ) -> NodeOperationView: ...

    async def _start_bulk_mod_metadata_discovery(
        self,
        *,
        model: ModWebPageModel,
        mod_names: tuple[str, ...] = ...,
        user: ModWebUser,
    ) -> NodeOperationView: ...


class ModPageServices(
    ModBrowserServices,
    ModUploadServices,
    ClientPackServices,
    ModMetadataServices,
    Protocol,
):
    """Dependencies supplied once by the Portal composition root."""


class ModInfoServices(ModInteractionServices, Protocol):
    def _actionable_mod_update_result(
        self, result: NodeModUpdateCheckResult | None
    ) -> NodeModUpdateCheckResult | None: ...

    def _automatic_launcher_urls(
        self, discovery: LauncherMetadataDiscovery
    ) -> dict[Provider, str] | None: ...

    def _automatic_mod_pages(
        self, discovery: ModPageDiscovery
    ) -> tuple[ModPageLink, ...] | None: ...

    def _cached_mod_update_result(
        self, *, model: ModWebPageModel, entry: NodeModEntry
    ) -> NodeModUpdateCheckResult | None: ...

    async def _check_mod_update(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        user: ModWebUser,
        version: str | None = ...,
    ) -> NodeModUpdateCheckResult: ...

    def _client_pack_default_selected_after_policy_change(
        self,
        *,
        previous_policy: ClientPackPolicy,
        selected_policy: ClientPackPolicy,
        current_value: bool,
    ) -> bool: ...

    async def _fetch_mod_launcher_metadata(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        launcher_urls: LauncherProviderUrls,
        providers: tuple[Provider, ...] | None = ...,
        user: ModWebUser,
    ) -> LauncherMetadataResolution: ...

    async def _find_mod_pages(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_pages: tuple[ModPageLink, ...],
        providers: tuple[Provider, ...] | None = ...,
        user: ModWebUser,
    ) -> ModPageDiscovery: ...

    def _is_gmod_workshop_client_content_delete(
        self, *, entry: NodeModEntry, action: NodeModMutationAction
    ) -> bool: ...

    def _launcher_providers_missing_mod_pages(
        self,
        *,
        providers: tuple[Provider, ...],
        launcher_urls: LauncherProviderUrls,
        mod_pages: tuple[ModPageLink, ...],
    ) -> frozenset[Provider]: ...

    def _mod_action_button_classes(
        self, action: NodeModMutationAction, entry: NodeModEntry
    ) -> str: ...

    def _mod_action_label(
        self, action: NodeModMutationAction, entry: NodeModEntry
    ) -> str: ...

    def _mod_client_pack_summary(self, entry: NodeModEntry) -> str: ...

    def _mod_download_summary(self, entry: NodeModEntry) -> str: ...

    async def _mod_versions(
        self, *, model: ModWebPageModel, entry: NodeModEntry, user: ModWebUser
    ) -> NodeModPortalVersionList: ...

    def _render_mod_detail_item(
        self, *, ui: ModWebUi, label: str, value: str
    ) -> None: ...

    async def _resolve_mod_launcher_metadata(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_pages: tuple[ModPageLink, ...],
        existing_launcher_urls: LauncherProviderUrls,
        providers: tuple[Provider, ...] | None = ...,
        user: ModWebUser,
    ) -> LauncherMetadataDiscovery: ...

    def _supports_legacy_local_action(
        self, entry: NodeModEntry, action: ModAction
    ) -> bool: ...

    async def _update_mod(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        user: ModWebUser,
        version: str | None = ...,
    ) -> NodeModUploadBatchResult: ...

    async def _update_mod_notes(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        notes: str | None,
        user: ModWebUser,
    ) -> NodeModMutationResult: ...

    async def _update_mod_properties(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_type: ModType,
        download_block_reason: ModDownloadBlockReason | None,
        metadata_overrides: ModMetadataOverrides,
        mod_pages: tuple[ModPageLink, ...] = ...,
        client_pack: ClientPackConfig | None = ...,
        launcher_urls: LauncherProviderUrls,
        user: ModWebUser,
    ) -> NodeModMutationResult: ...

    def _user_can_mutate_mod(
        self, *, user: ModWebUser, entry: NodeModEntry, action: NodeModMutationAction
    ) -> bool: ...
