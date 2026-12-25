"""Typed, transport-independent app reads used by the dashboard."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, cast
from urllib.parse import quote

from _async_utils import run_blocking
from apps._app import App
from apps._names import NAMES_ROUTE, NameGroupEntry, NodeNameGroups
from apps.factorio.node_api import NodeFactorioGenerationState
from apps._blueprint_models import BLUEPRINTS_ROUTE, NodeBlueprintList
from apps.sevendays.node_api import SANDBOX_OPTIONS_ROUTE, NodeSevenDaysSandboxOptionsState
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry, NodeAppRuntimeSummary
from node_api.console import NodeConsoleActionList
from apps._config_models import ConfigCatalogue, NodeFactorioModSettings
from node_api.files import NodeSaveList
from node_api.mod import NodeModList
from node_api.service import NodeApiService
from node_api.settings import NodeSettingList
from node_auth import NodeApiScope

from .json_helpers import _json_object
from .node_transport import NodeHttpError
from .types import ModWebNodeLink


class NodeAppAccess(Protocol):
    """Read one app; callers retain capability and user-level policy."""

    async def entry(self, *, properties_only: bool = False) -> NodeAppEntry: ...
    async def mods(self) -> NodeModList: ...
    async def runtime(self) -> NodeAppRuntimeSummary: ...
    async def configs(self) -> ConfigCatalogue: ...
    async def saves(self) -> NodeSaveList: ...
    async def blueprints(self) -> NodeBlueprintList: ...
    async def settings(self) -> NodeSettingList: ...
    async def console_actions(self) -> NodeConsoleActionList: ...
    async def factorio_generation(self) -> NodeFactorioGenerationState: ...
    async def factorio_mod_settings(self) -> NodeFactorioModSettings: ...
    async def names(self) -> tuple[NameGroupEntry, ...] | None: ...


class NodeJsonReader(Protocol):
    async def _remote_json_async(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
    ) -> dict[str, object]: ...


class LocalNodeAppAccess:
    def __init__(self, *, api: NodeApiService, app: App, actor_user_id: int) -> None:
        self._api = api
        self._app = app
        self._actor_user_id = actor_user_id

    async def entry(self, *, properties_only: bool = False) -> NodeAppEntry:
        if properties_only:
            return self._api.build_property_entry(self._app)
        return self._api.build_app_entry(self._app)

    async def names(self) -> tuple[NameGroupEntry, ...] | None:
        return await self._api.names.groups(self._app)

    async def mods(self) -> NodeModList:
        return await self._api.build_mod_list(self._app)

    async def runtime(self) -> NodeAppRuntimeSummary:
        return await self._api.build_app_runtime_summary(self._app)

    async def configs(self) -> ConfigCatalogue:
        return await self._api.configs.catalogue(self._app, self._actor_user_id)

    async def saves(self) -> NodeSaveList:
        return await self._api.storage.build_save_list(self._app)

    async def blueprints(self) -> NodeBlueprintList:
        return await run_blocking(
            self._api.build_blueprint_list, self._app, actor_user_id=self._actor_user_id
        )

    async def settings(self) -> NodeSettingList:
        return self._api.build_setting_list(
            app=self._app, actor_user_id=self._actor_user_id
        )

    async def console_actions(self) -> NodeConsoleActionList:
        return self._api.build_console_action_list(
            app=self._app, actor_user_id=self._actor_user_id
        )

    async def factorio_generation(self) -> NodeFactorioGenerationState:
        return self._api.factorio_generation_state(app=self._app)

    async def factorio_mod_settings(self) -> NodeFactorioModSettings:
        return self._api.factorio_mod_settings_state(app=self._app)


class HttpNodeAppAccess:
    def __init__(
        self,
        *,
        reader: NodeJsonReader,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> None:
        self._reader = reader
        self._node = node
        self._app_name = app_name
        self._user = user
        self._app_path = f"/apps/{quote(app_name, safe='')}"

    async def _read(self, suffix: str, scope: NodeApiScope) -> dict[str, object]:
        return await self._reader._remote_json_async(
            node=self._node,
            app_name=self._app_name,
            path=f"{self._app_path}{suffix}",
            scopes=(scope,),
            user=self._user,
        )

    async def entry(self, *, properties_only: bool = False) -> NodeAppEntry:
        try:
            payload = await self._read("?properties_only=true" if properties_only else "", NodeApiScope.APPS_READ)
        except NodeHttpError as error:
            if error.status_code != 404:
                raise
            # Older nodes expose only the app list, with the same entry schema.
            payload = await self._reader._remote_json_async(
                node=self._node,
                app_name=None,
                path="/apps",
                scopes=(NodeApiScope.APPS_READ,),
                user=self._user,
            )
            for entry in node_app_entries(payload):
                if entry.name.casefold() == self._app_name.casefold():
                    return entry
            # A confirmed missing app is terminal for clients that reconnect on 5xx.
            raise NodeHttpError(
                url=error.url, status_code=404, detail=f"Unknown app: {self._app_name}"
            ) from error
        return NodeAppEntry.from_mapping(payload)

    async def sandbox(self) -> NodeSevenDaysSandboxOptionsState:
        return NodeSevenDaysSandboxOptionsState.model_validate(
            await self._read(SANDBOX_OPTIONS_ROUTE, NodeApiScope.MODS_READ)
        )

    async def mods(self) -> NodeModList:
        return NodeModList.from_mapping(
            await self._read("/mods", NodeApiScope.MODS_READ)
        )

    async def names(self) -> tuple[NameGroupEntry, ...] | None:
        return NodeNameGroups.model_validate(await self._read(NAMES_ROUTE, NodeApiScope.CONFIGS_READ)).groups

    async def runtime(self) -> NodeAppRuntimeSummary:
        return NodeAppRuntimeSummary.from_mapping(
            await self._read("/runtime", NodeApiScope.MODS_READ)
        )

    async def configs(self) -> ConfigCatalogue:
        return ConfigCatalogue.model_validate(
            await self._read("/configs/catalogue", NodeApiScope.CONFIGS_READ)
        )

    async def saves(self) -> NodeSaveList:
        return NodeSaveList.from_mapping(
            await self._read("/saves", NodeApiScope.SAVES_READ)
        )

    async def blueprints(self) -> NodeBlueprintList:
        return NodeBlueprintList.model_validate(
            await self._read(BLUEPRINTS_ROUTE, NodeApiScope.BLUEPRINTS_READ)
        )

    async def settings(self) -> NodeSettingList:
        return NodeSettingList.from_mapping(
            await self._read("/settings", NodeApiScope.SETTINGS_READ)
        )

    async def console_actions(self) -> NodeConsoleActionList:
        return NodeConsoleActionList.from_mapping(
            await self._read("/console-actions", NodeApiScope.APP_CONTROL)
        )

    async def factorio_generation(self) -> NodeFactorioGenerationState:
        return NodeFactorioGenerationState.model_validate(
            await self._read("/factorio/generation", NodeApiScope.CONFIGS_READ)
        )

    async def factorio_mod_settings(self) -> NodeFactorioModSettings:
        return NodeFactorioModSettings.model_validate(
            await self._read("/factorio/mod-settings", NodeApiScope.CONFIGS_READ)
        )


def node_app_entries(payload: Mapping[str, object]) -> tuple[NodeAppEntry, ...]:
    raw_apps = payload.get("apps")
    if not isinstance(raw_apps, list):
        raise RuntimeError("Remote node apps response did not include an apps list.")
    entries = (
        NodeAppEntry.from_mapping(
            _json_object(raw, context="Remote node apps response entry")
        )
        for raw in cast(list[object], raw_apps)
    )
    return tuple(sorted(entries, key=lambda app: app.friendly.casefold()))
