from __future__ import annotations

from typing import TYPE_CHECKING

from modmux.models import Provider

from apps._config import (
    MOD_PAGE_PROVIDER_BY_LAUNCHER,
    LauncherMetadataMatchReason,
    LauncherProviderUrls,
    ModPageMatchConfidence,
    known_mod_page_providers,
)
from apps._mod_catalog import ModAction, ModSourceKind

from node_api.mod import MetadataJobStatus
from node_api.app_state import NodeAppMutationRequest

from .constants import (
    _DOWNLOAD_FEEDBACK_DELAY_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
)
from .download_progress import download_transfer_url
from .nicegui_protocols import ModWebUi
from .runtime_imports import (
    Awaitable,
    BadgeTone,
    BulkLauncherMetadataDiscovery,
    Button,
    Callable,
    Checkbox,
    ClientPackConfig,
    ClientPackPolicy,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageDiscovery,
    ModPageLink,
    ModPlacement,
    ModType,
    ModWebUser,
    NodeApiScope,
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppMutationResult,
    NodeBulkLauncherMetadataApplyResult,
    NodeCapacityMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
    NodeModEntry,
    NodeModList,
    NodeModMutationAction,
    NodeModMutationResult,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    Power_Level,
    RestartTarget,
    assert_never,
    asyncio,
    config,
    quote,
    required_app_mutation_level,
    required_app_mutation_scope,
    required_mod_mutation_level,
)
from .service_base import ModWebServiceSupport
from .types import (
    ModDownloadKind,
    ModWebBasePageModel,
    ModWebNodeLink,
    ModWebPageModel,
)

if TYPE_CHECKING:
    from nicegui.elements.dialog import Dialog
    from nicegui.events import ValueChangeEventArguments


def _launcher_provider_selection_payload(
    providers: tuple[Provider, ...] | None,
) -> dict[str, list[str]]:
    if providers is None:
        return {}
    return {"providers": [provider.value for provider in providers]}


