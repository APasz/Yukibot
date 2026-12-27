from __future__ import annotations

from urllib.parse import quote

import config
from _security import Power_Level
from mod_web_auth import ModWebUser
from node_api.app_installer import NodeAppInstallerSettingsMutationResult, NodeAppInstallerSettingsState
from node_api.app_state import NodeAppMutationRequest, NodeAppMutationResult, required_app_mutation_scope
from node_api.node import (
    NodeCapacityMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
)
from node_api.system import (
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemActionResult,
    NodeSystemCapabilities,
)
from node_auth import NodeApiScope
from restart_targets import RestartTarget

from .constants import _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink


class ModWebActionsMixin(ModWebServiceSupport):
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
