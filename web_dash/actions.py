from __future__ import annotations

import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from modmux.models import Provider

from apps._config import (
    KnownModPageProvider,
    LauncherMetadataMatchReason,
    LauncherProviderUrls,
    ModPageMatchConfidence,
    known_mod_page_provider_for_url,
)
from apps._mod_catalog import ModAction, ModReference, ModSourceKind
from apps.minecraft import MinecraftRecipeMutation
from apps._names import NameGroup

from .constants import (
    _DOWNLOAD_FEEDBACK_DELAY_SECONDS,
    _MOD_UPDATE_CHECK_CACHE_MAX_ENTRIES,
    _MOD_UPDATE_CHECK_CACHE_TTL_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    log,
)
from .download_progress import download_transfer_url
from .nicegui_protocols import ModWebUi
from .runtime_imports import (
    AppUpdateOperationKind,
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
    NodeAppMutationAction,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
    NodeAppTransitionState,
    NodeBulkLauncherMetadataApplyResult,
    NodeCapacityMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
    NodeMinecraftRecipeMutationAction,
    NodeMinecraftRecipeMutationResult,
    NodeModEntry,
    NodeModList,
    NodeModMutationAction,
    NodeModMutationResult,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUpdateDependencyAction,
    NodeModUpdateStatus,
    NodeModUploadBatchResult,
    NodeOperationKind,
    NodeOperationView,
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
    urlencode,
)
from .service_base import ModWebServiceSupport
from .types import (
    ModDownloadKind,
    ModWebBasePageModel,
    ModWebNodeLink,
    ModWebPageModel,
    _ModWebKillControlState,
    _ModWebModUpdateBatchResult,
    _ModWebModUpdateCacheEntry,
    _ModWebModUpdateCacheKey,
    _ModWebStartStopControlState,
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


def _operation_path(
    *,
    operation_id: str,
    kind: NodeOperationKind,
    app_name: str,
    cancellation: bool = False,
) -> str:
    suffix = "/cancel" if cancellation else ""
    query = urlencode({"kind": kind.value, "app_name": app_name})
    return f"/operations/{quote(operation_id, safe='')}{suffix}?{query}"


def _operations_path(*, kind: NodeOperationKind, app_name: str) -> str:
    query = urlencode({"kind": kind.value, "app_name": app_name})
    return f"/operations?{query}"


class ModWebActionsMixin(ModWebServiceSupport):
    async def _save_name_group(
        self,
        *,
        model: ModWebBasePageModel,
        group: NameGroup,
        names: tuple[str, ...],
        user: ModWebUser,
    ) -> NameGroup:
        self._require_user_level(user=user, required_level=model.config_write_level)
        node = self._remote_node_link(model.node_name)
        payload = await self._remote_json_async(
            node=node,
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/names/{quote(group.group_id, safe='')}",
            scopes=(NodeApiScope.CONFIGS_WRITE,),
            user=user,
            method="PUT",
            json_payload={"names": list(names), "expected_revision": group.revision},
        )
        return NameGroup.from_mapping(payload)

    @staticmethod
    def _mod_update_cache_key(
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
    ) -> _ModWebModUpdateCacheKey:
        return _ModWebModUpdateCacheKey(
            node_name=model.node_name.casefold(),
            app_name=model.app_name.casefold(),
            mod_id=entry.id,
            installed_version=entry.version,
        )

    def _cached_mod_update_ids(
        self,
        *,
        model: ModWebPageModel,
        entries: tuple[NodeModEntry, ...],
    ) -> frozenset[str]:
        now = time.monotonic()
        with self._mod_update_check_cache_lock:
            return frozenset(
                entry.id
                for entry in entries
                if entry.source is ModSourceKind.LOCAL
                and (
                    cached := self._cached_mod_update_result_locked(
                        cache_key=self._mod_update_cache_key(model=model, entry=entry),
                        now=now,
                    )
                ) is not None
                and cached.status is NodeModUpdateStatus.UPDATE_AVAILABLE
            )

    def _cached_mod_update_result(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
    ) -> NodeModUpdateCheckResult | None:
        cache_key = self._mod_update_cache_key(model=model, entry=entry)
        now = time.monotonic()
        with self._mod_update_check_cache_lock:
            return self._cached_mod_update_result_locked(cache_key=cache_key, now=now)

    def _cached_mod_update_result_locked(
        self,
        *,
        cache_key: _ModWebModUpdateCacheKey,
        now: float,
    ) -> NodeModUpdateCheckResult | None:
        cached = self._mod_update_check_cache.get(cache_key)
        if cached is None:
            return None
        if cached.expires_at_seconds <= now:
            del self._mod_update_check_cache[cache_key]
            return None
        return cached.result

    @staticmethod
    def _actionable_mod_update_result(result: NodeModUpdateCheckResult | None) -> NodeModUpdateCheckResult | None:
        if result is None or result.status is not NodeModUpdateStatus.UPDATE_AVAILABLE:
            return None
        if any(dependency.action is NodeModUpdateDependencyAction.BLOCKED for dependency in result.dependencies):
            return None
        return result

    def _cache_mod_update_result(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        result: NodeModUpdateCheckResult,
    ) -> None:
        cache_key = self._mod_update_cache_key(model=model, entry=entry)
        now = time.monotonic()
        cache_entry = _ModWebModUpdateCacheEntry(
            result=result,
            expires_at_seconds=now + _MOD_UPDATE_CHECK_CACHE_TTL_SECONDS,
        )
        with self._mod_update_check_cache_lock:
            expired_keys = tuple(
                key
                for key, cached in self._mod_update_check_cache.items()
                if cached.expires_at_seconds <= now
            )
            for expired_key in expired_keys:
                del self._mod_update_check_cache[expired_key]
            if cache_key not in self._mod_update_check_cache and len(self._mod_update_check_cache) >= _MOD_UPDATE_CHECK_CACHE_MAX_ENTRIES:
                oldest_key = min(
                    self._mod_update_check_cache,
                    key=lambda key: self._mod_update_check_cache[key].expires_at_seconds,
                )
                del self._mod_update_check_cache[oldest_key]
            self._mod_update_check_cache[cache_key] = cache_entry

    def _invalidate_mod_update_cache(
        self,
        *,
        model: ModWebPageModel,
        mod_id: str | None = None,
        mod_name: str | None = None,
    ) -> None:
        if mod_id is not None and mod_name is not None:
            raise ValueError("Specify either a source-qualified mod ID or a legacy local mod name.")
        resolved_mod_id = mod_id
        if resolved_mod_id is None and mod_name is not None:
            resolved_mod_id = ModReference.local(mod_name).id
        node_name = model.node_name.casefold()
        app_name = model.app_name.casefold()
        with self._mod_update_check_cache_lock:
            cache_keys = tuple(
                key
                for key in self._mod_update_check_cache
                if key.node_name == node_name
                and key.app_name == app_name
                and (resolved_mod_id is None or key.mod_id == resolved_mod_id)
            )
            for cache_key in cache_keys:
                del self._mod_update_check_cache[cache_key]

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
        known_provider_by_launcher = {
            Provider.MODRINTH: KnownModPageProvider.MODRINTH,
            Provider.CURSEFORGE: KnownModPageProvider.CURSEFORGE,
        }
        existing_page_providers = {
            page_provider
            for page in mod_pages
            if (page_provider := known_mod_page_provider_for_url(page.url)) is not None
        }
        return frozenset(
            provider
            for provider in providers
            if not launcher_urls.has_provider(provider)
            and known_provider_by_launcher[provider] not in existing_page_providers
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
        return entry.mod_type in {ModType.COREMOD, ModType.BUILTIN}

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
        action: NodeAppMutationAction,
        user: ModWebUser,
        friendly_name: str | None = None,
        title_font_preset: str | None = None,
        notes: str | None = None,
        lifecycle_notice_started: bool | None = None,
        lifecycle_notice_stopped: bool | None = None,
        lifecycle_notice_crashed: bool | None = None,
        relay_notice_player_session: bool | None = None,
        relay_notice_player_death: bool | None = None,
        relay_notice_progress: bool | None = None,
        relay_advancements_enabled: bool | None = None,
        factorio_chat_relay_use_shout: bool | None = None,
        rcon_requires_online_players: bool | None = None,
        disabled_activity_provider_ids: tuple[str, ...] | None = None,
        running_cpu_points: int | None = None,
        running_ram_points: int | None = None,
        startup_cpu_points: int | None = None,
        startup_ram_points: int | None = None,
        steam_update_enabled: bool | None = None,
        steam_update_selected_branch: str | None = None,
        update_branch_id: str | None = None,
        steam_game_server_login_token: str | None = None,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult:
        json_payload: dict[str, object] = {"action": action.value}
        if friendly_name is not None:
            json_payload["friendly_name"] = friendly_name
        if title_font_preset is not None:
            json_payload["title_font_preset"] = title_font_preset
        if notes is not None:
            json_payload["notes"] = notes
        if lifecycle_notice_started is not None:
            json_payload["lifecycle_notice_started"] = lifecycle_notice_started
        if lifecycle_notice_stopped is not None:
            json_payload["lifecycle_notice_stopped"] = lifecycle_notice_stopped
        if lifecycle_notice_crashed is not None:
            json_payload["lifecycle_notice_crashed"] = lifecycle_notice_crashed
        if relay_notice_player_session is not None:
            json_payload["relay_notice_player_session"] = relay_notice_player_session
        if relay_notice_player_death is not None:
            json_payload["relay_notice_player_death"] = relay_notice_player_death
        if relay_notice_progress is not None:
            json_payload["relay_notice_progress"] = relay_notice_progress
        if relay_advancements_enabled is not None:
            json_payload["relay_advancements_enabled"] = relay_advancements_enabled
        if factorio_chat_relay_use_shout is not None:
            json_payload["factorio_chat_relay_use_shout"] = factorio_chat_relay_use_shout
        if rcon_requires_online_players is not None:
            json_payload["rcon_requires_online_players"] = rcon_requires_online_players
        if disabled_activity_provider_ids is not None:
            json_payload["disabled_activity_provider_ids"] = list(disabled_activity_provider_ids)
        if action is NodeAppMutationAction.UPDATE_DETAILS:
            json_payload["running_cpu_points"] = running_cpu_points
            json_payload["running_ram_points"] = running_ram_points
            json_payload["startup_cpu_points"] = startup_cpu_points
            json_payload["startup_ram_points"] = startup_ram_points
            json_payload["steam_update_enabled"] = steam_update_enabled
            json_payload["steam_update_selected_branch"] = steam_update_selected_branch
        if update_branch_id is not None:
            json_payload["update_branch_id"] = update_branch_id
        if steam_game_server_login_token is not None:
            json_payload["steam_game_server_login_token"] = steam_game_server_login_token
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/mutate",
            scopes=(required_app_mutation_scope(action),),
            user=user,
            method="POST",
            json_payload=json_payload,
            timeout=timeout_seconds,
        )
        return NodeAppMutationResult.from_mapping(payload)

    async def _remote_minecraft_recipe_mutation_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        action: NodeMinecraftRecipeMutationAction,
        mutation_index: int | None,
        mutation: MinecraftRecipeMutation | None,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeMinecraftRecipeMutationResult:
        json_payload: dict[str, object] = {"action": action.value}
        if mutation_index is not None:
            json_payload["mutation_index"] = mutation_index
        if mutation is not None:
            json_payload["mutation"] = mutation.to_mapping()
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/minecraft/recipes/mutations",
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
            method="POST",
            json_payload=json_payload,
            timeout=timeout_seconds,
        )
        return NodeMinecraftRecipeMutationResult.from_mapping(payload)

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
            self._invalidate_mod_update_cache(model=model, mod_id=resolved_entry.id)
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
            self._invalidate_mod_update_cache(model=model, mod_id=resolved_entry.id)
            return result
        self._require_local_entry_action(entry=resolved_entry, action=ModAction(action.value))
        if self._is_builtin_mod(resolved_entry):
            raise PermissionError("Built-in mods cannot be changed from mod web.")
        required_level = required_mod_mutation_level(action, is_protected=self._is_protected_mod(resolved_entry))
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required for this mod action.")
        node = self._remote_node_link(model.node_name)
        result = await self._remote_mod_mutation_async(node, model.app_name, resolved_entry.name, action, user)
        self._invalidate_mod_update_cache(model=model, mod_id=resolved_entry.id)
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

    async def _check_mod_update(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        user: ModWebUser,
        version: str | None = None,
    ) -> NodeModUpdateCheckResult:
        self._require_legacy_local_mod_entry(entry)
        if model.app_scope != config.AppScopes.factorio.value:
            raise ValueError(f"{model.app_friendly} does not support mod update checks yet.")
        if not self._user_has_level(user, Power_Level.user):
            raise PermissionError("User access is required to check mod updates.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=(
                f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/check-update"
                f"{'?' + urlencode({'version': version}) if version is not None else ''}"
            ),
            scopes=(NodeApiScope.MODS_READ,),
            user=user,
        )
        result = NodeModUpdateCheckResult.from_mapping(payload)
        if version is None:
            self._cache_mod_update_result(model=model, entry=entry, result=result)
        return result

    async def _check_all_mod_updates(
        self,
        *,
        model: ModWebPageModel,
        entries: tuple[NodeModEntry, ...],
        user: ModWebUser,
        on_checking: Callable[[NodeModEntry], None] | None = None,
    ) -> _ModWebModUpdateBatchResult:
        update_mod_ids: set[str] = set()
        failed_mod_ids: list[str] = []
        update_entries = tuple(entry for entry in entries if entry.source is ModSourceKind.LOCAL)
        for entry in update_entries:
            if on_checking is not None:
                on_checking(entry)
            try:
                result = await self._check_mod_update(model=model, entry=entry, user=user)
            except Exception as xcp:
                log.warning(
                    "Bulk mod update check failed: node=%s app=%s mod=%s error=%s",
                    model.node_name,
                    model.app_name,
                    entry.name,
                    xcp,
                )
                failed_mod_ids.append(entry.id)
                continue
            if result.status is NodeModUpdateStatus.UPDATE_AVAILABLE:
                update_mod_ids.add(entry.id)
        return _ModWebModUpdateBatchResult(
            checked_mod_count=len(update_entries),
            update_mod_ids=frozenset(update_mod_ids),
            failed_mod_ids=tuple(failed_mod_ids),
        )

    async def _mod_versions(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        user: ModWebUser,
    ) -> NodeModPortalVersionList:
        self._require_legacy_local_mod_entry(entry)
        if model.app_scope != config.AppScopes.factorio.value:
            raise ValueError(f"{model.app_friendly} does not support mod version discovery yet.")
        if not self._user_has_level(user, Power_Level.user):
            raise PermissionError("User access is required to inspect mod versions.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/versions",
            scopes=(NodeApiScope.MODS_READ,),
            user=user,
        )
        return NodeModPortalVersionList.from_mapping(payload)

    async def _update_mod(
        self,
        *,
        model: ModWebPageModel,
        entry: NodeModEntry,
        user: ModWebUser,
        version: str | None = None,
    ) -> NodeModUploadBatchResult:
        self._require_legacy_local_mod_entry(entry)
        if model.app_scope != config.AppScopes.factorio.value:
            raise ValueError(f"{model.app_friendly} does not support mod updates yet.")
        if entry.placement is not ModPlacement.SERVER_ENABLED:
            raise ValueError(f"Only enabled mods can be updated: {entry.friendly}.")
        if not self._user_has_level(user, Power_Level.user):
            raise PermissionError("User access is required to update mods.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=f"/apps/{quote(model.app_name, safe='')}/mods/{quote(entry.name, safe='')}/update",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={"version": version},
        )
        result = NodeModUploadBatchResult.from_mapping(payload)
        self._invalidate_mod_update_cache(model=model, mod_id=entry.id)
        return result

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
        self._invalidate_mod_update_cache(model=model, mod_id=entry.id)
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
    ) -> NodeOperationView:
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
        return NodeOperationView.from_mapping(payload)

    async def _bulk_mod_metadata_discovery_result(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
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
                f"{quote(operation_id, safe='')}/result"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        return BulkLauncherMetadataDiscovery.model_validate(payload)

    async def _start_bulk_mod_metadata_apply(
        self,
        *,
        model: ModWebPageModel,
        discovery_operation_id: str,
        mod_names: tuple[str, ...],
        apply_suggested_type_mod_names: tuple[str, ...] = (),
        user: ModWebUser,
    ) -> NodeOperationView:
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
                "discovery_operation_id": discovery_operation_id,
                "mod_names": list(mod_names),
                "apply_suggested_type_mod_names": list(apply_suggested_type_mod_names),
            },
        )
        return NodeOperationView.from_mapping(payload)

    async def _bulk_mod_metadata_apply_result(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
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
                f"{quote(operation_id, safe='')}/result"
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        return NodeBulkLauncherMetadataApplyResult.model_validate(payload)

    async def _node_operation(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
        kind: NodeOperationKind,
        user: ModWebUser,
    ) -> NodeOperationView:
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=_operation_path(
                operation_id=operation_id,
                kind=kind,
                app_name=model.app_name,
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        return NodeOperationView.from_mapping(payload)

    async def _node_operations(
        self,
        *,
        model: ModWebPageModel,
        kind: NodeOperationKind,
        user: ModWebUser,
    ) -> tuple[NodeOperationView, ...]:
        """List app-scoped operations of one type without their retained logs."""

        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=_operations_path(kind=kind, app_name=model.app_name),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
        )
        raw_operations = payload.get("operations")
        if not isinstance(raw_operations, list):
            raise ValueError("Node operation list is invalid.")
        views: list[NodeOperationView] = []
        for raw_operation in cast(list[object], raw_operations):
            if not isinstance(raw_operation, Mapping):
                raise ValueError("Node operation list contains an invalid record.")
            views.append(
                NodeOperationView.from_mapping(cast(Mapping[str, object], raw_operation))
            )
        return tuple(views)

    async def _cancel_node_operation(
        self,
        *,
        model: ModWebPageModel,
        operation_id: str,
        kind: NodeOperationKind,
        user: ModWebUser,
    ) -> NodeOperationView:
        required_level = required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required to cancel mod metadata.")
        payload = await self._remote_json_async(
            node=self._remote_node_link(model.node_name),
            app_name=model.app_name,
            path=_operation_path(
                operation_id=operation_id,
                kind=kind,
                app_name=model.app_name,
                cancellation=True,
            ),
            scopes=(NodeApiScope.MODS_WRITE,),
            user=user,
            method="POST",
            json_payload={},
        )
        return NodeOperationView.from_mapping(payload)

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
        action: NodeAppMutationAction,
        user: ModWebUser,
        friendly_name: str | None = None,
        title_font_preset: str | None = None,
        notes: str | None = None,
        lifecycle_notice_started: bool | None = None,
        lifecycle_notice_stopped: bool | None = None,
        lifecycle_notice_crashed: bool | None = None,
        relay_notice_player_session: bool | None = None,
        relay_notice_player_death: bool | None = None,
        relay_notice_progress: bool | None = None,
        relay_advancements_enabled: bool | None = None,
        factorio_chat_relay_use_shout: bool | None = None,
        rcon_requires_online_players: bool | None = None,
        disabled_activity_provider_ids: tuple[str, ...] | None = None,
        running_cpu_points: int | None = None,
        running_ram_points: int | None = None,
        startup_cpu_points: int | None = None,
        startup_ram_points: int | None = None,
        steam_update_enabled: bool | None = None,
        steam_update_selected_branch: str | None = None,
        update_branch_id: str | None = None,
        steam_game_server_login_token: str | None = None,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult:
        required_level: Power_Level = required_app_mutation_level(action)
        if not self._user_has_level(user, required_level):
            raise PermissionError(f"{required_level.name.title()} access is required for this app action.")
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        return await self._remote_app_mutation_async(
            node=node,
            app_name=model.app_name,
            action=action,
            user=user,
            friendly_name=friendly_name,
            title_font_preset=title_font_preset,
            notes=notes,
            lifecycle_notice_started=lifecycle_notice_started,
            lifecycle_notice_stopped=lifecycle_notice_stopped,
            lifecycle_notice_crashed=lifecycle_notice_crashed,
            relay_notice_player_session=relay_notice_player_session,
            relay_notice_player_death=relay_notice_player_death,
            relay_notice_progress=relay_notice_progress,
            relay_advancements_enabled=relay_advancements_enabled,
            factorio_chat_relay_use_shout=factorio_chat_relay_use_shout,
            rcon_requires_online_players=rcon_requires_online_players,
            disabled_activity_provider_ids=disabled_activity_provider_ids,
            running_cpu_points=running_cpu_points,
            running_ram_points=running_ram_points,
            startup_cpu_points=startup_cpu_points,
            startup_ram_points=startup_ram_points,
            steam_update_enabled=steam_update_enabled,
            steam_update_selected_branch=steam_update_selected_branch,
            update_branch_id=update_branch_id,
            steam_game_server_login_token=steam_game_server_login_token,
            timeout_seconds=timeout_seconds,
        )

    async def _append_minecraft_recipe_mutation(
        self,
        *,
        model: ModWebBasePageModel,
        mutation: MinecraftRecipeMutation,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeMinecraftRecipeMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        return await self._remote_minecraft_recipe_mutation_async(
            node=node,
            app_name=model.app_name,
            action=NodeMinecraftRecipeMutationAction.ADD,
            mutation_index=None,
            mutation=mutation,
            user=user,
            timeout_seconds=timeout_seconds,
        )

    async def _replace_minecraft_recipe_mutation(
        self,
        *,
        model: ModWebBasePageModel,
        mutation_index: int,
        mutation: MinecraftRecipeMutation,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeMinecraftRecipeMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        return await self._remote_minecraft_recipe_mutation_async(
            node=node,
            app_name=model.app_name,
            action=NodeMinecraftRecipeMutationAction.REPLACE,
            mutation_index=mutation_index,
            mutation=mutation,
            user=user,
            timeout_seconds=timeout_seconds,
        )

    async def _delete_minecraft_recipe_mutation(
        self,
        *,
        model: ModWebBasePageModel,
        mutation_index: int,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeMinecraftRecipeMutationResult:
        self._require_user_level(user=user, required_level=Power_Level.sudo)
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        return await self._remote_minecraft_recipe_mutation_async(
            node=node,
            app_name=model.app_name,
            action=NodeMinecraftRecipeMutationAction.DELETE,
            mutation_index=mutation_index,
            mutation=None,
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
    def _app_start_stop_action(model: ModWebBasePageModel) -> NodeAppMutationAction | None:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.transition_state is not NodeAppTransitionState.NONE:
            return None
        if app_stats is not None and app_stats.running:
            return NodeAppMutationAction.STOP
        if model.app_start_blocked:
            return None
        return NodeAppMutationAction.START

    @staticmethod
    def _app_start_stop_label(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None:
            if app_stats.transition_state is NodeAppTransitionState.STARTING:
                return "Starting"
            if app_stats.transition_state is NodeAppTransitionState.STOPPING:
                return "Stopping"
        if app_stats is not None and app_stats.running:
            return "Stop"
        if model.app_start_blocked:
            return "Blocked"
        return "Start"

    @staticmethod
    def _app_start_stop_button_classes(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None:
            if app_stats.transition_state is NodeAppTransitionState.STARTING:
                return "mod-list-button state-open"
            if app_stats.transition_state is NodeAppTransitionState.STOPPING:
                return "mod-list-button danger"
        if app_stats is not None and app_stats.running:
            return "mod-list-button danger"
        if model.app_start_blocked:
            return "mod-list-button state-blocked"
        return "mod-list-button state-enabled"

    @staticmethod
    def _app_start_stop_disabled(model: ModWebBasePageModel) -> bool:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.transition_state is not NodeAppTransitionState.NONE:
            return True
        if app_stats is not None and app_stats.running:
            return False
        if model.app_start_blocked:
            return True
        return app_stats is not None and not app_stats.enabled

    @staticmethod
    def _app_kill_disabled(model: ModWebBasePageModel) -> bool:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.running:
            return False
        if app_stats is not None and app_stats.transition_state is NodeAppTransitionState.STARTING:
            return False
        return True

    @staticmethod
    def _app_action_transition_state(action: NodeAppMutationAction) -> NodeAppTransitionState:
        if action is NodeAppMutationAction.START:
            return NodeAppTransitionState.STARTING
        if action in {NodeAppMutationAction.STOP, NodeAppMutationAction.KILL}:
            return NodeAppTransitionState.STOPPING
        return NodeAppTransitionState.NONE

    @classmethod
    def _start_stop_control_state(cls, model: ModWebBasePageModel) -> _ModWebStartStopControlState:
        return _ModWebStartStopControlState(
            label=cls._app_start_stop_label(model),
            button_classes=f"{cls._app_start_stop_button_classes(model)} mod-toolbar-button",
            disabled=cls._app_start_stop_disabled(model),
            action=cls._app_start_stop_action(model),
        )

    @staticmethod
    def _kill_control_state(model: ModWebBasePageModel) -> _ModWebKillControlState:
        return _ModWebKillControlState(
            label="Kill",
            disabled=ModWebActionsMixin._app_kill_disabled(model),
        )

    @classmethod
    def _app_action_pending_label(cls, action: NodeAppMutationAction) -> str | None:
        if action is NodeAppMutationAction.START:
            return "Starting..."
        if action is NodeAppMutationAction.STOP:
            return "Stopping..."
        if action is NodeAppMutationAction.KILL:
            return "Killing..."
        if action is NodeAppMutationAction.UPDATE:
            return "Updating..."
        if action is NodeAppMutationAction.VERIFY:
            return f"{AppUpdateOperationKind.VERIFY.display_label} in progress..."
        return None

    @classmethod
    def _app_action_pending_message(cls, action: NodeAppMutationAction, app_friendly: str) -> str | None:
        if action is NodeAppMutationAction.START:
            return f"Start requested for {app_friendly}."
        if action is NodeAppMutationAction.STOP:
            return f"Stop requested for {app_friendly}."
        if action is NodeAppMutationAction.KILL:
            return f"Kill requested for {app_friendly}."
        if action is NodeAppMutationAction.UPDATE:
            return f"Update requested for {app_friendly}."
        if action is NodeAppMutationAction.VERIFY:
            return f"{AppUpdateOperationKind.VERIFY.display_label} requested for {app_friendly}."
        return None

    @staticmethod
    def _app_action_completion_message(*, pending_message: str | None, result_message: str) -> str | None:
        if result_message == pending_message:
            return None
        return result_message

    @staticmethod
    def _app_enable_disable_action(model: ModWebBasePageModel) -> NodeAppMutationAction:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.enabled:
            return NodeAppMutationAction.DISABLE
        return NodeAppMutationAction.ENABLE

    @staticmethod
    def _app_enable_disable_label(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.enabled:
            return "Disable"
        return "Enable"

    @staticmethod
    def _app_enable_disable_button_classes(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.enabled:
            return "mod-list-button state-enabled"
        return "mod-list-button state-disabled"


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
        has_update: bool = False,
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
                if has_update:
                    ui.label("Update").classes("mod-pill size update")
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