class ModWebActionsMixin(ModWebServiceSupport):
    @staticmethod
    async def _run_with_loading_button(
        *,
        button: Button,
        action: Callable[[], Awaitable[None]],
    ) -> None:
        button.props("loading")
        try:
            await action()
        finally:
            button.props(remove="loading")

    @staticmethod
    def _automatic_mod_pages(discovery: ModPageDiscovery) -> tuple[ModPageLink, ...] | None:
        selected_pages: list[ModPageLink] = []
        for provider_result in discovery.providers:
            if not provider_result.candidates:
                continue
            confident_candidates = tuple(
                candidate
                for candidate in provider_result.candidates
                if candidate.confidence is not ModPageMatchConfidence.POSSIBLE
            )
            if len(confident_candidates) != 1:
                return None
            selected_pages.append(confident_candidates[0].page)
        return tuple(selected_pages)

    @staticmethod
    def _automatic_launcher_urls(
        discovery: LauncherMetadataDiscovery,
    ) -> dict[Provider, str] | None:
        selected_urls: dict[Provider, str] = {}
        for provider_result in discovery.providers:
            if not provider_result.candidates:
                continue
            if len(provider_result.candidates) != 1:
                return None
            candidate = provider_result.candidates[0]
            if candidate.match_reasons == (LauncherMetadataMatchReason.FILENAME,):
                return None
            selected_urls[provider_result.provider] = candidate.file_page_url
        return selected_urls

    @staticmethod
    def _launcher_providers_missing_mod_pages(
        *,
        providers: tuple[Provider, ...],
        launcher_urls: LauncherProviderUrls,
        mod_pages: tuple[ModPageLink, ...],
    ) -> frozenset[Provider]:
        existing_page_providers = known_mod_page_providers(mod_pages)
        return frozenset(
            provider
            for provider in providers
            if not launcher_urls.has_provider(provider)
            and MOD_PAGE_PROVIDER_BY_LAUNCHER[provider] not in existing_page_providers
        )

    @staticmethod
    def _client_pack_default_selected_after_policy_change(
        *,
        previous_policy: ClientPackPolicy,
        selected_policy: ClientPackPolicy,
        current_value: bool,
    ) -> bool:
        if (
            selected_policy is ClientPackPolicy.OPTIONAL
            and previous_policy is not ClientPackPolicy.OPTIONAL
        ):
            return True
        return current_value

    @staticmethod
    def _mod_type_badge_tone(mod_type: ModType) -> BadgeTone:
        match mod_type:
            case ModType.REGULAR:
                return "grey"
            case ModType.CLIENT:
                return "purple"
            case ModType.SERVER:
                return "warn"
            case ModType.COREMOD:
                return "red"
            case ModType.BUILTIN:
                return "black"
            case ModType.YUKIBOT:
                return "purple"

    @staticmethod
    def _mod_download_summary(entry: NodeModEntry) -> str:
        if entry.supports_action(ModAction.DOWNLOAD):
            return "Available"
        if not entry.download_is_policy_blocked:
            return ModWebServiceSupport._mod_download_unavailable_label(entry)
        reason = entry.download_block_label or entry.download_block_reason
        return "Blocked" if reason is None else f"Blocked — {reason}"

    @staticmethod
    def _mod_client_pack_summary(entry: NodeModEntry) -> str:
        if entry.mod_type is ModType.BUILTIN:
            return "Excluded — Built-in"
        if entry.placement is ModPlacement.SERVER_DISABLED:
            return "Excluded — Server disabled"
        if not entry.supports_action(ModAction.DOWNLOAD):
            if not entry.download_is_policy_blocked:
                return f"Not applicable — {ModWebServiceSupport._mod_download_unavailable_label(entry)}"
            return "Excluded — File download blocked"
        if not entry.client_pack.included_in_client:
            return "Not included"
        if not entry.client_pack_eligible:
            return "Excluded — Ineligible"

        match entry.client_pack.policy:
            case ClientPackPolicy.REQUIRED:
                return "Required"
            case ClientPackPolicy.OPTIONAL:
                default_state = "included" if entry.client_pack.default_selected else "not included"
                return f"Optional — {default_state} by default"
            case ClientPackPolicy.ALTERNATIVE:
                assert entry.client_pack.choice_group is not None
                suffix = " (default)" if entry.client_pack.default_choice else ""
                return f"Alternative — {entry.client_pack.choice_group}{suffix}"
            case _:
                assert_never(entry.client_pack.policy)

    @staticmethod
    def _is_protected_mod(entry: NodeModEntry) -> bool:
        return entry.mod_type.is_protected

    def _resolve_mod_entry(self, *, model: ModWebPageModel, mod_name: str) -> NodeModEntry:
        """Resolve a source-qualified UI identity, with a local legacy fallback."""

        for entry in model.mods.mods:
            if entry.id == mod_name:
                return entry
        local_matches = tuple(
            entry
            for entry in model.mods.mods
            if entry.source is ModSourceKind.LOCAL and entry.name == mod_name
        )
        if len(local_matches) == 1:
            return local_matches[0]
        raise ValueError(f"Unknown mod: {mod_name}")

    @staticmethod
    def _require_legacy_local_mod_entry(entry: NodeModEntry) -> None:
        if entry.source is not ModSourceKind.LOCAL:
            raise PermissionError(f"{entry.source.label} entries are read-only in this view.")

    @staticmethod
    def _supports_legacy_local_action(entry: NodeModEntry, action: ModAction) -> bool:
        """Return whether the legacy local routes can safely perform an action."""

        return entry.source is ModSourceKind.LOCAL and entry.supports_action(action)

    @classmethod
    def _require_local_entry_action(cls, *, entry: NodeModEntry, action: ModAction) -> None:
        cls._require_legacy_local_mod_entry(entry)
        if not cls._supports_legacy_local_action(entry, action):
            raise PermissionError(f"This mod does not support {action.value.replace('_', ' ')}.")

    @staticmethod
    def _is_gmod_workshop_client_content_delete(
        *,
        entry: NodeModEntry,
        action: NodeModMutationAction,
    ) -> bool:
        """Return whether a source-owned Workshop client row may use Delete."""

        return (
            action is NodeModMutationAction.DELETE
            and entry.source is ModSourceKind.STEAM_WORKSHOP
            and entry.placement is ModPlacement.CLIENT_ONLY
            and entry.client_required
            and entry.supports_action(ModAction.DELETE)
        )

    @staticmethod
    def _is_gmod_workshop_client_requirement_update(
        *,
        entry: NodeModEntry,
        action: NodeModMutationAction,
    ) -> bool:
        return (
            action is NodeModMutationAction.UPDATE_CLIENT_REQUIRED
            and entry.source is ModSourceKind.STEAM_WORKSHOP
            and entry.server_loadable
            and entry.supports_action(ModAction.UPDATE_CLIENT_REQUIRED)
        )

    def _user_can_mutate_mod(
        self,
        *,
        user: ModWebUser,
        entry: NodeModEntry,
        action: NodeModMutationAction,
    ) -> bool:
        if self._is_gmod_workshop_client_content_delete(entry=entry, action=action):
            return self._user_has_level(user, Power_Level.sudo)
        if self._is_gmod_workshop_client_requirement_update(entry=entry, action=action):
            return self._user_has_level(user, Power_Level.sudo)
        if not self._supports_legacy_local_action(entry, ModAction(action.value)):
            return False
        if self._is_builtin_mod(entry):
            return False
        required_level = required_mod_mutation_level(action, is_protected=self._is_protected_mod(entry))
        return self._user_has_level(user, required_level)

    def _available_mod_actions(
        self,
        *,
        user: ModWebUser,
        entry: NodeModEntry,
    ) -> tuple[NodeModMutationAction, ...]:
        ordered_actions: tuple[NodeModMutationAction, ...]
        if entry.placement is ModPlacement.CLIENT_ONLY:
            ordered_actions = (NodeModMutationAction.DELETE,)
        else:
            ordered_actions = (
                NodeModMutationAction.DISABLE if entry.enabled else NodeModMutationAction.ENABLE,
                NodeModMutationAction.DELETE,
            )
        return tuple(
            action for action in ordered_actions if self._user_can_mutate_mod(user=user, entry=entry, action=action)
        )

    async def _remote_app_mutation_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        mutation: NodeAppMutationRequest,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/mutate",
            scopes=(required_app_mutation_scope(mutation.action),),
            user=user,
            method="POST",
            json_payload=mutation.to_request_payload(),
            timeout=timeout_seconds,
        )
        return NodeAppMutationResult.from_mapping(payload)

    async def _remote_node_capacity_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> config.NodeCapacityProfile:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-capacity",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
        )
        return config.NodeCapacityProfile.model_validate(payload)

    async def _remote_app_installer_settings_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeAppInstallerSettingsState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/app-installer-settings",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
        )
        return NodeAppInstallerSettingsState.from_mapping(payload)

    async def _remote_node_disk_settings_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeDiskManagementState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-disk-settings",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
        )
        return NodeDiskManagementState.from_mapping(payload)

    async def _remote_discord_settings_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> config.DiscordSettings:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/discord-settings",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return config.DiscordSettings.model_validate(payload)

    async def _remote_node_system_action_async(
        self,
        node: ModWebNodeLink,
        action: NodeSystemAction,
        auto_restart_running_apps: bool,
        silent: bool,
        user: ModWebUser,
    ) -> NodeSystemActionResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/actions",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
            json_payload={
                "action": action.value,
                "auto_restart_running_apps": auto_restart_running_apps,
                "silent": silent,
            },
        )
        return NodeSystemActionResult.from_mapping(payload)

    async def _remote_node_system_capabilities_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeSystemCapabilities:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/capabilities",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return NodeSystemCapabilities.from_mapping(payload)

    async def _remote_restart_schedules_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeRestartScheduleState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/restart-schedules",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return NodeRestartScheduleState.from_mapping(payload)

    async def _remote_restart_state_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeRestartState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/restart-state",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return NodeRestartState.from_mapping(payload)

    async def _remote_update_restart_schedule_async(
        self,
        node: ModWebNodeLink,
        target: RestartTarget,
        interval_minutes: int | None,
        anchor_timestamp: int | None,
        user: ModWebUser,
    ) -> NodeRestartScheduleState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/restart-schedules",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
            json_payload={
                "target": target.value,
                "interval_minutes": interval_minutes,
                "anchor_timestamp": anchor_timestamp,
            },
        )
        return NodeRestartScheduleState.from_mapping(payload)

    async def _remote_skip_restart_schedule_async(
        self,
        node: ModWebNodeLink,
        target: RestartTarget,
        user: ModWebUser,
    ) -> NodeRestartScheduleState:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path=f"/system/restart-schedules/{quote(target.value, safe='')}/skip",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
        )
        return NodeRestartScheduleState.from_mapping(payload)

    async def _remote_update_node_capacity_async(
        self,
        node: ModWebNodeLink,
        capacity: config.NodeCapacityProfile,
        user: ModWebUser,
    ) -> NodeCapacityMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-capacity",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
            method="POST",
            json_payload=capacity.model_dump(mode="json"),
        )
        return NodeCapacityMutationResult.from_mapping(payload)

    async def _remote_update_app_installer_settings_async(
        self,
        node: ModWebNodeLink,
        settings: config.AppInstallerSettings,
        user: ModWebUser,
    ) -> NodeAppInstallerSettingsMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/app-installer-settings",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
            method="POST",
            json_payload=settings.model_dump(mode="json"),
        )
        return NodeAppInstallerSettingsMutationResult.from_mapping(payload)

    async def _remote_update_node_disk_settings_async(
        self,
        node: ModWebNodeLink,
        preferences: config.PersistedDiskPreferences,
        user: ModWebUser,
    ) -> NodeDiskSettingsMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-disk-settings",
            scopes=(NodeApiScope.NODE_MANAGE,),
            user=user,
            method="POST",
            json_payload=preferences.model_dump(mode="json"),
        )
        return NodeDiskSettingsMutationResult.from_mapping(payload)

    async def _remote_node_font_sources_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> config.NodeFontSourceSettings:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-font-sources",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return config.NodeFontSourceSettings.model_validate(payload)

    async def _remote_update_node_font_sources_async(
        self,
        node: ModWebNodeLink,
        settings: config.NodeFontSourceSettings,
        user: ModWebUser,
    ) -> NodeFontSourceSettingsMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/node-font-sources",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
            json_payload=settings.model_dump(mode="json"),
        )
        return NodeFontSourceSettingsMutationResult.from_mapping(payload)

    async def _remote_update_discord_settings_async(
        self,
        node: ModWebNodeLink,
        settings: config.DiscordSettings,
        user: ModWebUser,
    ) -> NodeDiscordSettingsMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/discord-settings",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
            json_payload=settings.model_dump(mode="json"),
        )
        return NodeDiscordSettingsMutationResult.from_mapping(payload)

    async def _mutate_mod(
        self,
        *,
        model: ModWebPageModel,
        mod_name: str | None = None,
        entry: NodeModEntry | None = None,
        action: NodeModMutationAction,
        user: ModWebUser,
    ) -> NodeModMutationResult:
        if (mod_name is None) is (entry is None):
            raise ValueError("Mod mutation requires exactly one mod identity.")
        resolved_entry = entry if entry is not None else self._resolve_mod_entry(model=model, mod_name=mod_name or "")
        if self._is_gmod_workshop_client_content_delete(entry=resolved_entry, action=action):
            if not self._user_has_level(user, Power_Level.sudo):
                raise PermissionError("Sudo access is required to manage Workshop client content.")
            result = await self._remote_gmod_workshop_client_content_delete_async(
                self._remote_node_link(model.node_name),
                model.app_name,
                resolved_entry.reference.source_key,
                user,
            )
            return result
        if self._is_gmod_workshop_client_requirement_update(entry=resolved_entry, action=action):
            if not self._user_has_level(user, Power_Level.sudo):
                raise PermissionError("Sudo access is required to manage Workshop client content.")
            result = await self._remote_gmod_workshop_item_client_required_update_async(
                self._remote_node_link(model.node_name),
                model.app_name,
                resolved_entry.reference.source_key,
                not resolved_entry.client_required,
                user,
            )
            return result
        self._require_local_entry_action(entry=resolved_entry, action=ModAction(action.value))
        if self._is_builtin_mod(resolved_entry):
            raise PermissionError("Built-in mods cannot be changed from mod web.")
        required_level = required_mod_mutation_level(action, is_protected=self._is_protected_mod(resolved_entry))
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required for this mod action.")
        node = self._remote_node_link(model.node_name)
        result = await self._remote_mod_mutation_async(node, model.app_name, resolved_entry.name, action, user)
        return result

    async def _refresh_mod_source(
        self,
        *,
        model: ModWebPageModel,
        source: ModSourceKind,
        user: ModWebUser,
    ) -> NodeModList:
        if not self._user_has_level(user, Power_Level.sudo):
            raise PermissionError("Sudo access is required to refresh a mod source.")
        return await self._remote_mod_source_refresh_async(
            self._remote_node_link(model.node_name),
            model.app_name,
            source,
            user,
        )

    async def _update_gmod_workshop_collection(
        self,
        *,
        model: ModWebPageModel,
        collection_id: str,
        user: ModWebUser,
    ) -> NodeModList:
        if not self._user_has_level(user, Power_Level.sudo):
            raise PermissionError("Sudo access is required to change the Workshop collection.")
        return await self._remote_gmod_workshop_collection_update_async(
            self._remote_node_link(model.node_name),
            model.app_name,
            collection_id,
            user,
        )

    async def _update_gmod_workshop_auto_update(
        self,
        *,
        model: ModWebPageModel,
        enabled: bool,
        user: ModWebUser,
    ) -> NodeModList:
        if not self._user_has_level(user, Power_Level.sudo):
            raise PermissionError("Sudo access is required to change Workshop auto-update.")
        return await self._remote_gmod_workshop_auto_update_async(
            self._remote_node_link(model.node_name),
            model.app_name,
            enabled,
            user,
        )

    async def _update_gmod_workshop_client_content(
        self,
        *,
        model: ModWebPageModel,
        item_ids: tuple[str, ...],
        user: ModWebUser,
    ) -> NodeModList:
        if not self._user_has_level(user, Power_Level.sudo):
            raise PermissionError("Sudo access is required to manage Workshop client content.")
        return await self._remote_gmod_workshop_client_content_update_async(
            self._remote_node_link(model.node_name),
            model.app_name,
            item_ids,
            user,
        )

    async def _add_gmod_workshop_client_content(
        self,
        *,
        model: ModWebPageModel,
        item_reference: str,
        user: ModWebUser,
    ) -> NodeModList:
        if not self._user_has_level(user, Power_Level.sudo):
            raise PermissionError("Sudo access is required to manage Workshop client content.")
        return await self._remote_gmod_workshop_client_content_add_async(
            self._remote_node_link(model.node_name),
            model.app_name,
            item_reference,
            user,
        )

    async def _remote_mod_mutation_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        mod_name: str,
        action: NodeModMutationAction,
        user: ModWebUser,
    ) -> NodeModMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/mods/{quote(mod_name, safe='')}/mutate",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={"action": action.value},
        )
        return NodeModMutationResult.from_mapping(payload)

    async def _update_mod_properties(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_type: ModType,
        download_block_reason: ModDownloadBlockReason | None,
        metadata_overrides: ModMetadataOverrides,
        mod_pages: tuple[ModPageLink, ...] = (),
        client_pack: ClientPackConfig | None = None,
        launcher_urls: LauncherProviderUrls,
        user: ModWebUser,
    ) -> NodeModMutationResult:
        self._require_local_entry_action(entry=entry, action=ModAction.UPDATE_PROPERTIES)
        if self._is_builtin_mod(entry):
            raise PermissionError("Built-in mod properties cannot be changed from mod web.")
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to edit mod properties.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/properties",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="PUT",
            json_payload={
                "mod_type": mod_type.value,
                "download_block_reason": (
                    download_block_reason.value if download_block_reason is not None else None
                ),
                "metadata_overrides": metadata_overrides.model_dump(mode="json"),
                "mod_pages": [page.model_dump(mode="json") for page in mod_pages],
                "client_pack": (client_pack or entry.client_pack).model_dump(mode="json"),
                "launcher_urls": launcher_urls.model_dump(mode="json"),
            },
        )
        result = NodeModMutationResult.from_mapping(payload)
        return result

    async def _update_mod_notes(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        notes: str | None,
        user: ModWebUser,
    ) -> NodeModMutationResult:
        self._require_local_entry_action(entry=entry, action=ModAction.UPDATE_NOTES)
        if not self._user_has_level(user, Power_Level.admin):
            raise PermissionError("Admin access is required to edit mod notes.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/notes",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="PUT",
            json_payload={"notes": notes},
        )
        return NodeModMutationResult.from_mapping(payload)

    async def _fetch_mod_launcher_metadata(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        launcher_urls: LauncherProviderUrls,
        providers: tuple[Provider, ...] | None = None,
        user: ModWebUser,
    ) -> LauncherMetadataResolution:
        self._require_local_entry_action(entry=entry, action=ModAction.UPDATE_PROPERTIES)
        if self._is_builtin_mod(entry):
            raise PermissionError("Built-in mod metadata cannot be fetched from mod web.")
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to fetch mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/launcher-metadata"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={
                "launcher_urls": launcher_urls.model_dump(mode="json"),
                **_launcher_provider_selection_payload(providers),
            },
        )
        return LauncherMetadataResolution.model_validate(payload)

    async def _resolve_mod_launcher_metadata(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_pages: tuple[ModPageLink, ...],
        existing_launcher_urls: LauncherProviderUrls,
        providers: tuple[Provider, ...] | None = None,
        user: ModWebUser,
    ) -> LauncherMetadataDiscovery:
        self._require_local_entry_action(entry=entry, action=ModAction.UPDATE_PROPERTIES)
        if self._is_builtin_mod(entry):
            raise PermissionError("Built-in mod metadata cannot be resolved from mod web.")
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to resolve mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}"
                "/launcher-metadata/resolve"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={
                "mod_pages": [page.model_dump(mode="json") for page in mod_pages],
                "existing_launcher_urls": existing_launcher_urls.model_dump(mode="json"),
                **_launcher_provider_selection_payload(providers),
            },
        )
        return LauncherMetadataDiscovery.model_validate(payload)

    async def _find_mod_pages(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        mod_pages: tuple[ModPageLink, ...],
        providers: tuple[Provider, ...] | None = None,
        user: ModWebUser,
    ) -> ModPageDiscovery:
        self._require_local_entry_action(entry=entry, action=ModAction.UPDATE_PROPERTIES)
        if self._is_builtin_mod(entry):
            raise PermissionError("Built-in mod pages cannot be resolved from mod web.")
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to resolve mod pages.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}"
                "/mod-pages/resolve"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={
                "mod_pages": [page.model_dump(mode="json") for page in mod_pages],
                **_launcher_provider_selection_payload(providers),
            },
        )
        return ModPageDiscovery.model_validate(payload)

    async def _start_bulk_mod_metadata_discovery(
        self,
        *,
        model: ModWebPageModel,
        mod_names: tuple[str, ...] = (),
        user: ModWebUser,
    ) -> MetadataJobStatus:
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to resolve mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/metadata/discover",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={"mod_names": list(mod_names)},
        )
        return MetadataJobStatus.model_validate(payload)

    async def _bulk_mod_metadata_discovery_result(
        self,
        *,
        model: ModWebPageModel,
        job_id: str,
        user: ModWebUser,
    ) -> BulkLauncherMetadataDiscovery:
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to view mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/metadata/discover/"
                f"{quote(job_id, safe='')}/result"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        return BulkLauncherMetadataDiscovery.model_validate(payload)

    async def _start_bulk_mod_metadata_apply(
        self,
        *,
        model: ModWebPageModel,
        discovery_id: str,
        mod_names: tuple[str, ...],
        apply_suggested_type_mod_names: tuple[str, ...] = (),
        user: ModWebUser,
    ) -> MetadataJobStatus:
        if not mod_names:
            raise ValueError("Select at least one exact metadata match to apply.")
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to update mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/metadata/apply",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={
                "discovery_id": discovery_id,
                "mod_names": list(mod_names),
                "apply_suggested_type_mod_names": list(apply_suggested_type_mod_names),
            },
        )
        return MetadataJobStatus.model_validate(payload)

    async def _bulk_mod_metadata_apply_result(
        self,
        *,
        model: ModWebPageModel,
        job_id: str,
        user: ModWebUser,
    ) -> NodeBulkLauncherMetadataApplyResult:
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to view mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/metadata/apply/"
                f"{quote(job_id, safe='')}/result"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        return NodeBulkLauncherMetadataApplyResult.model_validate(payload)

    async def _metadata_job(
        self, *, model: ModWebPageModel, user: ModWebUser, job_id: str | None = None,
    ) -> MetadataJobStatus | None:
        query = f"?job_id={quote(job_id, safe='')}" if job_id is not None else ""
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/metadata/job{query}",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        job = payload["job"]
        return MetadataJobStatus.model_validate(job) if job is not None else None

    async def _cancel_metadata_job(
        self, *, model: ModWebPageModel, job_id: str, user: ModWebUser
    ) -> MetadataJobStatus:
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to cancel mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/metadata/job/{quote(job_id, safe='')}/cancel",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={},
        )
        return MetadataJobStatus.model_validate(payload)

    @staticmethod
    def _mod_action_label(action: NodeModMutationAction, entry: NodeModEntry) -> str:
        match action:
            case NodeModMutationAction.ENABLE:
                return "Enable"
            case NodeModMutationAction.DISABLE:
                return "Disable"
            case NodeModMutationAction.TOGGLE_COREMOD:
                return "Coremod"
            case NodeModMutationAction.TOGGLE_DOWNLOAD_BLOCK:
                return "Unblock" if entry.download_is_policy_blocked else "Block"
            case NodeModMutationAction.UPDATE_PROPERTIES:
                return "Save Properties"
            case NodeModMutationAction.UPDATE_NOTES:
                return "Save Notes"
            case NodeModMutationAction.UPDATE_CLIENT_REQUIRED:
                return "Mark client optional" if entry.client_required else "Require on client"
            case NodeModMutationAction.DELETE:
                return "Delete"
            case _:
                assert_never(action)

    @staticmethod
    def _mod_action_button_classes(action: NodeModMutationAction, entry: NodeModEntry) -> str:
        match action:
            case NodeModMutationAction.ENABLE:
                return "mod-list-button state-disabled"
            case NodeModMutationAction.DISABLE:
                return "mod-list-button state-enabled"
            case NodeModMutationAction.TOGGLE_COREMOD:
                return "mod-list-button state-core-on" if entry.coremod else "mod-list-button state-core-off"
            case NodeModMutationAction.TOGGLE_DOWNLOAD_BLOCK:
                return (
                    "mod-list-button state-blocked"
                    if entry.download_is_policy_blocked
                    else "mod-list-button state-open"
                )
            case NodeModMutationAction.UPDATE_PROPERTIES:
                return "mod-list-button"
            case NodeModMutationAction.UPDATE_NOTES:
                return "mod-list-button"
            case NodeModMutationAction.UPDATE_CLIENT_REQUIRED:
                return "mod-list-button secondary"
            case NodeModMutationAction.DELETE:
                return "mod-list-button danger"
            case _:
                assert_never(action)

    @staticmethod
    def _is_builtin_mod(entry: NodeModEntry) -> bool:
        return entry.mod_type is ModType.BUILTIN

    @staticmethod
    def _delete_selection_label(*, selected_count: int) -> str:
        if selected_count <= 0:
            return "Delete"
        return f"Delete {selected_count}"

    @staticmethod
    def _mod_result_count_label(*, visible_count: int, total_count: int) -> str:
        if visible_count < 0 or total_count < 0 or visible_count > total_count:
            raise ValueError("Mod result counts must satisfy 0 <= visible_count <= total_count.")
        mod_label: str = "mod" if total_count == 1 else "mods"
        if visible_count == total_count:
            return f"{total_count} {mod_label}"
        return f"{visible_count} of {total_count} {mod_label}"

    async def _mutate_app(
        self,
        *,
        model: ModWebBasePageModel,
        mutation: NodeAppMutationRequest,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult:
        required_level = required_app_mutation_level(mutation.action)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required for this app action.")
        return await self._remote_app_mutation_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            mutation=mutation,
            user=user,
            timeout_seconds=timeout_seconds,
        )

    async def _node_capacity(self, *, node_name: str, user: ModWebUser) -> config.NodeCapacityProfile:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_node_capacity_async(node, user)

    async def _app_installer_settings(
        self,
        *,
        node_name: str,
        user: ModWebUser,
    ) -> NodeAppInstallerSettingsState:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_app_installer_settings_async(node, user)

    async def _node_font_sources(self, *, node_name: str, user: ModWebUser) -> config.NodeFontSourceSettings:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node = self._remote_node_link(node_name)
        return await self._remote_node_font_sources_async(node, user)

    async def _node_disk_settings(self, *, node_name: str, user: ModWebUser) -> NodeDiskManagementState:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_node_disk_settings_async(node, user)

    async def _discord_settings(self, *, node_name: str, user: ModWebUser) -> config.DiscordSettings:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node = self._remote_node_link(node_name)
        return await self._remote_discord_settings_async(node, user)

    async def _update_node_capacity(
        self,
        *,
        node_name: str,
        user: ModWebUser,
        capacity: config.NodeCapacityProfile,
    ) -> NodeCapacityMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_update_node_capacity_async(node, capacity, user)

    async def _update_app_installer_settings(
        self,
        *,
        node_name: str,
        user: ModWebUser,
        settings: config.AppInstallerSettings,
    ) -> NodeAppInstallerSettingsMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_update_app_installer_settings_async(node, settings, user)

    async def _update_node_font_sources(
        self,
        *,
        node_name: str,
        user: ModWebUser,
        settings: config.NodeFontSourceSettings,
    ) -> NodeFontSourceSettingsMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node = self._remote_node_link(node_name)
        return await self._remote_update_node_font_sources_async(node, settings, user)

    async def _update_node_disk_settings(
        self,
        *,
        node_name: str,
        user: ModWebUser,
        preferences: config.PersistedDiskPreferences,
    ) -> NodeDiskSettingsMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.root)
        node = self._remote_node_link(node_name)
        return await self._remote_update_node_disk_settings_async(node, preferences, user)

    async def _update_discord_settings(
        self,
        *,
        node_name: str,
        user: ModWebUser,
        settings: config.DiscordSettings,
    ) -> NodeDiscordSettingsMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node = self._remote_node_link(node_name)
        return await self._remote_update_discord_settings_async(node, settings, user)

    @staticmethod
    def _render_mod_detail_item(*, ui: ModWebUi, label: str, value: str) -> None:
        with ui.column().classes("mod-detail-item gap-1"):
            ui.label(label).classes("mod-stat-label")
            ui.label(value).classes("mod-stat-value break-words")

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
    ) -> Checkbox | None:
        row_classes = ["mod-row", "w-full"]
        if entry.download_is_policy_blocked:
            row_classes.append("blocked")
        elif entry.placement is ModPlacement.SERVER_DISABLED:
            row_classes.append("mod-row-disabled")
        dialog: Dialog | None = None

        def open_mod_info_dialog(_event: object | None = None) -> None:
            nonlocal dialog
            if dialog is None:
                dialog = self._render_mod_info_dialog(
                    ui=ui,
                    entry=entry,
                    model=model,
                    user=user,
                )
            dialog.open()

        source_page = self._mod_source_page(entry)
        show_source_page_link = (
            source_page is not None
            and not entry.download_is_policy_blocked
            and (download_url is None or not entry.supports_action(ModAction.DOWNLOAD))
        )
        row = ui.row().classes(" ".join((*row_classes, "mod-row-clickable")))
        row.on("click", open_mod_info_dialog)
        with row:
            checkbox: Checkbox | None = None
            if show_selection and can_select:
                checkbox = (
                    ui.checkbox(value=False, on_change=on_change)
                    .props("dense")
                    .classes("mod-row-selection-checkbox")
                )
                checkbox.on("click", js_handler="(event) => event.stopPropagation()")
            with ui.column().classes("mod-row-main gap-0"):
                ui.label(entry.friendly).classes("mod-row-title")
                ui.label(entry.name).classes("mod-row-file")
            with ui.row().classes("mod-row-meta"):
                client_requirement = self._mod_client_requirement(entry)
                if client_requirement is not None:
                    ui.label(f"Client {client_requirement.lower()}").classes("mod-pill size")
                if not show_source_page_link:
                    ui.label(entry.source.label).classes("mod-pill")
                ui.label(entry.size_text).classes("mod-pill size")
                if entry.placement is ModPlacement.CLIENT_ONLY:
                    ui.label(entry.placement.label).classes("mod-pill")
                if entry.client_pack.policy is not ClientPackPolicy.REQUIRED:
                    ui.label(entry.client_pack.policy.label).classes("mod-pill")
                show_download_block_badge: bool = entry.download_is_policy_blocked and not (
                    entry.mod_type is ModType.SERVER
                    and entry.download_block_reason == ModDownloadBlockReason.SERVER_ONLY.value
                )
                if show_download_block_badge:
                    ui.label(entry.download_block_label or "Not downloadable").classes("mod-pill blocked")
            if download_url is None or not entry.supports_action(ModAction.DOWNLOAD):
                unavailable_label = self._mod_download_unavailable_label(entry)
                unavailable_classes = "mod-row-download blocked" if entry.download_is_policy_blocked else "mod-row-download"
                if not show_source_page_link:
                    ui.label(unavailable_label).classes(unavailable_classes)
                else:
                    assert source_page is not None
                    source_link = ui.link(source_page.name, source_page.url, new_tab=True).classes(unavailable_classes)
                    source_link.props('rel="noopener noreferrer"')
                    source_link.on("click", js_handler="(event) => event.stopPropagation()")
            else:

                async def download_single() -> None:
                    await self._start_download(
                        ui=ui,
                        user=user,
                        model=model,
                        url=download_url,
                        message=self._download_feedback_message(
                            kind=ModDownloadKind.SINGLE,
                            app_friendly=app_friendly,
                            mod_friendly=entry.friendly,
                        ),
                        filenames=(entry.name,),
                    )

                ui.button("Download", on_click=download_single).props("flat dense no-caps").classes(
                    "mod-row-download"
                ).on("click", js_handler="(event) => event.stopPropagation()")
            with ui.column().classes("mod-setting-badge-rail mod-mod-type-badge-rail"):
                self._badge(
                    ui=ui,
                    text=entry.mod_type.label,
                    tone=self._mod_type_badge_tone(entry.mod_type),
                    extra_classes="mod-setting-badge mod-mod-type-badge",
                )
        return checkbox

    async def _start_download(
        self,
        *,
        ui: ModWebUi,
        user: ModWebUser,
        model: ModWebBasePageModel,
        url: str,
        message: str,
        filenames: tuple[str, ...],
    ) -> None:
        if len(filenames) != 1:
            raise ValueError("A download request requires exactly one transfer label.")
        try:
            transfer_id = self._backend.start_download_transfers(
                user_id=user.discord_id,
                filenames=filenames,
                detail_text=message,
                node_color_hex=self._node_role_color_hex(node_name=model.node_name),
                app_color_hex=model.app_color_hex,
            )[0]
        except RuntimeError as xcp:
            ui.notify(str(xcp), type="warning")
            return
        try:
            ui.notify(message, type="info")
            await asyncio.sleep(_DOWNLOAD_FEEDBACK_DELAY_SECONDS)
            tracked_url = download_transfer_url(url, transfer_id)
            download = getattr(ui, "download", None)
            if callable(download):
                download(tracked_url)
                return
            ui.navigate.to(tracked_url)
        except BaseException:
            self._backend.fail_transfer(transfer_id=transfer_id, detail_text="Could not start the browser download.")
            raise

    @staticmethod
    def _download_feedback_message(
        *,
        kind: ModDownloadKind,
        app_friendly: str,
        mod_friendly: str | None = None,
        selected_count: int | None = None,
    ) -> str:
        match kind:
            case ModDownloadKind.ENABLED:
                return f"Preparing enabled mod download for {app_friendly}."
            case ModDownloadKind.ALL:
                return f"Preparing full mod download for {app_friendly}."
            case ModDownloadKind.CLIENT_PACK:
                return f"Preparing client pack for {app_friendly}."
            case ModDownloadKind.SELECTED:
                if selected_count is None or selected_count < 1:
                    raise ValueError("Selected downloads require a positive selected_count.")
                mod_label = "mod" if selected_count == 1 else "mods"
                return f"Preparing download for {selected_count} selected {mod_label} from {app_friendly}."
            case ModDownloadKind.SINGLE:
                if mod_friendly is None or not mod_friendly.strip():
                    raise ValueError("Single downloads require a mod_friendly value.")
                return f"Preparing download for {mod_friendly} from {app_friendly}."
            case _:
                assert_never(kind)
