from __future__ import annotations

import asyncio
import json
import struct
import unittest
import zipfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from typing import Any, cast, get_type_hints
from unittest.mock import AsyncMock, Mock, call, patch
from urllib.parse import urlsplit

import hikari
import requests
from fastapi import FastAPI, HTTPException, Request, UploadFile, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute, APIWebSocketRoute
from httpx import ASGITransport, AsyncClient, Response
from modmux.models import Provider
from pydantic import ValidationError

import authority_service
import identity
import config
import node_api.service as node_api
from _async_utils import run_blocking
from _manager import App_Manager, AppStartBlocker, AppStartBlockerKind
from _mod_ops import ArchiveDataEntry, ArchiveEntry, ClientPackSelection, WritableArchiveEntry, client_pack_content_hash
from _security import Access_Control, Power_Level
from apps._app import (
    App,
    AppActivityProvider,
    AppActivityProviderMetadata,
    AppRuntimeFault,
    AppRuntimeFaultCode,
    AppRuntimeFaultKind,
    AppVersionSource,
    ChatRelaySupport,
)
from apps._config import (
    CLIENT_PACK_CHANGELOG_MAX_LENGTH,
    App_Config,
    AppInstallProfile,
    AppResourcePointProfile,
    AppTitleFont,
    AppVersion,
    BulkLauncherMetadataDiscovery,
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    ClientPackModSnapshot,
    ClientPackNameChange,
    ClientPackPolicy,
    ClientPackRelease,
    CurseForgeModMetadata,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    LauncherProviderUrls,
    Mod_Config,
    ModClassificationOverride,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageDiscovery,
    ModPageLink,
    ModPlacement,
    ModPlatformMetadata,
    ModrinthModMetadata,
    ModType,
    SteamUpdateConfig,
)
from apps._config_files import (
    AppConfigFile,
    AppConfigFileContent,
    AppConfigFileKind,
    AppConfigFileRoot,
)
from apps import _console_hints as console_hints
from apps._console import (
    ConsoleAction,
    ConsoleActionParameter,
    ConsoleActionResult,
    ConsoleResponseSource,
)
from apps._logs import LOG_PREVIEW_BYTES
from apps._mod import Mod
from apps._name_files import load_name_groups
from apps._names import NameGroup
from apps._mod_catalog import (
    LocalModSource,
    ModAction,
    ModCatalog,
    ModReference,
    ModSourceKind,
    ModSourceStatus,
)
from apps._node_api import NodeModUploadSource
from apps._save_files import (
    AppSaveEntry,
    AppSaveEntryKind,
    AppSaveRoot,
    AppSaveRootMode,
)
from apps._settings import (
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    ForcedSettingState,
    IntSettingSpec,
    Setting,
    Settings_Manager,
    SettingStateForceRule,
    StringSettingSpec,
)
from apps._steam import SteamGameServerLoginTokenStatus
from apps._updater import (
    AppUpdateBranchState,
    AppUpdateInfo,
    AppUpdateOperationKind,
    AppUpdateOperationResult,
    AppUpdateProviderKind,
    AppUpdateState,
    AppUpdateStatus,
    Update_Manager,
)
from apps.factorio import (
    Factorio,
    FactorioModPortalCandidate,
    FactorioModPortalDownload,
    FactorioModPortalReleaseOption,
    FactorioModPortalResolution,
)
from apps.factorio.node_api import (
    NodeFactorioModSettings,
    NodeModPortalInstallRequest,
    NodeModPortalResolveResult,
    NodeModPortalVersionEntry,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUpdateDependency,
    NodeModUpdateDependencyAction,
    NodeModUpdateRequest,
    NodeModUpdateStatus,
)
from apps.gmod import Gmod
from apps.gmod.workshop import GmodWorkshopSource
from apps.minecraft import (
    Minecraft,
    Minecraft_Setting_Group,
    MinecraftItemRegistrySnapshot,
    MinecraftRecipeBook,
    MinecraftRecipeIngredient,
    MinecraftRecipeItemStack,
    MinecraftShapelessRecipe,
)
from apps.minecraft.node_api import (
    NodeMinecraftRecipeMutationAction,
    NodeMinecraftRecipeMutationRequest,
    NodeMinecraftRecipeMutationResult,
)
from apps.minecraft.pack_export import MinecraftPackExportError, PackFormat, PackPurpose
from apps.satisfactory import (
    Satisfactory,
    SatisfactoryBlueprintOwnershipStore,
    SatisfactoryServerState,
)
from apps.satisfactory.node_api import NodeBlueprintList, NodeBlueprintMutationResult
from apps.sevendays import (
    Players as SevenDaysPlayers,
)
from apps.sevendays import (
    SevenDays,
    SevenDaysSandboxOption,
    SevenDaysSandboxOptionsSnapshot,
)
from apps.sevendays.node_api import NodeSevenDaysSandboxOptionsState
from chat_hub import (
    ChatAuthor,
    ChatAuthorKind,
    ChatEndpoint,
    ChatEndpointId,
    ChatEvent,
    ChatHub,
)
from deployment_metadata import DeploymentMetadata
from maintenance import MaintenanceService
from map_annotations import MapAnnotationDraft
from node_api.app_installer import (
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppInstallScopeOption,
)
from node_api.app_state import (
    NodeAppActionRequest,
    NodeAppBranchRequest,
    NodeAppDetailsRequest,
    NodeAppRenameRequest,
    NodeAppTokenRequest,
    NodeAppActivityProviderEntry,
    NodeAppEntry,
    NodeAppMutationAction,
    NODE_APP_MUTATION_ADAPTER,
    NodeAppMutationResult,
    NodeAppResourcePointSummary,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTransitionState,
    NodeStateStreamEvent,
    NodeStateTopic,
    required_app_mutation_level,
    required_app_mutation_scope,
)
from node_api.chat import (
    NodeChatInjectionRequest,
    NodeChatRoomSnapshot,
    NodeChatStreamEvent,
    NodeChatStreamEventKind,
    NodeWebChatRequest,
)
from node_api.client_pack import NodeClientPackService
from node_api.names import NodeNameGroupUpdate
from node_api.console import (
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleStdoutSnapshot,
    NodeConsoleStdoutStreamEvent,
    NodeConsoleStdoutStreamEventKind,
)
from node_api.files import (
    NodeConfigContent,
    NodeConfigList,
    NodeSaveBatchMutationResult,
    NodeSaveList,
    NodeSaveMutationResult,
)
from node_api.mod import (
    NodeBulkLauncherMetadataApplyRequest,
    NodeBulkLauncherMetadataApplyResult,
    NodeBulkLauncherMetadataRequest,
    NodeClientPackConfigUpdateRequest,
    NodeClientPackModConfigUpdate,
    NodeClientPackPublishRequest,
    NodeDownloadRequest,
    NodeGmodWorkshopAutoUpdateRequest,
    NodeGmodWorkshopClientContentAddRequest,
    NodeGmodWorkshopClientContentUpdateRequest,
    NodeGmodWorkshopClientRequirementUpdateRequest,
    NodeGmodWorkshopSourceState,
    NodeModEntry,
    NodeModList,
    NodeModMetadataFetchRequest,
    NodeModMetadataResolveRequest,
    NodeModMutationAction,
    NodeModMutationResult,
    NodeModPageResolveRequest,
    NodeModPropertiesUpdateRequest,
    NodeModSourceStatus,
    NodeModSummary,
    NodeModUploadBatchResult,
    NodeModUploadResult,
    required_mod_mutation_level,
)
from node_api.mod_service import NodeModService
from node_api.node import (
    NodeCapacityMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeDiskEntry,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
)
from node_api.operations import NodeOperationKind, NodeOperationRecord, NodeOperationState
from node_api.realtime_service import NodeRealtimeService
from node_api.relay import NodeRelayTTSRequest, RemoteRelayTTSForwarder
from node_api.request_auth import NodeRequestAuth, NodeRequestContext
from node_api.route_contracts import DiscordHealthComponentState, DiscordHealthSnapshot, DiscordServiceState
from node_api.http import NodeApiHttpService
from node_api.service import NodeApiService
from node_api.settings import NodeSettingEntry, NodeSettingForcedState, NodeSettingList
from node_api.storage_routes import FACTORIO_MOD_SETTINGS_ACCESS_LEVEL
from node_api.system import (
    NodeRestartRecord,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemCapabilities,
    NodeSystemDiskSummary,
    NodeSystemHistory,
    NodeSystemSample,
    NodeSystemSummary,
)
from node_auth import NodeAccessGrant, NodeApiScope, verify_node_token
from restart_state import RestartKind, RestartRecord
from restart_targets import RestartTarget


async def _asgi_request(
    app: FastAPI,
    *,
    method: str,
    path: str,
    headers: dict[str, str],
    json_payload: object | None = None,
) -> Response:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        if json_payload is None:
            return await client.request(method, path, headers=headers)
        return await client.request(method, path, headers=headers, json=json_payload)


class _DummyApp(App[Any]):
    async def start(self) -> bool:
        return True

    async def stop(self) -> bool:
        return True


class _RelayApp(_DummyApp):
    _relay_enabled = False

    @property
    def relay_advancements_enabled(self) -> bool:
        return self._relay_enabled

    @property
    def relay_advancement_term(self) -> str:
        return "Advancement"

    def apply_relay_advancements_enabled(self, enabled: bool) -> None:
        self._relay_enabled = enabled


class _DayCounter(AppActivityProvider[_DummyApp]):
    metadata = AppActivityProviderMetadata(provider_id="day", label="Day Counter")

    async def get(self) -> str:
        return "D2"


class _SteamGameServerLoginTokenApp(_DummyApp):
    _steam_game_server_login_token: str | None = None

    @property
    def steam_game_server_login_token_status(self) -> SteamGameServerLoginTokenStatus | None:
        return SteamGameServerLoginTokenStatus(
            game_app_id=440,
            configured=self._steam_game_server_login_token is not None,
        )

    def _set_steam_game_server_login_token(self, token: str | None) -> None:
        self._steam_game_server_login_token = token


class _LeakySteamGameServerLoginTokenApp(_SteamGameServerLoginTokenApp):
    def _set_steam_game_server_login_token(self, token: str | None) -> None:
        raise ValueError(f"Unable to persist {token}")


class _ConsoleActionApp(_DummyApp):
    _console_actions: tuple[ConsoleAction, ...] = ()

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        return self.available_console_actions(self._console_actions)


class _TestMod(Mod):
    async def install(self, src: Path, atomic: bool = True) -> None:
        del src, atomic


@dataclass(frozen=True, slots=True)
class _ServersDatEntry:
    name: str
    ip: str


def _read_nbt_string(content: bytes, offset: int) -> tuple[str, int]:
    length = struct.unpack_from(">H", content, offset)[0]
    offset += 2
    value = content[offset : offset + length].decode("utf-8")
    return value, offset + length


def _parse_servers_dat(content: bytes) -> tuple[_ServersDatEntry, ...]:
    offset = 0
    if content[offset] != 0x0A:
        raise AssertionError("servers.dat root tag must be a compound")
    offset += 1
    root_name, offset = _read_nbt_string(content, offset)
    if root_name:
        raise AssertionError("servers.dat root compound name must be empty")
    if content[offset] != 0x09:
        raise AssertionError("servers.dat must contain a servers list tag")
    offset += 1
    list_name, offset = _read_nbt_string(content, offset)
    if list_name != "servers":
        raise AssertionError(f"servers.dat list name was {list_name!r}, expected 'servers'")
    list_type = content[offset]
    offset += 1
    if list_type != 0x0A:
        raise AssertionError("servers.dat servers list must contain compounds")
    entry_count = struct.unpack_from(">i", content, offset)[0]
    offset += 4
    entries: list[_ServersDatEntry] = []
    for _ in range(entry_count):
        name: str | None = None
        ip: str | None = None
        while True:
            tag_type = content[offset]
            offset += 1
            if tag_type == 0x00:
                break
            tag_name, offset = _read_nbt_string(content, offset)
            if tag_type == 0x08:
                value, offset = _read_nbt_string(content, offset)
                if tag_name == "name":
                    name = value
                elif tag_name == "ip":
                    ip = value
                continue
            if tag_type == 0x01:
                offset += 1
                continue
            raise AssertionError(f"servers.dat contained unsupported tag type {tag_type} for {tag_name!r}")
        if name is None or ip is None:
            raise AssertionError("servers.dat entry must contain name and ip")
        entries.append(_ServersDatEntry(name=name, ip=ip))
    if content[offset] != 0x00:
        raise AssertionError("servers.dat root compound must end after the servers list")
    offset += 1
    if offset != len(content):
        raise AssertionError("servers.dat contained trailing bytes")
    return tuple(entries)


class _DummyReceiver:
    async def send(self, payload: object) -> None:
        del payload


@dataclass(slots=True)
class _NodeGmodWorkshopSettings:
    workshop_collection_id: str | None
    client_content_workshop_ids: tuple[str, ...]
    workshop_auto_update: bool


class _DummySettingsApp(App_Settings):
    def __init__(self, pointer: Path, options: list[Setting[Any]]) -> None:
        self.saved = False
        self.loaded = False
        super().__init__(pointer, options)

    def _load(self) -> None:
        self.loaded = True
        for setting in self.options:
            if isinstance(setting.value, hikari.UndefinedType):
                setting.value = setting.default

    def save(self) -> None:
        self.saved = True


def _build_app(
    mod_manager: object, *, running: bool = False, app_type: type[_DummyApp] = _DummyApp,
) -> _DummyApp:
    if isinstance(mod_manager, Mock):
        if isinstance(mod_manager.list_mods.return_value, Mock):
            mod_manager.list_mods.return_value = ()
        if isinstance(mod_manager.mod_cls, Mock):
            mod_manager.mod_cls = _TestMod
    app = object.__new__(app_type)
    app.name = "minecraft_alpha"
    app.friendly = "Minecraft Alpha"
    app.scope = "minecraft"
    app.directory = Path(".")
    app.mods = cast(Any, mod_manager)
    app.mod_catalog = ModCatalog((LocalModSource(cast(Any, mod_manager)),))
    app.settings = None
    app.runtime_fault = None
    app.cfg = App_Config(
        name=app.name,
        instance_key="alpha",
        friendly_name=app.friendly,
        directory=Path("."),
        apps_dir=Path("."),
        scope=app.scope,
    )
    app.check_running = Mock(return_value=running)  # type: ignore[method-assign]
    return app


def _build_console_action_app(
    *,
    actions: tuple[ConsoleAction, ...],
    running: bool = False,
) -> _ConsoleActionApp:
    app = object.__new__(_ConsoleActionApp)
    app.name = "minecraft_alpha"
    app.friendly = "Minecraft Alpha"
    app.scope = "minecraft"
    app.directory = Path(".")
    app.mods = None
    app.settings = None
    app.runtime_fault = None
    app.cfg = App_Config(
        name=app.name,
        instance_key="alpha",
        friendly_name=app.friendly,
        directory=Path("."),
        apps_dir=Path("."),
        scope=app.scope,
    )
    app.check_running = Mock(return_value=running)  # type: ignore[method-assign]
    app._console_actions = actions
    app.chat_relay_outbound = False
    app.am_receiver = None
    app.manage_embed_color = 0x22C55E
    app.updater = None
    app.process = None
    app.config_file_read_level_override = None
    app.config_file_write_level_override = None
    app.save_file_write_level_override = None
    return app


def _build_factorio_app(directory: Path) -> Factorio:
    app = object.__new__(Factorio)
    app.name = "factorio_lab"
    app.friendly = "Factorio Lab"
    app.scope = "factorio"
    app.directory = directory
    return app


def _build_blueprint_app(temp_path: Path) -> Satisfactory:
    app = object.__new__(Satisfactory)
    app.name = "satisfactory_alpha"
    app.friendly = "Satisfactory Alpha"
    app.dir_log = temp_path / "app-log"
    app.dir_log.mkdir(parents=True, exist_ok=True)
    cast(Any, app)._blueprint_root_override = temp_path / "blueprints"
    cast(Any, app)._blueprint_ownership_store = SatisfactoryBlueprintOwnershipStore(
        app.dir_log / "satisfactory-blueprints.json"
    )
    return app


def _attach_settings(app: _DummyApp, settings_app: App_Settings) -> None:
    app.settings = Settings_Manager(app.cfg, settings_app)


def _string_setting(
    label: str,
    key: str,
    *,
    value: str,
    choice_spec: ChoiceSpec | None,
    power_level: Power_Level,
    is_sensitive: bool = False,
    do_hide: Power_Level | None = None,
    paragraph: bool = False,
) -> Setting[str]:
    spec = StringSettingSpec(choice_spec, allow_blank=True, is_sensitive=is_sensitive, do_hide=do_hide)
    setting = Setting(
        spec,
        label,
        key,
        [],
        default=spec.parse_input(value),
        power_level=power_level,
        paragraph=paragraph,
    )
    setting.update(value)
    return setting


def _bool_setting(
    label: str,
    key: str,
    *,
    value: str,
    choice_spec: ChoiceSpec | None,
    power_level: Power_Level,
    do_hide: Power_Level | None = None,
) -> Setting[bool]:
    spec = BoolSettingSpec(choice_spec, do_hide=do_hide)
    setting = Setting(
        spec,
        label,
        key,
        [],
        default=spec.parse_input(value),
        power_level=power_level,
    )
    setting.update(value)
    return setting


def _int_setting(
    label: str,
    key: str,
    *,
    value: str,
    choice_spec: ChoiceSpec | None,
    power_level: Power_Level,
    do_hide: Power_Level | None = None,
) -> Setting[int]:
    spec = IntSettingSpec(choice_spec, do_hide=do_hide)
    setting = Setting(
        spec,
        label,
        key,
        [],
        default=spec.parse_input(value),
        power_level=power_level,
    )
    setting.update(value)
    return setting


def _setting(
    value_type: type[str] | type[bool] | type[int],
    label: str,
    key: str,
    *,
    value: str,
    choice_spec: ChoiceSpec | None = None,
    power_level: Power_Level = Power_Level.guest,
    is_sensitive: bool = False,
    do_hide: Power_Level | None = None,
) -> Setting[Any]:
    if value_type is str:
        return _string_setting(
            label,
            key,
            value=value,
            choice_spec=choice_spec,
            power_level=power_level,
            is_sensitive=is_sensitive,
            do_hide=do_hide,
        )
    if value_type is bool:
        return _bool_setting(
            label,
            key,
            value=value,
            choice_spec=choice_spec,
            power_level=power_level,
            do_hide=do_hide,
        )
    if value_type is int:
        return _int_setting(
            label,
            key,
            value=value,
            choice_spec=choice_spec,
            power_level=power_level,
            do_hide=do_hide,
        )
    raise TypeError(f"Unsupported test setting value type: {value_type!r}")


class NodeApiTests(unittest.TestCase):
    @staticmethod
    def _request() -> Request:
        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/api/node/apps",
                "headers": [],
                "query_string": b"",
                "scheme": "http",
                "server": ("testserver", 80),
                "client": ("testclient", 50000),
            }
        )

    def test_node_api_fails_closed_when_authentication_is_not_configured(self) -> None:
        server = replace(config.MOD_WEB_SERVER, token_secret=None)
        with (
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(config, "INDEV", False),
            patch.object(config, "ALLOW_UNAUTH_NODE_API", False),
            self.assertRaisesRegex(
                HTTPException,
                "Node API authentication is not configured",
            ) as raised,
        ):
            NodeApiService().request_auth.require_access(
                self._request(),
                None,
                app_name=None,
                scopes=(NodeApiScope.APPS_READ,),
            )

        self.assertEqual(raised.exception.status_code, 403)

    def test_node_api_allows_unauthenticated_access_in_development(self) -> None:
        server = replace(config.MOD_WEB_SERVER, token_secret=None)
        with (
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(config, "INDEV", True),
            patch.object(config, "ALLOW_UNAUTH_NODE_API", False),
        ):
            context = NodeApiService().request_auth.require_access(
                self._request(),
                None,
                app_name=None,
                scopes=(NodeApiScope.APPS_READ,),
            )

        self.assertIsNone(context.grant)

    def test_node_api_allows_explicit_unauthenticated_access(self) -> None:
        server = replace(config.MOD_WEB_SERVER, token_secret=None)
        with (
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(config, "INDEV", False),
            patch.object(config, "ALLOW_UNAUTH_NODE_API", True),
        ):
            context = NodeApiService().request_auth.require_access(
                self._request(),
                None,
                app_name=None,
                scopes=(NodeApiScope.APPS_READ,),
            )

        self.assertIsNone(context.grant)

    def test_request_token_ignores_query_parameter_value(self) -> None:
        self.assertEqual(NodeRequestAuth._request_token(self._request(), "query-token"), "")

    def test_app_color_hex_formats_embed_color(self) -> None:
        self.assertEqual(NodeApiService.app_color_hex(0x22C55E), "#22C55E")
        self.assertIsNone(NodeApiService.app_color_hex(None))

    def test_app_mutation_start_requires_user_scope_and_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.START),
            NodeApiScope.APP_CONTROL,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.START), Power_Level.user)

    def test_app_mutation_enable_requires_manage_scope_and_sudo_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.ENABLE),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.ENABLE), Power_Level.sudo)

    def test_app_mutation_kill_requires_manage_scope_and_sudo_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.KILL),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.KILL), Power_Level.sudo)

    def test_app_mutation_delete_requires_manage_scope_and_root_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.DELETE),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.DELETE), Power_Level.root)

    def test_app_mutation_rename_requires_manage_scope_and_sudo_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.RENAME),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.RENAME), Power_Level.sudo)

    def test_app_mutation_update_details_requires_manage_scope_and_sudo_level(
        self,
    ) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.UPDATE_DETAILS),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(
            required_app_mutation_level(NodeAppMutationAction.UPDATE_DETAILS),
            Power_Level.sudo,
        )

    def test_app_mutation_update_requires_manage_scope_and_sudo_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.UPDATE),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.UPDATE), Power_Level.sudo)

    def test_app_mutation_verify_requires_manage_scope_and_sudo_level(self) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.VERIFY),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(required_app_mutation_level(NodeAppMutationAction.VERIFY), Power_Level.sudo)

    def test_app_mutation_branch_select_requires_manage_scope_and_sudo_level(
        self,
    ) -> None:
        self.assertEqual(
            required_app_mutation_scope(NodeAppMutationAction.SELECT_UPDATE_BRANCH),
            NodeApiScope.APP_MANAGE,
        )
        self.assertEqual(
            required_app_mutation_level(NodeAppMutationAction.SELECT_UPDATE_BRANCH),
            Power_Level.sudo,
        )

    def test_app_mutation_steam_game_server_login_token_requires_manage_scope_and_root_level(
        self,
    ) -> None:
        for action in (
            NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN,
            NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN,
        ):
            self.assertEqual(required_app_mutation_scope(action), NodeApiScope.APP_MANAGE)
            self.assertEqual(required_app_mutation_level(action), Power_Level.root)

    def test_app_mutation_request_keeps_steam_game_server_login_token_write_only(self) -> None:
        request = NODE_APP_MUTATION_ADAPTER.validate_python(
            {
                "action": NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN.value,
                "steam_game_server_login_token": "  token-value  ",
            }
        )

        assert isinstance(request, NodeAppTokenRequest)
        self.assertEqual(request.steam_game_server_login_token, "token-value")
        self.assertNotIn("token-value", repr(request))
        self.assertNotIn("steam_game_server_login_token", request.model_dump())
        self.assertNotIn("token-value", request.model_dump_json())
        with self.assertRaisesRegex(ValueError, "token-set"):
            NODE_APP_MUTATION_ADAPTER.validate_python(
                {"action": NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN.value}
            )
        with self.assertRaisesRegex(ValueError, "must not include"):
            NODE_APP_MUTATION_ADAPTER.validate_python(
                {
                    "action": NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN.value,
                    "steam_game_server_login_token": "token-value",
                }
            )
        with self.assertRaisesRegex(ValueError, "only allowed"):
            NODE_APP_MUTATION_ADAPTER.validate_python(
                {
                    "action": NodeAppMutationAction.START.value,
                    "steam_game_server_login_token": "token-value",
                }
            )

    def test_app_mutation_route_redacts_invalid_steam_game_server_login_token(self) -> None:
        app = FastAPI()
        NodeApiService().register_routes(app)
        token = "token-value"

        for payload in (
            {
                "action": NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN.value,
                "steam_game_server_login_token": f"invalid {token}",
            },
            token,
        ):
            response = asyncio.run(
                _asgi_request(
                    app,
                    method="POST",
                    path="/api/node/apps/minecraft_alpha/mutate",
                    headers={},
                    json_payload=payload,
                )
            )

            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"detail": "App mutation request is invalid."})
            self.assertNotIn(token, response.text)

    def test_app_mutation_route_redacts_malformed_steam_game_server_login_token_payload(self) -> None:
        app = FastAPI()
        NodeApiService().register_routes(app)
        token = "token-value"

        async def _request() -> Response:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    "/api/node/apps/minecraft_alpha/mutate",
                    content=(
                        b'{"action":"set_steam_game_server_login_token",'
                        b'"steam_game_server_login_token":"token-value"'
                    ),
                    headers={"content-type": "application/json"},
                )

        response = asyncio.run(_request())

        self.assertEqual(response.status_code, 422)
        self.assertNotIn(token, response.text)

    def test_app_mutation_route_rejects_malformed_activity_providers(self) -> None:
        app = FastAPI()
        service = NodeApiService()
        service.register_routes(app)
        with patch.object(service._app_mutations, "mutate", new_callable=AsyncMock) as mutate:
            for providers in ("day", 42, {"day": True}, [42]):
                response = asyncio.run(
                    _asgi_request(
                        app,
                        method="POST",
                        path="/api/node/apps/minecraft_alpha/mutate",
                        headers={},
                        json_payload={
                            "action": "update_details",
                            "friendly_name": "Alpha",
                            "lifecycle_notice_started": True,
                            "lifecycle_notice_stopped": True,
                            "lifecycle_notice_crashed": True,
                            "running_cpu_points": 1,
                            "running_ram_points": 1,
                            "disabled_activity_provider_ids": providers,
                        },
                    )
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": "App mutation request is invalid."})
            mutate.assert_not_awaited()

    def test_app_mutation_route_returns_action_rejections_as_client_errors(self) -> None:
        app = FastAPI()
        service = NodeApiService()
        current_app = _build_app(Mock())
        context = NodeRequestContext(grant=None, actor_user_id=42)
        rename_payload = {"action": "rename", "friendly_name": "Alpha"}
        token = "sensitive-token"
        cases = (
            (
                rename_payload,
                ValueError("Friendly name conflicts with an existing app alias."),
                400,
                "Friendly name conflicts with an existing app alias.",
            ),
            (
                {"action": "set_steam_game_server_login_token", "steam_game_server_login_token": token},
                ValueError(f"Cannot store {token}."),
                400,
                "App mutation request is invalid.",
            ),
            (
                rename_payload,
                ValidationError.from_exception_data(
                    "Resource points", [{"type": "int_type", "loc": ("cpu_points",), "input": token}]
                ),
                400,
                "App mutation request is invalid.",
            ),
            (rename_payload, HTTPException(409, "Update work is active."), 409, "Update work is active."),
            (rename_payload, HTTPException(403, "Insufficient access."), 403, "Insufficient access."),
        )
        with (
            patch.object(service, "_resolve_app", return_value=current_app),
            patch.object(service.request_auth, "require_access", return_value=context) as authenticate,
            patch.object(service._app_mutations, "mutate", new_callable=AsyncMock) as mutate,
        ):
            service.register_routes(app)
            for payload, error, status, detail in cases:
                mutate.side_effect = error
                response = asyncio.run(
                    _asgi_request(
                        app,
                        method="POST",
                        path=f"/api/node/apps/{current_app.name}/mutate",
                        headers={},
                        json_payload=payload,
                    )
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"detail": detail})
                self.assertNotIn(token, response.text)
            self.assertEqual(authenticate.call_count, len(cases))
            self.assertEqual(mutate.call_count, len(cases))
            self.assertEqual(mutate.call_args.kwargs["actor_user_id"], 42)
            self.assertIsInstance(mutate.call_args.kwargs["mutation"], NodeAppRenameRequest)

    def test_mod_download_requires_user_but_config_read_allows_visitors(self) -> None:
        service = NodeApiService()

        self.assertEqual(
            service.request_auth.required_web_level(app_name="minecraft_alpha", scopes=(NodeApiScope.MODS_DOWNLOAD,)),
            Power_Level.user,
        )
        self.assertEqual(
            service.request_auth.required_web_level(app_name="minecraft_alpha", scopes=(NodeApiScope.CONFIGS_READ,)),
            Power_Level.visitor,
        )

    def test_node_operation_scopes_require_sudo_while_management_requires_root(
        self,
    ) -> None:
        service = NodeApiService()

        self.assertEqual(
            service.request_auth.required_web_level(app_name=None, scopes=(NodeApiScope.NODE_OPERATE,)),
            Power_Level.sudo,
        )
        self.assertEqual(
            service.request_auth.required_web_level(
                app_name=None,
                scopes=(NodeApiScope.OPERATIONS_READ,),
            ),
            Power_Level.sudo,
        )
        self.assertEqual(
            service.request_auth.required_web_level(app_name=None, scopes=(NodeApiScope.NODE_MANAGE,)),
            Power_Level.root,
        )

    def test_build_console_action_list_includes_parameter_metadata_and_permissions(
        self,
    ) -> None:
        parameter = ConsoleActionParameter[str](
            key="message",
            label="Message",
            value_type=str,
            desc="Broadcast a message to every player.",
            max_length=64,
            multiline=True,
        )
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.sudo,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            parameter=parameter,
        )
        app = _build_console_action_app(actions=(action,))
        acl = Mock()
        acl.can = Mock(return_value=False)
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionList = service.build_console_action_list(app=app, actor_user_id=42)

        self.assertEqual(result.app_name, app.name)
        self.assertEqual(len(result.actions), 1)
        self.assertEqual(result.actions[0].power_level_name, Power_Level.sudo.name)
        self.assertEqual(result.actions[0].power_level_label, Power_Level.sudo.name.title())
        self.assertFalse(result.actions[0].can_run)
        self.assertFalse(result.actions[0].runtime_running)
        self.assertIsNotNone(result.actions[0].parameter)
        assert result.actions[0].parameter is not None
        self.assertEqual(result.actions[0].parameter.value_type_name, "str")
        self.assertEqual(
            result.actions[0].parameter.description,
            "Broadcast a message to every player.",
        )
        self.assertEqual(result.actions[0].parameter.recent_inputs, ())

    def test_build_console_action_list_marks_running_runtime(self) -> None:
        action = ConsoleAction(
            key="save_all",
            label="Save All",
            description="Flush world state to disk.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
        )
        app = _build_console_action_app(actions=(action,), running=True)
        acl = Mock()
        acl.can = Mock(return_value=True)
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result = service.build_console_action_list(app=app, actor_user_id=42)

        self.assertTrue(result.actions[0].runtime_running)

    def test_console_action_list_round_trips_hints_and_defaults_legacy_actions_to_private(
        self,
    ) -> None:
        parameter = ConsoleActionParameter[str](
            key="message",
            label="Message",
            value_type=str,
        )
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            parameter=parameter,
            hints=console_hints.BROADCAST,
        )
        app = _build_console_action_app(actions=(action,))
        acl = Mock()
        acl.can = Mock(return_value=True)
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionList = service.build_console_action_list(app=app, actor_user_id=42)

        assert result.actions[0].parameter is not None
        self.assertEqual(result.actions[0].parameter.recent_inputs, ())
        self.assertEqual(NodeConsoleActionList.from_mapping(result.to_mapping()), result)
        current = result.actions[0]
        self.assertEqual(current.hints, console_hints.BROADCAST)
        legacy = current.to_mapping()
        legacy.pop("hints")
        old_action = type(current).from_mapping(legacy)
        self.assertTrue(old_action.hints.confirm)
        self.assertFalse(old_action.hints.save_history)

    def test_build_console_action_list_omits_actions_outside_current_app_version(
        self,
    ) -> None:
        gated_action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            min_app_version=AppVersion(main="1.1.0", build=100),
        )
        app = _build_console_action_app(actions=(gated_action,))
        app.cfg.version = AppVersion(main="1.1.0", build=99)
        acl = Mock()
        acl.can = Mock(return_value=True)
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionList = service.build_console_action_list(app=app, actor_user_id=42)

        self.assertEqual(result.actions, ())
        self.assertFalse(app.supports_console_actions)

    def test_build_console_action_list_includes_actions_at_matching_app_version(
        self,
    ) -> None:
        gated_action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            min_app_version=AppVersion(main="1.1.0", build=100),
            max_app_version=AppVersion(main="1.1.0", build=200),
        )
        app = _build_console_action_app(actions=(gated_action,))
        app.cfg.version = AppVersion(main="1.1.0", build=100)
        acl = Mock()
        acl.can = Mock(return_value=True)
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionList = service.build_console_action_list(app=app, actor_user_id=42)

        self.assertEqual(len(result.actions), 1)
        self.assertEqual(result.actions[0].key, "say")
        self.assertTrue(app.supports_console_actions)

    def test_console_action_bounds_allow_a_build_minimum_and_main_version_maximum(self) -> None:
        action = ConsoleAction(
            key="say", label="Say", description="Broadcast to all players.", power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            min_app_version=AppVersion(main="2.6", build=10), max_app_version=AppVersion(main="2.6"),
        )

        self.assertFalse(action.supports_app_version(AppVersion(main="2.6", build=9)))
        self.assertTrue(action.supports_app_version(AppVersion(main="2.6", build=14)))
        self.assertFalse(action.supports_app_version(AppVersion(main="3.0")))

    def test_dashboard_console_action_uses_the_app_runtime_connection_loop(self) -> None:
        async def exercise() -> None:
            owner_loop = asyncio.get_running_loop()
            reply: asyncio.Future[ConsoleActionResult] = owner_loop.create_future()
            entered = Event()
            execution_loops: list[asyncio.AbstractEventLoop] = []

            async def execute(app_obj: object, value: object | None) -> ConsoleActionResult:
                del app_obj, value
                execution_loops.append(asyncio.get_running_loop())
                entered.set()
                return await reply

            action = ConsoleAction(
                key="gettime", label="Game time", description="Read the running game clock.",
                power_level=Power_Level.user, execute=execute,
            )
            app = _build_console_action_app(actions=(action,), running=True)
            manager = object.__new__(App_Manager)
            App_Manager.__init__(manager)
            manager._runtime_loop = owner_loop
            service = NodeApiService()
            service.set_manager(manager)
            acl = Mock(perm_check=AsyncMock())
            service.set_acl(cast(Access_Control, acl))

            async def from_dashboard() -> NodeConsoleActionExecutionResult:
                self.assertIsNot(asyncio.get_running_loop(), owner_loop)
                return await service.execute_console_action(
                    app=app, action_key=action.key, raw_value=None, actor_user_id=42,
                )

            request = asyncio.create_task(asyncio.to_thread(asyncio.run, from_dashboard()))
            try:
                async with asyncio.timeout(2):
                    while not entered.is_set():
                        await asyncio.sleep(0)
                    reply.set_result(ConsoleActionResult(
                        summary="Game time received.", text="Day 101, 00:34",
                        source=ConsoleResponseSource.TELNET,
                    ))
                    result = await request
                self.assertEqual(execution_loops, [owner_loop])
                self.assertEqual(result.text, "Day 101, 00:34")
                self.assertIs(result.source, ConsoleResponseSource.TELNET)
            finally:
                reply.cancel()
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)

        asyncio.run(exercise())

    def test_execute_console_action_does_not_share_inputs_with_other_viewers(
        self,
    ) -> None:
        parameter = ConsoleActionParameter[str](
            key="message",
            label="Message",
            value_type=str,
        )
        execute = AsyncMock(
            return_value=ConsoleActionResult(
                summary="Minecraft Alpha: broadcast sent.",
                text="[Server] hi",
                source=ConsoleResponseSource.RCON,
            )
        )
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=execute,
            parameter=parameter,
        )
        app = _build_console_action_app(actions=(action,), running=True)
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionExecutionResult = asyncio.run(
            service.execute_console_action(app=app, action_key="say", raw_value="Hello", actor_user_id=42)
        )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.user)
        execute.assert_awaited_once_with(app, "Hello")
        other_view = service.build_console_action_list(app=app, actor_user_id=43)
        other_parameter = other_view.actions[0].parameter
        assert other_parameter is not None
        self.assertEqual(other_parameter.recent_inputs, ())
        self.assertEqual(result.action_key, "say")
        self.assertEqual(result.summary, "Minecraft Alpha: broadcast sent.")
        self.assertEqual(result.text, "[Server] hi")
        self.assertEqual(result.source, ConsoleResponseSource.RCON)

    def test_execute_console_action_rejects_oversized_input_before_execution(self) -> None:
        parameter = ConsoleActionParameter[int](
            key="day", label="Day", value_type=int, max_length=3,
        )
        execute = AsyncMock(return_value=ConsoleActionResult(summary="ok"))
        action = ConsoleAction(
            key="set_day", label="Set Day", description="Set the day.", power_level=Power_Level.sudo,
            execute=execute, parameter=parameter,
        )
        app = _build_console_action_app(actions=(action,), running=True)
        acl = Mock(perm_check=AsyncMock())
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(service.execute_console_action(
                app=app, action_key=action.key, raw_value="1234", actor_user_id=42,
            ))

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(raised.exception.detail, "Day must be at most 3 characters.")
        execute.assert_not_awaited()

    def test_execute_console_action_skips_player_gate_for_manual_rcon_action(
        self,
    ) -> None:
        execute = AsyncMock(return_value=ConsoleActionResult(summary="ok"))
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=execute,
            transport=ConsoleResponseSource.RCON,
        )
        app = _build_console_action_app(actions=(action,), running=True)
        app.rcon_requires_online_players_default = True
        app.player_count = AsyncMock(return_value=(0, 20))  # type: ignore[method-assign]
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionExecutionResult = asyncio.run(
            service.execute_console_action(app=app, action_key="say", raw_value=None, actor_user_id=42)
        )

        self.assertTrue(result.success)
        app.player_count.assert_not_awaited()
        execute.assert_awaited_once_with(app, None)

    def test_execute_console_action_skips_player_gate_when_rcon_override_is_disabled(
        self,
    ) -> None:
        execute = AsyncMock(return_value=ConsoleActionResult(summary="ok"))
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=execute,
            transport=ConsoleResponseSource.RCON,
        )
        app = _build_console_action_app(actions=(action,), running=True)
        app.rcon_requires_online_players_default = True
        app.cfg.rcon_requires_online_players = False
        app.player_count = AsyncMock(return_value=(0, 20))  # type: ignore[method-assign]
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        result: NodeConsoleActionExecutionResult = asyncio.run(
            service.execute_console_action(app=app, action_key="say", raw_value=None, actor_user_id=42)
        )

        self.assertTrue(result.success)
        app.player_count.assert_not_awaited()
        execute.assert_awaited_once_with(app, None)

    def test_execute_console_action_requires_running_app_when_action_demands_it(
        self,
    ) -> None:
        action = ConsoleAction(
            key="save_all",
            label="Save All",
            description="Flush world state to disk.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
        )
        app = _build_console_action_app(actions=(action,), running=False)
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.execute_console_action(app=app, action_key="save_all", raw_value=None, actor_user_id=42)
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(str(raised.exception.detail), "Minecraft Alpha is not running.")

    def test_execute_console_action_maps_runtime_api_unavailable_to_503(self) -> None:
        action = ConsoleAction(
            key="save_all",
            label="Save All",
            description="Flush world state to disk.",
            power_level=Power_Level.user,
            execute=AsyncMock(side_effect=RuntimeError("Minecraft Alpha API is unavailable.")),
        )
        app = _build_console_action_app(actions=(action,), running=True)
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.execute_console_action(app=app, action_key="save_all", raw_value=None, actor_user_id=42)
            )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            str(raised.exception.detail),
            "Console action failed: Minecraft Alpha API is unavailable.",
        )

    def test_read_console_stdout_returns_recent_tail_and_truncation_state(self) -> None:
        with TemporaryDirectory() as temp_dir:
            stdout_path = Path(temp_dir) / "stdout.log"
            stdout_path.write_text("one\ntwo\nthree\n", encoding="utf-8")
            app = _build_console_action_app(actions=(), running=True)
            app.file_stdout = stdout_path
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            result: NodeConsoleStdoutSnapshot = asyncio.run(
                service.read_console_stdout(app=app, actor_user_id=42, max_lines=2)
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.user)
        self.assertEqual(result.app_name, "minecraft_alpha")
        self.assertEqual(result.lines, ("two", "three"))
        self.assertTrue(result.truncated)
        self.assertTrue(result.running)

    def test_unterminated_console_lines_have_a_byte_budget(self) -> None:
        with TemporaryDirectory() as tmp:
            app = _build_console_action_app(actions=(), running=True)
            app.file_stdout = Path(tmp) / "stdout.log"
            app.file_stdout.write_bytes(b"before" + b"x" * LOG_PREVIEW_BYTES)
            tail = NodeApiService().build_console_stdout_snapshot(app=app)
            self.assertTrue(tail.truncated)
            self.assertEqual(tail.lines, ("x" * LOG_PREVIEW_BYTES,))
            self.assertFalse(app.read_stdout_tail().truncated)

    def test_list_apps_marks_console_action_support(self) -> None:
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
        )
        app = _build_console_action_app(actions=(action,), running=False)
        manager = Mock()
        manager.apps = {app.name: app}
        service = NodeApiService()
        service.set_manager(cast(Any, manager))

        with patch.object(service, "_app_player_snapshot", new=AsyncMock(return_value=None)):
            entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].supports_console_actions)

    def test_build_minecraft_recipe_workspace_state_reads_managed_recipe_and_registry_data(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            recipe_book_path = directory / ".yukibot" / "recipes.json"
            recipe_book_path.parent.mkdir(parents=True)
            recipe_book_path.write_text(
                json.dumps(
                    MinecraftRecipeBook(
                        mutations=(),
                    ).to_mapping()
                ),
                encoding="utf-8",
            )
            item_registry_path = directory / ".yukibot" / "registries" / "items.json"
            item_registry_path.parent.mkdir(parents=True)
            item_registry_path.write_text(
                json.dumps(
                    MinecraftItemRegistrySnapshot(
                        generated_at_epoch_ms=1234567890,
                        item_ids=("minecraft:stone",),
                        block_item_ids=("minecraft:stone",),
                        item_types_classified=True,
                    ).to_mapping()
                ),
                encoding="utf-8",
            )
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.directory = directory
            service = NodeApiService()

            workspace_state = service.app_games.build_minecraft_recipe_workspace_state(cast(App, app))

        self.assertEqual(workspace_state.recipe_book.data_path, ".yukibot/recipes.json")
        self.assertEqual(
            workspace_state.recipe_book.script_path,
            "kubejs/server_scripts/yuki_recipes.js",
        )
        self.assertIsNotNone(workspace_state.recipe_book.payload)
        self.assertEqual(workspace_state.item_registry.data_path, ".yukibot/registries/items.json")
        self.assertTrue(workspace_state.item_registry.file_exists)
        self.assertIsNotNone(workspace_state.item_registry.payload)
        self.assertEqual(
            cast(dict[str, object], workspace_state.item_registry.payload).get("item_ids"),
            ["minecraft:stone"],
        )
        self.assertEqual(
            cast(dict[str, object], workspace_state.item_registry.payload).get("block_item_ids"),
            ["minecraft:stone"],
        )

    def test_build_sevendays_sandbox_options_state_reads_persisted_dataset(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(SevenDays)
            app.name = "sevendays_alpha"
            app.directory = directory
            app.save_sandbox_options_snapshot(
                SevenDaysSandboxOptionsSnapshot(
                    generated_at="2026-06-26T10:17:36",
                    sandbox_code="AACK",
                    app_version="3.0:259",
                    options=(
                        SevenDaysSandboxOption(
                            section="General",
                            key="BlockDamage",
                            value_index=10,
                            value_label="200%",
                            default_index=7,
                            default_label="100%",
                        ),
                    ),
                )
            )

            state = NodeApiService().app_games.build_sevendays_sandbox_options_state(cast(App, app))

        self.assertEqual(state.data_path, ".yukibot/sandbox_options.json")
        self.assertTrue(state.file_exists)
        self.assertIsNotNone(state.payload)
        assert state.payload is not None
        self.assertEqual(state.payload["sandbox_code"], "AACK")

    def test_node_sevendays_sandbox_options_state_round_trips_mapping(self) -> None:
        state = NodeSevenDaysSandboxOptionsState(
            data_path=".yukibot/sandbox_options.json",
            file_exists=True,
            payload={
                "schema_version": 1,
                "generated_at": "2026-06-26T10:17:36",
                "sandbox_code": "AACK",
                "app_version": "3.0:259",
                "options": (),
            },
        )

        parsed = NodeSevenDaysSandboxOptionsState.from_mapping(state.to_mapping())

        self.assertEqual(parsed, state)

    def test_build_minecraft_item_icon_response_returns_png_file_when_icon_exists(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            asset_path = directory / "kubejs" / "assets" / "minecraft" / "textures" / "item" / "dirt.png"
            asset_path.parent.mkdir(parents=True, exist_ok=True)
            asset_path.write_bytes(b"png-bits")
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.directory = directory
            app.mods = cast(Any, SimpleNamespace(list_mods=lambda state=None: []))

            response = NodeApiService().app_games.build_minecraft_item_icon_response(
                cast(App, app), item_id="minecraft:dirt"
            )

        self.assertIsInstance(response, FileResponse)
        assert isinstance(response, FileResponse)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(
            Path(response.path),
            directory / ".yukibot" / "assets" / "item_icons" / "minecraft" / "dirt.png",
        )

    def test_build_minecraft_item_icon_response_returns_svg_placeholder_when_icon_is_missing(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.directory = directory
            app.mods = cast(Any, SimpleNamespace(list_mods=lambda state=None: []))

            response = NodeApiService().app_games.build_minecraft_item_icon_response(
                cast(App, app), item_id="minecraft:dirt"
            )

        self.assertEqual(response.media_type, "image/svg+xml")
        self.assertIn("<svg", str(response.body, "utf-8"))

    def test_append_minecraft_recipe_mutation_persists_and_returns_workspace_state(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = directory
            app.mods = cast(Any, SimpleNamespace(list_mods=lambda state=None: []))
            service = NodeApiService()
            acl = Access_Control()
            acl._roles[0] = Power_Level.sudo
            service.set_acl(acl)

            with patch.object(identity.Name_Cache(), "get_game_alias", return_value="YukiPlayer"):
                result = asyncio.run(
                    service.app_games.append_minecraft_recipe_mutation(
                        app=cast(App, app),
                        mutation=MinecraftShapelessRecipe(
                            output=MinecraftRecipeItemStack("minecraft:gravel"),
                            ingredients=(MinecraftRecipeIngredient.item("minecraft:flint"),),
                            recipe_id="client:ignored",
                        ),
                        actor_user_id=0,
                    )
                )

        self.assertIsInstance(result, NodeMinecraftRecipeMutationResult)
        self.assertEqual(result.app_name, "minecraft_alpha")
        self.assertEqual(result.workspace.recipe_book.data_path, ".yukibot/recipes.json")
        self.assertIsNotNone(result.workspace.recipe_book.payload)
        recipe_book = MinecraftRecipeBook.from_mapping(cast(dict[str, object], result.workspace.recipe_book.payload))
        self.assertEqual(len(recipe_book.mutations), 1)
        self.assertEqual(
            recipe_book.mutations[0].to_mapping()["id"],
            "yukibot:yukiplayer/minecraft/gravel",
        )

    def test_append_minecraft_recipe_mutation_requires_linked_minecraft_username(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = Path(temp_dir)
            app.mods = cast(Any, SimpleNamespace(list_mods=lambda state=None: []))
            service = NodeApiService()
            acl = Access_Control()
            acl._roles[0] = Power_Level.sudo
            service.set_acl(acl)

            with patch.object(identity.Name_Cache(), "get_game_alias", return_value=None):
                with self.assertRaisesRegex(HTTPException, "Link a Minecraft username"):
                    asyncio.run(
                        service.app_games.append_minecraft_recipe_mutation(
                            app=cast(App, app),
                            mutation=MinecraftShapelessRecipe(
                                output=MinecraftRecipeItemStack("minecraft:gravel"),
                                ingredients=(MinecraftRecipeIngredient.item("minecraft:flint"),),
                            ),
                            actor_user_id=0,
                        )
                    )

            self.assertEqual(app.load_kubejs_recipe_book().mutations, ())

    def test_mutate_minecraft_recipe_book_replaces_and_deletes_by_index(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = directory
            app.mods = cast(Any, SimpleNamespace(list_mods=lambda state=None: []))
            app.append_kubejs_recipe_mutation(
                MinecraftShapelessRecipe(
                    output=MinecraftRecipeItemStack("minecraft:gravel"),
                    ingredients=(MinecraftRecipeIngredient.item("minecraft:flint"),),
                    recipe_id="kubejs:flint_to_gravel",
                )
            )
            service = NodeApiService()
            acl = Access_Control()
            acl._roles[0] = Power_Level.sudo
            service.set_acl(acl)

            with patch.object(identity.Name_Cache(), "get_game_alias", return_value="YukiPlayer"):
                replace_result = asyncio.run(
                    service.app_games.mutate_minecraft_recipe_book(
                        app=cast(App, app),
                        mutation_request=NodeMinecraftRecipeMutationRequest(
                            action=NodeMinecraftRecipeMutationAction.REPLACE,
                            mutation_index=0,
                            mutation=MinecraftShapelessRecipe(
                                output=MinecraftRecipeItemStack("minecraft:sand"),
                                ingredients=(MinecraftRecipeIngredient.item("minecraft:gravel"),),
                                recipe_id="client:ignored",
                            ),
                        ),
                        actor_user_id=0,
                    )
                )
            delete_result = asyncio.run(
                service.app_games.mutate_minecraft_recipe_book(
                    app=cast(App, app),
                    mutation_request=NodeMinecraftRecipeMutationRequest(
                        action=NodeMinecraftRecipeMutationAction.DELETE,
                        mutation_index=0,
                    ),
                    actor_user_id=0,
                )
            )

        replaced_recipe_book = MinecraftRecipeBook.from_mapping(
            cast(dict[str, object], replace_result.workspace.recipe_book.payload)
        )
        deleted_recipe_book = MinecraftRecipeBook.from_mapping(
            cast(dict[str, object], delete_result.workspace.recipe_book.payload)
        )
        self.assertEqual(
            replaced_recipe_book.mutations[0].to_mapping()["id"],
            "yukibot:yukiplayer/minecraft/sand",
        )
        self.assertEqual(deleted_recipe_book.mutations, ())

    def test_single_mod_download_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.single_mod_download_url("minecraft alpha", "Some Mod+1.0.jar", subject="42")

        parsed = urlsplit(url)
        self.assertEqual(
            parsed.path,
            "/api/node/apps/minecraft%20alpha/mods/Some%20Mod%2B1.0.jar/download",
        )
        self.assertEqual(parsed.query, "")

    def test_ping_url_uses_base_path_without_token(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            self.assertEqual(service.ping_url(), "https://erin.example/api/node/ping")
            self.assertEqual(service.ping_url(base_url="/api/node"), "/api/node/ping")

    def test_presence_stream_url_uses_base_path_without_token(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            self.assertEqual(
                service.presence_stream_url(),
                "https://erin.example/api/node/presence/stream",
            )
            self.assertEqual(
                service.presence_stream_url(base_url="/api/node"),
                "/api/node/presence/stream",
            )

    def test_map_api_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.map_api_url("minecraft alpha", subject="42", base_url="/api/node")

        parsed = urlsplit(url)
        self.assertEqual(parsed.path, "/api/node/apps/minecraft%20alpha/map")
        self.assertEqual(parsed.query, "")

    def test_mod_download_url_omits_token_when_secret_is_unset(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_api_base_url="https://erin.example/api/node",
            token_secret=None,
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.mod_download_url("minecraft_alpha", enabled_only=True)

        self.assertEqual(
            url,
            "https://erin.example/api/node/apps/minecraft_alpha/mods/download?enabled_only=true",
        )

    def test_mod_download_url_can_use_same_origin_base_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_api_base_url="https://erin.example/api/node",
            token_secret=None,
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.mod_download_url("minecraft_alpha", enabled_only=True, base_url="/api/node")

        self.assertEqual(url, "/api/node/apps/minecraft_alpha/mods/download?enabled_only=true")

    def test_mod_download_form_uses_same_origin_base_path_and_token(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            form = service.mod_download_form("minecraft alpha", base_url="/api/node")

        self.assertEqual(form.action_url, "/api/node/apps/minecraft%20alpha/mods/download")
        self.assertIsNotNone(form.access_token)

    def test_config_file_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.config_file_url("minecraft alpha", "mod-configs/Foo Bar/config.toml", subject="42")

        parsed = urlsplit(url)
        self.assertEqual(
            parsed.path,
            "/api/node/apps/minecraft%20alpha/configs/mod-configs/Foo%20Bar/config.toml",
        )
        self.assertEqual(parsed.query, "")

    def test_config_root_download_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.config_root_download_url("minecraft alpha", "mod-configs", subject="42")

        parsed = urlsplit(url)
        self.assertEqual(
            parsed.path,
            "/api/node/apps/minecraft%20alpha/configs/roots/mod-configs/download",
        )
        self.assertEqual(parsed.query, "")

    def test_settings_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.list_settings_url("minecraft alpha", subject="42")

        parsed = urlsplit(url)
        self.assertEqual(parsed.path, "/api/node/apps/minecraft%20alpha/settings")
        self.assertEqual(parsed.query, "")

    def test_save_download_url_omits_bearer_token_and_escapes_path(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            node_api_base_url="https://erin.example/api/node",
            token_secret="secret",
        )
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            url = service.save_download_url("minecraft alpha", "world/Current World", subject="42")

        parsed = urlsplit(url)
        self.assertEqual(
            parsed.path,
            "/api/node/apps/minecraft%20alpha/saves/world/Current%20World/download",
        )
        self.assertEqual(parsed.query, "")

    def test_registered_routes_expose_real_fastapi_request_annotations(self) -> None:
        app = FastAPI()
        NodeApiService().register_routes(app)
        handlers = {
            route.path: route.endpoint
            for route in app.routes
            if isinstance(route, (APIRoute, APIWebSocketRoute))
        }

        route = handlers["/api/node/apps/{app_name}/mods/{mod_name}/download"]
        hints = get_type_hints(route)
        self.assertIs(hints["request"], Request)
        self.assertIn("/api/node/apps/{app_name}/mods/sources/{source}/refresh", handlers)
        self.assertIn("/api/node/apps/{app_name}/mods/sources/steam_workshop/collection", handlers)
        self.assertIn("/api/node/apps/{app_name}/mods/sources/steam_workshop/auto-update", handlers)
        self.assertIn("/api/node/apps/{app_name}/mods/sources/steam_workshop/client-content", handlers)
        self.assertIn("/api/node/apps/{app_name}/mods/sources/steam_workshop/client-content/items", handlers)
        self.assertIn(
            "/api/node/apps/{app_name}/mods/sources/steam_workshop/client-content/items/{item_id}",
            handlers,
        )
        self.assertIn(
            "/api/node/apps/{app_name}/mods/sources/steam_workshop/client-content/items/{item_id}/required",
            handlers,
        )
        self.assertIn("/api/node/ping", handlers)
        self.assertIn("/api/node/bandwidth/sessions", handlers)
        self.assertIn("/api/node/presence/stream", handlers)
        self.assertIn("/api/node/system/restart-schedules", handlers)
        self.assertIn("/api/node/node-capacity", handlers)
        self.assertIn("/api/node/app-installer-settings", handlers)
        self.assertIn("/api/node/node-disk-settings", handlers)
        self.assertIn("/api/node/node-font-sources", handlers)
        self.assertIn("/api/node/discord-settings", handlers)
        self.assertIn("/api/node/operations", handlers)
        self.assertIn("/api/node/operations/{operation_id}", handlers)
        self.assertIn("/api/node/operations/{operation_id}/cancel", handlers)
        self.assertIn("/api/node/operations/stream", handlers)
        self.assertIn("/api/node/apps/{app_name}/chat/stream", handlers)
        self.assertIn("/api/node/apps/{app_name}/factorio/generation/running-world", handlers)

    def test_websocket_routes_delegate_to_realtime_service(self) -> None:
        app = FastAPI()
        service = NodeApiService()
        app_instance = _build_app(Mock())
        websocket = cast(Any, object())

        def endpoint_for(path: str) -> Any:
            for route in app.routes:
                endpoint = getattr(route, "endpoint", None)
                if getattr(route, "path", None) == path and callable(endpoint):
                    return endpoint
            raise AssertionError(f"Missing websocket route: {path}")

        presence = AsyncMock()
        node_state = AsyncMock()
        app_state = AsyncMock()
        stdout = AsyncMock()
        operations = AsyncMock()
        with (
            patch.object(service.realtime, "serve_presence_stream", new=presence),
            patch.object(service.realtime, "serve_node_state_stream", new=node_state),
            patch.object(service.realtime, "serve_app_state_stream", new=app_state),
            patch.object(service.realtime, "serve_console_stdout_stream", new=stdout),
            patch.object(service.realtime, "serve_operation_stream", new=operations),
            patch.object(service.request_auth, "require_websocket_token_access") as require_access,
            patch.object(service, "_resolve_app", return_value=app_instance),
        ):
            service.register_routes(app)

            async def exercise() -> None:
                await endpoint_for("/api/node/presence/stream")(websocket=websocket)
                await endpoint_for("/api/node/state/stream")(
                    websocket=websocket,
                    access_token="token",
                )
                await endpoint_for("/api/node/apps/{app_name}/state/stream")(
                    websocket=websocket,
                    app_name=app_instance.name,
                    access_token="token",
                )
                await endpoint_for("/api/node/apps/{app_name}/console/stdout/stream")(
                    websocket=websocket,
                    app_name=app_instance.name,
                    access_token="token",
                    max_lines=200,
                )
                await endpoint_for("/api/node/operations/stream")(
                    websocket=websocket,
                    access_token="token",
                )

            asyncio.run(exercise())

        presence.assert_awaited_once_with(websocket)
        node_state.assert_awaited_once_with(websocket)
        app_state.assert_awaited_once_with(websocket, app_instance)
        stdout.assert_awaited_once_with(
            websocket=websocket,
            app=app_instance,
            max_lines=200,
        )
        operations.assert_awaited_once_with(websocket)
        self.assertEqual(require_access.call_count, 4)
        require_access.assert_any_call(
            websocket=websocket,
            access_token="token",
            app_name=None,
            scopes=service.operation_api.stream_read_scopes(),
        )

    def test_server_exit_releases_the_operation_database(self) -> None:
        service = NodeApiHttpService()
        server = Mock()
        with patch.object(service._node_api.operations, "close") as close:
            server.run.side_effect = close.assert_not_called
            service._run_server(server)
            server.run.assert_called_once_with()
            close.assert_called_once_with()

    def test_shutdown_closes_state_subscriptions_after_realtime_extraction(self) -> None:
        service = NodeApiService()
        service._app_state_subscriptions.close = Mock()  # type: ignore[method-assign]

        service.begin_shutdown()

        service._app_state_subscriptions.close.assert_called_once_with()  # type: ignore[union-attr]

    def test_node_api_does_not_expose_mod_domain_contracts(self) -> None:
        for name in (
            "NodeModEntry",
            "NodeModList",
            "NodeModMutationAction",
            "NodeModMutationResult",
            "NodeDownloadRequest",
            "required_mod_mutation_level",
        ):
            self.assertFalse(hasattr(node_api, name), name)
        self.assertIs(get_type_hints(NodeApiService.build_mod_list)["return"], NodeModList)

    def test_node_api_does_not_expose_app_mutation_contracts(self) -> None:
        for name in (
            "NodeAppMutationAction",
            "NodeAppMutationRequest",
            "NodeAppMutationResult",
            "required_app_mutation_level",
            "required_app_mutation_scope",
        ):
            self.assertFalse(hasattr(node_api, name), name)
        self.assertIs(get_type_hints(NodeApiService.mutate_app)["return"], NodeAppMutationResult)

    def test_node_api_allows_authorized_cross_origin_uploads(self) -> None:
        app = FastAPI()
        NodeApiService().register_routes(app)

        response = asyncio.run(
            _asgi_request(
                app,
                method="OPTIONS",
                path="/api/node/apps/minecraft_alpha/mods/upload",
                headers={
                    "Origin": "https://portal.example",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Authorization",
                },
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"], "*")
        self.assertIn("Authorization", response.headers["access-control-allow-headers"])

    def test_node_ping_allows_cross_origin_latency_measurement(self) -> None:
        app = FastAPI()
        NodeApiService().register_routes(app)

        response = asyncio.run(
            _asgi_request(
                app,
                method="GET",
                path="/api/node/ping",
                headers={"Origin": "https://portal.example"},
            )
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["access-control-allow-origin"], "*")
        exposed_headers = set(response.headers["access-control-expose-headers"].split(", "))
        self.assertTrue(
            {
                "Content-Encoding",
                "X-Yukibot-Discord-Latency-Ms",
                "X-Yukibot-Discord-Service-State",
            }.issubset(exposed_headers)
        )

    def test_bandwidth_router_precedes_the_missing_route_handler(self) -> None:
        app = FastAPI()
        service = NodeApiService()
        service.register_routes(app)
        token = service.bandwidth.issue(
            actor_id="123", origin="https://portal.example"
        ).token
        response = asyncio.run(
            _asgi_request(
                app, method="GET", path="/api/node/bandwidth/download?size=8",
                headers={
                    "Origin": "https://portal.example",
                    "Authorization": f"Bearer {token}",
                },
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.content), 8)
        self.assertEqual(response.headers["content-encoding"], "identity")

    def test_mod_mutation_result_round_trips_mapping(self) -> None:
        result = NodeModMutationResult(
            app_name="minecraft_alpha",
            app_friendly="Minecraft Alpha",
            node="erin",
            mod_name="example.jar",
            action=NodeModMutationAction.ENABLE,
            message="Enabled Example.",
            mod=None,
        )

        mapped = result.to_mapping()
        restored = NodeModMutationResult.from_mapping(mapped)

        self.assertEqual(restored, result)

    def test_mod_update_check_result_round_trips_mapping(self) -> None:
        result = NodeModUpdateCheckResult(
            app_name="factorio_lab",
            app_friendly="Factorio Lab",
            node="erin",
            mod_name="root_1.0.0.zip",
            mod_friendly="Root Mod",
            status=NodeModUpdateStatus.UPDATE_AVAILABLE,
            current_version="1.0.0",
            latest_version="1.1.0",
            latest_file_name="root_1.1.0.zip",
            page_url="https://mods.factorio.com/mod/root",
            message="Root Mod: update available 1.0.0 -> 1.1.0.",
            dependencies=(
                NodeModUpdateDependency(
                    mod_id="dependency",
                    title="Dependency",
                    page_url="https://mods.factorio.com/mod/dependency",
                    action=NodeModUpdateDependencyAction.UPDATE,
                    current_version="1.0.0",
                    latest_version="1.2.0",
                    latest_file_name="dependency_1.2.0.zip",
                    installed_mod_name="dependency_1.0.0.zip",
                ),
            ),
        )

        mapped = result.to_mapping()
        restored = NodeModUpdateCheckResult.from_mapping(mapped)

        self.assertEqual(restored, result)

    def test_app_mutation_result_round_trips_mapping(self) -> None:
        result = NodeAppMutationResult(
            app_name="minecraft_alpha",
            app_friendly="Minecraft Alpha",
            node="erin",
            action=NodeAppMutationAction.UPDATE,
            message="Update queued for Minecraft Alpha.",
            app_stats=None,
            operation_id="operation-123",
        )

        mapped = result.to_mapping()
        restored = NodeAppMutationResult.from_mapping(mapped)

        self.assertEqual(restored, result)

    def test_chat_stream_event_round_trips_mapping(self) -> None:
        snapshot = NodeChatRoomSnapshot(
            room_id="minecraft_alpha",
            endpoint_count=1,
            events=(),
            revision=4,
        )
        app_stats = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.20.1",
            player_count=2,
            player_capacity=8,
            relay_support=ChatRelaySupport.BIDIRECTIONAL,
            version_source=AppVersionSource.INSTALLED_FILES,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            footprint_bytes=None,
            transition_state=NodeAppTransitionState.NONE,
            connected_player_names=("Yoko", "Bea"),
        )
        delta = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.web_session("session-1"),
            author=ChatAuthor(ChatAuthorKind.WEB_USER, "Tester"),
            content="hello",
        )
        event = NodeChatStreamEvent(
            kind=NodeChatStreamEventKind.RUNTIME_CHANGED,
            room_id="minecraft_alpha",
            snapshot=snapshot,
            app_stats=app_stats,
            events=(delta,),
            revision=5,
        )

        mapped = event.to_mapping()
        restored = NodeChatStreamEvent.from_mapping(mapped)

        stats = mapped["app_stats"]
        assert isinstance(stats, dict)
        self.assertEqual(stats["version_source"], AppVersionSource.INSTALLED_FILES.value)
        self.assertEqual(restored, event)

    def test_app_runtime_summary_defaults_version_source_to_startup(self) -> None:
        restored = NodeAppRuntimeSummary.from_mapping(
            {
                "running": True,
                "enabled": True,
                "version": "1.20.1",
                "player_count": None,
                "player_capacity": None,
                "relay_support": ChatRelaySupport.NONE.value,
                "storage_percent": None,
                "storage_free_bytes": None,
                "storage_total_bytes": None,
            }
        )

        self.assertIs(restored.version_source, AppVersionSource.STARTUP)

    def test_console_stdout_append_event_round_trips_and_applies(self) -> None:
        initial = NodeConsoleStdoutSnapshot(
            app_name="minecraft_alpha",
            app_friendly="Minecraft Alpha",
            node="erin",
            lines=("first", "second"),
            truncated=False,
            running=True,
        )
        event = NodeConsoleStdoutStreamEvent(
            kind=NodeConsoleStdoutStreamEventKind.APPEND,
            app_name=initial.app_name,
            appended_lines=("third", "fourth"),
            truncated=True,
            running=True,
        )

        restored = NodeConsoleStdoutStreamEvent.from_mapping(event.to_mapping())
        updated = restored.apply(initial, max_lines=3)

        self.assertEqual(restored, event)
        self.assertEqual(updated.lines, ("second", "third", "fourth"))
        self.assertTrue(updated.truncated)

    def test_console_stdout_overlap_detects_rolling_tail(self) -> None:
        previous = NodeConsoleStdoutSnapshot(
            app_name="minecraft_alpha",
            app_friendly="Minecraft Alpha",
            node="erin",
            lines=("first", "second", "third"),
            truncated=False,
            running=True,
        )
        updated = replace(previous, lines=("second", "third", "fourth"), truncated=True)

        delta = NodeRealtimeService.console_stdout_appended_lines
        self.assertEqual(delta(previous, updated, max_lines=3), ("fourth",))
        self.assertIsNone(delta(previous, updated, max_lines=4))
        # A fresh file can have exactly the requested number of lines.
        self.assertIsNone(delta(previous, replace(updated, truncated=False), max_lines=3))
        self.assertIsNone(delta(updated, replace(updated, truncated=False), max_lines=3))
        truncated = replace(previous, lines=("third",))
        self.assertIsNone(delta(previous, truncated, max_lines=3))
        grown = replace(previous, lines=(*previous.lines, "fourth"))
        self.assertEqual(delta(previous, grown, max_lines=5), ("fourth",))

    def test_app_state_stream_event_round_trips_mapping(self) -> None:
        app_stats = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.20.1",
            player_count=2,
            player_capacity=8,
            relay_support=ChatRelaySupport.BIDIRECTIONAL,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            footprint_bytes=None,
            runtime_fault=AppRuntimeFault(
                kind=AppRuntimeFaultKind.CRASH,
                code=AppRuntimeFaultCode.GMOD_STEAM_GAME_SERVER_LOGIN_TOKEN_REJECTED,
                summary="Steam rejected the configured Game Server Login Token.",
                remediation="Replace the token, then restart.",
            ),
            transition_state=NodeAppTransitionState.NONE,
            connected_player_names=("Yoko", "Bea"),
        )
        system_summary = NodeSystemSummary(
            cpu_percent=20,
            ram_percent=30,
            ram_used_bytes=3,
            ram_total_bytes=10,
            storage_percent=40,
            storage_free_bytes=20,
            storage_total_bytes=30,
            running_names=("Minecraft Alpha",),
            running_app_ids=("minecraft_alpha",),
        )
        update_info = AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD,
            provider_label="SteamCMD",
            selected_branch_id="public",
            selected_branch_label="Stable",
            branches=(AppUpdateBranchState(branch_id="public", label="Stable", selected=True),),
            supports_verify=True,
        )
        update_status = AppUpdateStatus(
            state=AppUpdateState.RUNNING,
            summary="Downloading",
            operation_kind=AppUpdateOperationKind.UPDATE,
            progress_percent=42.5,
        )
        event = NodeAppStateStreamEvent.initial(
            app_name="minecraft_alpha",
            app_stats=app_stats,
            system_summary=system_summary,
            update_info=update_info,
            update_status=update_status,
        )

        mapped = event.to_mapping()
        restored = NodeAppStateStreamEvent.from_mapping(mapped)

        stats = mapped["app_stats"]
        assert isinstance(stats, dict)
        fault = stats["runtime_fault"]
        assert isinstance(fault, dict)
        self.assertEqual(fault["code"], AppRuntimeFaultCode.GMOD_STEAM_GAME_SERVER_LOGIN_TOKEN_REJECTED.value)
        self.assertEqual(fault["remediation"], "Replace the token, then restart.")
        self.assertEqual(restored, event)

    def test_node_state_stream_event_round_trips_mapping(self) -> None:
        app_entry = NodeAppEntry(
            name="minecraft_alpha",
            friendly="Minecraft Alpha",
            node="erin",
            running=True,
            enabled=True,
            supports_mods=True,
            supports_configs=True,
            transition_state=NodeAppTransitionState.NONE,
            player_count=2,
            player_capacity=8,
            connected_player_names=("Yoko", "Bea"),
            supports_saves=True,
            supports_save_uploads=True,
            supports_save_rename=True,
            supports_settings=True,
            supports_chat=True,
            runtime_fault=AppRuntimeFault(
                kind=AppRuntimeFaultKind.CRASH,
                summary="Failed to start the minecraft server",
            ),
            color_hex="#336699",
        )
        system_summary = NodeSystemSummary(
            cpu_percent=20,
            ram_percent=30,
            ram_used_bytes=3,
            ram_total_bytes=10,
            storage_percent=40,
            storage_free_bytes=20,
            storage_total_bytes=30,
            running_names=("Minecraft Alpha",),
            running_app_ids=("minecraft_alpha",),
        )
        discord_health = DiscordHealthSnapshot(
            service_state=DiscordServiceState.GATEWAY_DEGRADED,
            command_state=DiscordHealthComponentState.READY,
            gateway_state=DiscordHealthComponentState.DEGRADED,
            rest_state=DiscordHealthComponentState.READY,
            state_changed_at=datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc),
            last_rest_success_at=datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc),
            last_rest_failure_at=None,
            next_retry_at=datetime(2026, 8, 8, 0, 1, tzinfo=timezone.utc),
            last_error="1 gateway shard reconnecting.",
            gateway_latency_ms=None,
            reconnecting_shard_ids=(0,),
        )
        event = NodeStateStreamEvent.initial(
            node_name="erin",
            app_entries=(app_entry,),
            system_summary=system_summary,
            discord_health=discord_health,
        )

        mapped = event.to_mapping()
        restored = NodeStateStreamEvent.from_mapping(mapped)

        self.assertEqual(restored, event)

    def test_websocket_exception_from_http_maps_policy_and_internal_failures(
        self,
    ) -> None:
        policy_error = NodeApiService().request_auth.websocket_exception_from_http(
            HTTPException(status_code=404, detail="Missing")
        )
        internal_error = NodeApiService().request_auth.websocket_exception_from_http(
            HTTPException(status_code=503, detail="Busy")
        )

        self.assertEqual(policy_error.code, 1008)
        self.assertEqual(policy_error.reason, "Missing")
        self.assertEqual(internal_error.code, 1011)
        self.assertEqual(internal_error.reason, "Busy")

    def test_setting_entry_round_trips_blank_text_fields(self) -> None:
        result = NodeSettingEntry(
            key="level-seed",
            label="Level Seed",
            type_name="str",
            permission_level="User",
            permission_level_name="user",
            default_text="",
            description=None,
            paragraph=True,
            is_sensitive=False,
            value_text="",
            revealed_value_text="",
            current_input_value="",
            has_pending_value=False,
            can_edit=True,
            value_is_hidden=False,
            can_reveal_hidden_text=False,
            allows_text_input=True,
            allows_blank_input=True,
            strict_choice=False,
            choices=(),
            recent_inputs=(),
            group_id="computercraft",
            group_label="ComputerCraft",
        )

        mapped = result.to_mapping()
        restored = NodeSettingEntry.from_mapping(mapped)

        self.assertEqual(restored, result)

    def test_setting_dependencies_survive_node_transport(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pointer = root / "settings.json"
            pointer.write_text("{}", encoding="utf-8")
            trigger = Setting(
                BoolSettingSpec(), "Map Rendering", "rendering", [], default=False,
                forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("dashboard", True)),),
            )
            target = Setting(BoolSettingSpec(), "Webdashboard", "dashboard", [], default=False)
            app = _build_app(Mock())
            app.settings = Settings_Manager(app.cfg, _DummySettingsApp(pointer, [trigger, target]))
            acl = Mock(spec=Access_Control)
            acl.can.return_value = True
            service = NodeApiService()
            service.set_acl(acl)
            app.settings.update_setting(42, trigger, "true")
            with patch.object(app.settings.app, "resolve_draft_values", wraps=app.settings.app.resolve_draft_values) as resolve:
                entries = service.build_setting_list(app=app, actor_user_id=42)
            self.assertEqual(resolve.call_count, 1)
            restored = NodeSettingList.from_mapping(entries.to_mapping())
            entry = next(setting for setting in restored.settings if setting.key == "rendering")
            self.assertEqual(entry.forced_states, (NodeSettingForcedState("true", "dashboard", "true"),))
            self.assertEqual(restored.pending_change_count, 2)
            payload = entry.to_mapping()
            payload.pop("forced_states")
            self.assertEqual(NodeSettingEntry.from_mapping(payload).forced_states, ())
            for invalid in (None, "rules", [True], [{"when_value": True, "setting_key": "dashboard", "value": "true"}]):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    NodeSettingEntry.from_mapping({**payload, "forced_states": invalid})
            for target_key in ("missing", "rendering"):
                with self.subTest(target_key=target_key), self.assertRaisesRegex(ValueError, "dependency"):
                    replace(restored, settings=tuple(
                        replace(setting, forced_states=(NodeSettingForcedState("true", target_key, "true"),))
                        if setting.key == "rendering" else setting for setting in restored.settings
                    ))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                replace(restored, settings=(*restored.settings, entry))

    def test_build_setting_list_hides_restricted_values(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app: _DummyApp = _build_app(Mock())
            settings_app: _DummySettingsApp = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "Server Name",
                        "server_name",
                        value="Alpha",
                        power_level=Power_Level.user,
                    ),
                    _setting(
                        str,
                        "Admin Password",
                        "admin_password",
                        value="secret",
                        power_level=Power_Level.sudo,
                        is_sensitive=True,
                        do_hide=Power_Level.sudo,
                    ),
                ],
            )
            server_name: Setting[object] | None = settings_app.get_setting("server_name")
            assert server_name is not None
            server_name.group = Minecraft_Setting_Group.computercraft
            _attach_settings(app, settings_app)
            assert app.settings is not None
            app.settings.update_setting(42, server_name, "Beta", remember_input=True)

            users_pointer: Path = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service: NodeApiService = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result: NodeSettingList = service.build_setting_list(app=app, actor_user_id=42)

        self.assertIsInstance(result, NodeSettingList)
        self.assertEqual(result.editable_count, 1)
        self.assertEqual(result.restricted_count, 1)
        self.assertEqual(result.settings[0].label, "Admin Password")
        self.assertTrue(result.settings[0].value_is_hidden)
        self.assertFalse(result.settings[0].can_reveal_hidden_text)
        self.assertEqual(result.settings[0].default_text, "")
        self.assertEqual(result.settings[0].value_text, "REDACTED")
        self.assertEqual(result.settings[0].revealed_value_text, "")
        self.assertEqual(result.settings[0].current_input_value, "")
        self.assertTrue(result.settings[0].allows_blank_input)
        self.assertTrue(result.settings[1].allows_blank_input)
        self.assertEqual(result.settings[1].default_text, "Alpha")
        self.assertEqual(result.settings[1].current_input_value, "Beta")
        self.assertEqual(result.settings[1].recent_inputs, ("Beta",))
        self.assertEqual(result.settings[1].group_id, "computercraft")
        self.assertEqual(result.settings[1].group_label, "ComputerCraft")

    def test_build_setting_list_omits_source_owned_settings(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            visible_setting = _setting(str, "Map", "startup_map", value="gm_flatgrass")
            hidden_setting = Setting(
                StringSettingSpec(),
                "Workshop Collection",
                "workshop_collection_id",
                (),
                default="",
                show_in_settings=False,
            )
            settings_app = _DummySettingsApp(settings_pointer, [visible_setting, hidden_setting])
            _attach_settings(app, settings_app)
            users_pointer = root / "users.json"
            users_pointer.write_text('{"sudo": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result = service.build_setting_list(app=app, actor_user_id=42)
            with self.assertRaises(HTTPException) as raised:
                service._app_operations.resolve_setting(app=app, setting_key="workshop_collection_id")

        self.assertEqual(tuple(setting.key for setting in result.settings), ("startup_map",))
        self.assertEqual(raised.exception.status_code, 404)

    def test_build_setting_list_shows_restricted_values_when_hide_policy_is_disabled(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "Admin Password",
                        "admin_password",
                        value="secret",
                        power_level=Power_Level.sudo,
                        is_sensitive=True,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result = service.build_setting_list(app=app, actor_user_id=42)

        self.assertFalse(result.settings[0].can_edit)
        self.assertFalse(result.settings[0].value_is_hidden)
        self.assertFalse(result.settings[0].can_reveal_hidden_text)
        self.assertEqual(result.settings[0].value_text, "secret")
        self.assertEqual(result.settings[0].default_text, "secret")
        self.assertEqual(result.settings[0].revealed_value_text, "")
        self.assertEqual(result.settings[0].current_input_value, "secret")

    def test_build_setting_list_keeps_hidden_values_obfuscated_for_privileged_users(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "Admin Password",
                        "admin_password",
                        value="secret",
                        power_level=Power_Level.user,
                        is_sensitive=True,
                        do_hide=Power_Level.user,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result = service.build_setting_list(app=app, actor_user_id=42)

        self.assertTrue(result.settings[0].can_edit)
        self.assertTrue(result.settings[0].value_is_hidden)
        self.assertTrue(result.settings[0].can_reveal_hidden_text)
        self.assertEqual(result.settings[0].value_text, "REDACTED")
        self.assertEqual(result.settings[0].revealed_value_text, "secret")
        self.assertEqual(result.settings[0].default_text, "")
        self.assertEqual(result.settings[0].current_input_value, "")

    def test_build_setting_list_supports_reveal_threshold_below_edit_threshold(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "World Seed",
                        "world_seed",
                        value="alpha-seed",
                        power_level=Power_Level.sudo,
                        do_hide=Power_Level.user,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result = service.build_setting_list(app=app, actor_user_id=42)

        self.assertFalse(result.settings[0].can_edit)
        self.assertTrue(result.settings[0].value_is_hidden)
        self.assertTrue(result.settings[0].can_reveal_hidden_text)
        self.assertEqual(result.settings[0].value_text, "Hidden")
        self.assertEqual(result.settings[0].revealed_value_text, "alpha-seed")
        self.assertEqual(result.settings[0].current_input_value, "")

    def test_build_setting_list_prefers_choice_labels_for_value_and_default_text(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        bool,
                        "Auto Pause",
                        "auto_pause",
                        value="true",
                        power_level=Power_Level.user,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            result = service.build_setting_list(app=app, actor_user_id=42)

        self.assertEqual(result.settings[0].value_text, "Enabled")
        self.assertEqual(result.settings[0].default_text, "Enabled")

    def test_build_setting_list_isolates_pending_drafts_per_user(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "Server Name",
                        "server_name",
                        value="Alpha",
                        power_level=Power_Level.user,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42, 84]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            asyncio.run(service.update_setting(app=app, setting_key="server_name", value="Beta", actor_user_id=42))

            actor_a_view = service.build_setting_list(app=app, actor_user_id=42)
            actor_b_view = service.build_setting_list(app=app, actor_user_id=84)

        self.assertTrue(actor_a_view.has_pending_changes)
        self.assertEqual(actor_a_view.pending_change_count, 1)
        self.assertEqual(actor_a_view.required_save_level_name, "user")
        self.assertEqual(actor_a_view.settings[0].current_input_value, "Beta")
        self.assertTrue(actor_a_view.settings[0].has_pending_value)
        self.assertFalse(actor_b_view.has_pending_changes)
        self.assertEqual(actor_b_view.pending_change_count, 0)
        self.assertEqual(actor_b_view.settings[0].current_input_value, "Alpha")
        self.assertFalse(actor_b_view.settings[0].has_pending_value)

    def test_save_settings_persists_only_callers_drafts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        str,
                        "Server Name",
                        "server_name",
                        value="Alpha",
                        power_level=Power_Level.user,
                    ),
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42, 84]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            asyncio.run(service.update_setting(app=app, setting_key="server_name", value="Beta", actor_user_id=42))
            asyncio.run(service.update_setting(app=app, setting_key="server_name", value="Gamma", actor_user_id=84))
            asyncio.run(service.save_settings(app=app, actor_user_id=42))

            actor_a_view = service.build_setting_list(app=app, actor_user_id=42)
            actor_b_view = service.build_setting_list(app=app, actor_user_id=84)

        self.assertEqual(actor_a_view.settings[0].current_input_value, "Beta")
        self.assertFalse(actor_a_view.has_pending_changes)
        self.assertEqual(actor_b_view.settings[0].current_input_value, "Gamma")
        self.assertTrue(actor_b_view.has_pending_changes)

    def test_build_save_list_uses_app_save_entries(self) -> None:
        class _SaveListApp(_DummyApp):
            _save_file_roots: tuple[AppSaveRoot, ...]

            @property
            def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
                return self._save_file_roots

            @property
            def supports_save_delete(self) -> bool:
                return True

        app = cast(_SaveListApp, object.__new__(_SaveListApp))
        app.name = "minecraft_alpha"
        app.friendly = "Minecraft Alpha"
        app._save_file_roots = (
            AppSaveRoot(
                id="world",
                label="Current World",
                path=Path("/tmp/world"),
                mode=AppSaveRootMode.SELF,
                include_files=False,
                include_directories=True,
            ),
        )
        app.list_save_files = Mock(
            return_value=(
                AppSaveEntry(
                    id="world/world",
                    label="world",
                    relative_path="world",
                    root_id="world",
                    root_label="Current World",
                    kind=AppSaveEntryKind.DIRECTORY,
                    size_bytes=0,
                    modified_at=datetime(2026, 5, 28, 12, 0, 0),
                ),
            )
        )
        result = asyncio.run(NodeApiService().storage.build_save_list(app))

        self.assertIsInstance(result, NodeSaveList)
        self.assertEqual(result.roots[0].id, "world")
        self.assertEqual(result.saves[0].kind, "directory")
        self.assertEqual(result.saves[0].size_text, "Directory")
        self.assertTrue(result.saves[0].can_delete)

    def test_build_save_download_response_returns_existing_save_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            save_path = root / "world.zip"
            save_path.write_bytes(b"save-data")
            app = _build_app(Mock())
            app.resolve_save_file = Mock(return_value=save_path)  # type: ignore[method-assign]

            response = asyncio.run(
                NodeApiService().storage.build_save_download_response(
                    app=app,
                    save_id="saves/world.zip",
                )
            )

        assert isinstance(response, FileResponse)
        self.assertEqual(Path(response.path), save_path)
        self.assertEqual(response.filename, "world.zip")

    def test_build_save_download_response_maps_not_running_to_409(self) -> None:
        app = SimpleNamespace(
            name="satisfactory_alpha",
            friendly="Satisfactory",
            download_save_archive=AsyncMock(return_value=None),
            download_save_content=AsyncMock(side_effect=RuntimeError("Satisfactory is not running.")),
        )

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                NodeApiService().storage.build_save_download_response(
                    app=cast(Any, app),
                    save_id="saves/world.sav",
                )
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(str(raised.exception.detail), "Satisfactory is not running.")

    def test_upload_save_path_returns_save_mutation_result(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "incoming.zip"
            source.write_bytes(b"zip-data")
            uploaded = AppSaveEntry(
                id="saves/incoming.zip",
                label="incoming.zip",
                relative_path="incoming.zip",
                root_id="saves",
                root_label="Saves",
                kind=AppSaveEntryKind.FILE,
                size_bytes=8,
                modified_at=datetime(2026, 5, 30, 12, 0, 0),
            )
            app = SimpleNamespace(
                name="factorio_lab",
                friendly="Factorio Lab",
                supports_save_uploads=True,
                upload_save_file_async=AsyncMock(return_value=uploaded),
            )

            result = asyncio.run(
                NodeApiService().storage.upload_save_path(
                    app=cast(Any, app),
                    root_id="saves",
                    source_path=source,
                    upload_name="incoming.zip",
                    actor_user_id=42,
                )
            )

        self.assertIsInstance(result, NodeSaveMutationResult)
        self.assertEqual(result.save.id, "saves/incoming.zip")
        self.assertIn("Uploaded save", result.message)

    def test_upload_save_files_to_inferred_roots_uploads_each_distinct_destination(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_source = root / "server_packages.sii"
            data_source = root / "server_packages.dat"
            config_source.write_bytes(b"package configuration")
            data_source.write_bytes(b"package data")
            config_entry = AppSaveEntry(
                id="server-packages-config/server_packages.sii",
                label="server_packages.sii",
                relative_path="server_packages.sii",
                root_id="server-packages-config",
                root_label="Server packages config (.sii)",
                kind=AppSaveEntryKind.FILE,
                size_bytes=21,
                modified_at=datetime(2026, 5, 30, 12, 0, 0),
            )
            data_entry = AppSaveEntry(
                id="server-packages-data/server_packages.dat",
                label="server_packages.dat",
                relative_path="server_packages.dat",
                root_id="server-packages-data",
                root_label="Server packages data (.dat)",
                kind=AppSaveEntryKind.FILE,
                size_bytes=12,
                modified_at=datetime(2026, 5, 30, 12, 0, 0),
            )
            config_upload = UploadFile(file=BytesIO(), filename="server_packages.sii")
            data_upload = UploadFile(file=BytesIO(), filename="server_packages.dat")
            app = SimpleNamespace(
                name="ets_alpha",
                friendly="ETS2 Alpha",
                supports_save_uploads=True,
                resolve_save_upload_root_id=Mock(
                    side_effect=("server-packages-config", "server-packages-data")
                ),
                validate_save_upload_file=Mock(),
                upload_save_file_async=AsyncMock(side_effect=(config_entry, data_entry)),
            )

            with patch(
                "node_api.storage_service.persist_upload_to_temp",
                new=AsyncMock(side_effect=(config_source, data_source)),
            ):
                result = asyncio.run(
                    NodeApiService().storage.upload_save_files_to_inferred_roots(
                        app=cast(App[App_Config], cast(object, app)),
                        uploads=(config_upload, data_upload),
                        actor_user_id=42,
                    )
                )

        self.assertIsInstance(result, NodeSaveBatchMutationResult)
        self.assertEqual(
            tuple(save.id for save in result.saves),
            ("server-packages-config/server_packages.sii", "server-packages-data/server_packages.dat"),
        )
        app.resolve_save_upload_root_id.assert_has_calls(
            [call("server_packages.sii"), call("server_packages.dat")]
        )
        app.upload_save_file_async.assert_has_awaits(
            [
                call(
                    root_id="server-packages-config",
                    upload_name="server_packages.sii",
                    source_path=config_source,
                ),
                call(
                    root_id="server-packages-data",
                    upload_name="server_packages.dat",
                    source_path=data_source,
                ),
            ]
        )
        app.validate_save_upload_file.assert_has_calls(
            [
                call(
                    root_id="server-packages-config",
                    upload_name="server_packages.sii",
                    source_path=config_source,
                ),
                call(
                    root_id="server-packages-data",
                    upload_name="server_packages.dat",
                    source_path=data_source,
                ),
            ]
        )

    def test_upload_save_files_to_inferred_roots_validates_every_file_before_writing(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_source = root / "server_packages.sii"
            data_source = root / "server_packages.dat"
            config_source.write_bytes(b"package configuration")
            data_source.write_bytes(b"package data")
            app = SimpleNamespace(
                name="ets_alpha",
                friendly="ETS2 Alpha",
                supports_save_uploads=True,
                resolve_save_upload_root_id=Mock(
                    side_effect=("server-packages-config", "server-packages-data")
                ),
                validate_save_upload_file=Mock(side_effect=(None, ValueError("Package data is empty."))),
                upload_save_file_async=AsyncMock(),
            )
            config_upload = UploadFile(file=BytesIO(), filename="server_packages.sii")
            data_upload = UploadFile(file=BytesIO(), filename="server_packages.dat")

            with (
                patch(
                    "node_api.storage_service.persist_upload_to_temp",
                    new=AsyncMock(side_effect=(config_source, data_source)),
                ),
                self.assertRaises(HTTPException) as raised,
            ):
                asyncio.run(
                    NodeApiService().storage.upload_save_files_to_inferred_roots(
                        app=cast(App[App_Config], cast(object, app)),
                        uploads=(config_upload, data_upload),
                        actor_user_id=42,
                    )
                )

        self.assertEqual(raised.exception.status_code, 400)
        app.upload_save_file_async.assert_not_awaited()

    def test_upload_save_files_to_inferred_roots_rejects_duplicate_destinations_before_writing(self) -> None:
        app = SimpleNamespace(
            name="ets_alpha",
            friendly="ETS2 Alpha",
            supports_save_uploads=True,
            resolve_save_upload_root_id=Mock(return_value="server-packages-config"),
        )
        config_upload = UploadFile(file=BytesIO(), filename="server_packages.sii")
        duplicate_upload = UploadFile(file=BytesIO(), filename="server_packages.sii")

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                NodeApiService().storage.upload_save_files_to_inferred_roots(
                    app=cast(App[App_Config], cast(object, app)),
                    uploads=(config_upload, duplicate_upload),
                    actor_user_id=42,
                )
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("Multiple uploads resolve", str(raised.exception.detail))

    def test_upload_save_path_maps_runtime_api_unavailable_to_503(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "incoming.sav"
            source.write_bytes(b"save-data")
            app = SimpleNamespace(
                name="satisfactory_alpha",
                friendly="Satisfactory",
                supports_save_uploads=True,
                upload_save_file_async=AsyncMock(side_effect=RuntimeError("Satisfactory save API is unavailable.")),
            )

            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    NodeApiService().storage.upload_save_path(
                        app=cast(Any, app),
                        root_id="saves",
                        source_path=source,
                        upload_name="incoming.sav",
                        actor_user_id=42,
                    )
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            str(raised.exception.detail),
            "Save upload failed: Satisfactory save API is unavailable.",
        )

    def test_build_blueprint_list_marks_delete_permission_from_owner_and_sudo(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            source = root / "module.sbp"
            source.write_text("module", encoding="utf-8")
            config_source = root / "module.sbpcfg"
            config_source.write_text("config", encoding="utf-8")
            app.upload_blueprint_file(
                session_name="Session Alpha",
                upload_name="module.sbp",
                source_path=source,
                actor_user_id=101,
                config_upload_name="module.sbpcfg",
                config_source_path=config_source,
            )

            service = NodeApiService()
            acl = Mock()
            acl.can = Mock(side_effect=lambda user_id, level: user_id == 999 and level == Power_Level.sudo)
            service.set_acl(cast(Any, acl))

            owner_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=101)
            sudo_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=999)
            other_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=202)

        self.assertTrue(owner_list.blueprints[0].can_delete)
        self.assertTrue(sudo_list.blueprints[0].can_delete)
        self.assertFalse(other_list.blueprints[0].can_delete)
        self.assertEqual(owner_list.blueprints[0].uploaded_by_display_name, "User 101")
        self.assertIsNotNone(owner_list.blueprints[0].config_file)
        config_file = owner_list.blueprints[0].config_file
        assert config_file is not None
        self.assertEqual(config_file.uploaded_by_display_name, "User 101")

    def test_build_blueprint_list_includes_default_session_name(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            cast(Any, app)._players = SimpleNamespace(
                state=SatisfactoryServerState(active_session_name="Session Current")
            )

            result: NodeBlueprintList = NodeApiService().build_blueprint_list(app, actor_user_id=101)
            round_trip = NodeBlueprintList.from_mapping(result.to_mapping())

        self.assertEqual(result.default_session_name, "Shared")
        self.assertEqual(round_trip.default_session_name, "Shared")

    def test_build_blueprint_list_blocks_main_delete_when_config_has_different_owner(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            module_path = root / "blueprints-shared" / "Shared" / "module.sbp"
            config_path = root / "blueprints-shared" / "Shared" / "module.sbpcfg"
            module_path.parent.mkdir(parents=True, exist_ok=True)
            module_path.write_text("module", encoding="utf-8")
            config_path.write_text("config", encoding="utf-8")
            app._blueprint_ownership_store.record_upload(relative_path="Shared/module.sbp", actor_user_id=101)
            app._blueprint_ownership_store.record_upload(relative_path="Shared/module.sbpcfg", actor_user_id=202)

            service = NodeApiService()
            acl = Mock()
            acl.can = Mock(side_effect=lambda user_id, level: user_id == 999 and level == Power_Level.sudo)
            service.set_acl(cast(Any, acl))

            owner_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=101)
            sudo_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=999)

        self.assertFalse(owner_list.blueprints[0].can_delete)
        self.assertIsNotNone(owner_list.blueprints[0].config_file)
        config_file = owner_list.blueprints[0].config_file
        assert config_file is not None
        self.assertFalse(config_file.can_delete)
        self.assertTrue(sudo_list.blueprints[0].can_delete)

    def test_build_blueprint_list_tolerates_legacy_blueprint_filenames(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            legacy_path = root / "blueprints-shared" / "Shared" / "Legacy .sbp"
            legacy_path.parent.mkdir(parents=True, exist_ok=True)
            legacy_path.write_text("module", encoding="utf-8")

            service = NodeApiService()
            acl = Mock()
            acl.can = Mock(side_effect=lambda user_id, level: user_id == 999 and level == Power_Level.sudo)
            service.set_acl(cast(Any, acl))

            user_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=101)
            sudo_list: NodeBlueprintList = service.build_blueprint_list(app, actor_user_id=999)

        self.assertEqual(user_list.blueprints[0].relative_path, "Shared/Legacy .sbp")
        self.assertFalse(user_list.blueprints[0].can_delete)
        self.assertTrue(sudo_list.blueprints[0].can_delete)

    def test_upload_blueprint_path_rejects_config_only_upload(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            config_source = root / "module.sbpcfg"
            config_source.write_text("config", encoding="utf-8")

            with self.assertRaises(HTTPException) as raised:
                NodeApiService().upload_blueprint_path(
                    app=app,
                    session_name="Session Alpha",
                    source_path=config_source,
                    upload_name="module.sbpcfg",
                    actor_user_id=101,
                )

        self.assertEqual(raised.exception.status_code, 400)

    def test_upload_and_delete_blueprint_path_return_mutation_results(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_blueprint_app(root)
            source = root / "module.sbp"
            source.write_text("module", encoding="utf-8")
            config_source = root / "module.sbpcfg"
            config_source.write_text("config", encoding="utf-8")
            service = NodeApiService()
            acl = Mock()
            acl.can = Mock(side_effect=lambda user_id, level: user_id == 999 and level == Power_Level.sudo)
            service.set_acl(cast(Any, acl))

            uploaded: NodeBlueprintMutationResult = service.upload_blueprint_path(
                app=app,
                session_name="Session Alpha",
                source_path=source,
                upload_name="module.sbp",
                actor_user_id=101,
                config_source_path=config_source,
                config_upload_name="module.sbpcfg",
            )

            with self.assertRaises(Exception) as raised:
                service.delete_blueprint_file(
                    app=app,
                    blueprint_id=uploaded.blueprint.id,
                    actor_user_id=202,
                )

            deleted: NodeBlueprintMutationResult = service.delete_blueprint_file(
                app=app,
                blueprint_id=uploaded.blueprint.id,
                actor_user_id=999,
            )

        self.assertIsInstance(uploaded, NodeBlueprintMutationResult)
        self.assertEqual(uploaded.blueprint.relative_path, "Shared/module.sbp")
        self.assertIsNotNone(uploaded.blueprint.config_file)
        self.assertIn("Uploaded blueprint", uploaded.message)
        self.assertIn("with config", uploaded.message)
        self.assertEqual(getattr(raised.exception, "status_code"), 403)
        self.assertIsInstance(deleted, NodeBlueprintMutationResult)
        self.assertEqual(deleted.blueprint.id, uploaded.blueprint.id)
        self.assertIn("Deleted blueprint", deleted.message)

    def test_upload_mod_path_preserves_upload_filename_for_manager(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "node-upload.tmp"
            source.write_bytes(b"mod-data")
            mods_dir = root / "mods"
            mods_dir.mkdir()
            installed_path = mods_dir / "CoolMod.jar"
            installed_path.write_bytes(b"mod-data")
            installed = _TestMod(Mod_Config(name=installed_path.name, directory=mods_dir))
            manager = Mock()
            manager.reload_mods = AsyncMock()

            async def add_mod(
                path: Path,
                *,
                atomic: bool = True,
                placement: ModPlacement = ModPlacement.SERVER_ENABLED,
            ) -> Mod:
                self.assertTrue(atomic)
                self.assertIs(placement, ModPlacement.SERVER_ENABLED)
                self.assertEqual(path.name, "CoolMod.jar")
                self.assertTrue(path.exists())
                return installed

            manager.add = AsyncMock(side_effect=add_mod)
            app = _build_app(manager)

            result = asyncio.run(
                NodeApiService().upload_mod_path(
                    app=app,
                    source_path=source,
                    upload_name="CoolMod.jar",
                    actor_user_id=42,
                )
            )

        self.assertIsInstance(result, NodeModUploadResult)
        self.assertEqual(result.mod.name, "CoolMod.jar")
        self.assertIn("Uploaded mod", result.message)
        manager.reload_mods.assert_awaited_once()
        manager.add.assert_awaited_once()

    def test_upload_mod_paths_supports_multiple_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first_source = root / "node-upload-1.tmp"
            second_source = root / "node-upload-2.tmp"
            first_source.write_bytes(b"mod-data-1")
            second_source.write_bytes(b"mod-data-2")
            mods_dir = root / "mods"
            mods_dir.mkdir()
            first_installed_path = mods_dir / "CoolMod.jar"
            second_installed_path = mods_dir / "AddonPack.zip"
            first_installed_path.write_bytes(b"mod-data-1")
            second_installed_path.write_bytes(b"mod-data-2")
            installed_mods = {
                "CoolMod.jar": _TestMod(Mod_Config(name=first_installed_path.name, directory=mods_dir)),
                "AddonPack.zip": _TestMod(Mod_Config(name=second_installed_path.name, directory=mods_dir)),
            }
            manager = Mock()
            manager.reload_mods = AsyncMock()
            added_names: list[str] = []

            async def add_mod(
                path: Path,
                *,
                atomic: bool = True,
                placement: ModPlacement = ModPlacement.SERVER_ENABLED,
            ) -> Mod:
                self.assertTrue(atomic)
                self.assertIs(placement, ModPlacement.SERVER_ENABLED)
                self.assertTrue(path.exists())
                added_names.append(path.name)
                return installed_mods[path.name]

            manager.add = AsyncMock(side_effect=add_mod)
            app = _build_app(manager)

            result = asyncio.run(
                NodeApiService().upload_mod_paths(
                    app=app,
                    upload_sources=(
                        NodeModUploadSource(source_path=first_source, upload_name="CoolMod.jar"),
                        NodeModUploadSource(source_path=second_source, upload_name="AddonPack.zip"),
                    ),
                    actor_user_id=42,
                )
            )

        self.assertIsInstance(result, NodeModUploadBatchResult)
        self.assertEqual(tuple(mod.name for mod in result.mods), ("CoolMod.jar", "AddonPack.zip"))
        self.assertIn("Uploaded 2 mods", result.message)
        self.assertEqual(added_names, ["CoolMod.jar", "AddonPack.zip"])
        manager.reload_mods.assert_awaited_once()
        self.assertEqual(manager.add.await_count, 2)

    def test_mod_portal_install_request_deduplicates_selected_mod_ids(self) -> None:
        request = NodeModPortalInstallRequest.model_validate(
            {
                "url": "https://mods.factorio.com/mod/root",
                "selected_mod_ids": ["root", "dep-one", "dep-one"],
                "version": " 1.2.3 ",
            }
        )

        self.assertEqual(request.selected_mod_ids, ("root", "dep-one"))
        self.assertEqual(request.version, "1.2.3")

    def test_mod_update_request_normalises_blank_version(self) -> None:
        request = NodeModUpdateRequest.model_validate({"version": " "})

        self.assertIsNone(request.version)

    def test_mod_portal_version_list_round_trips_mapping(self) -> None:
        versions = NodeModPortalVersionList.from_mapping(
            {
                "app_name": "factorio_lab",
                "app_friendly": "Factorio Lab",
                "node": "erin",
                "url": "https://mods.factorio.com/mod/root",
                "game_version": "2.0.68",
                "versions": [
                    {
                        "version": "2.1.0",
                        "file_name": "root_2.1.0.zip",
                        "released_at": "2026-02-01T00:00:00.000000Z",
                        "factorio_version": "2.0",
                    }
                ],
            }
        )

        self.assertEqual(
            versions.versions,
            (
                NodeModPortalVersionEntry(
                    version="2.1.0",
                    file_name="root_2.1.0.zip",
                    released_at="2026-02-01T00:00:00.000000Z",
                    factorio_version="2.0",
                ),
            ),
        )
        self.assertEqual(versions.to_mapping()["game_version"], "2.0.68")

    def test_install_mod_from_link_uses_configured_factorio_version_when_undetected(self) -> None:
        manager = Mock()
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            directory=Path("."),
            mods=manager,
            has_mod_manager=manager,
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
                version=AppVersion(main="2.0.68"),
            ),
            detect_installed_version=Mock(return_value=None),
        )

        async def fake_download(
            *,
            page_url: str,
            destination_dir: Path,
            factorio_version: AppVersion | None,
            credentials: object,
            selected_mod_ids: tuple[str, ...] | None,
            requested_mod_version: str | None,
        ) -> tuple[FactorioModPortalDownload, ...]:
            del credentials, selected_mod_ids
            archive_path = destination_dir / "root_1.2.3.zip"
            archive_path.write_bytes(b"downloaded")
            self.assertEqual(page_url, "https://mods.factorio.com/mod/root")
            self.assertEqual(factorio_version, AppVersion(main="2.0.68"))
            self.assertEqual(requested_mod_version, "1.2.3")
            return (
                FactorioModPortalDownload(
                    mod_id="root",
                    page_url=page_url,
                    file_name="root_1.2.3.zip",
                    version="1.2.3",
                    archive_path=archive_path,
                ),
            )

        expected = NodeModUploadBatchResult(
            app_name="factorio_lab",
            app_friendly="Factorio Lab",
            node="erin",
            message="Uploaded 1 mod.",
            mods=(),
        )
        service = NodeApiService()
        with (
            patch(
                "apps.factorio.node_api.factorio_mod_portal_credentials_from_server_settings",
                return_value=Mock(),
            ),
            patch(
                "apps.factorio.node_api.download_factorio_mods_from_portal",
                new=AsyncMock(side_effect=fake_download),
            ),
            patch.object(service, "upload_mod_paths", new=AsyncMock(return_value=expected)) as upload,
        ):
            result = asyncio.run(
                service.install_mod_from_link(
                    app=cast(App[Any], cast(object, app)),
                    url="https://mods.factorio.com/mod/root",
                    actor_user_id=42,
                    version="1.2.3",
                )
            )

        self.assertEqual(result, expected)
        upload.assert_awaited_once()

    def test_list_installed_mod_versions_uses_current_factorio_version(self) -> None:
        mod = Mock()
        mod.name = "root_1.0.0.zip"
        mod.friendly = "Root Mod"
        mod.cfg = Mod_Config(
            name="root_1.0.0.zip",
            directory=Path("."),
            mod_pages=(ModPageLink(name="Factorio Mods", url="https://mods.factorio.com/mod/root"),),
        )
        manager = Mock()
        manager.reload_mods = AsyncMock()
        manager.get.return_value = mod
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            directory=Path("."),
            mods=manager,
            has_mod_manager=manager,
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
                version=AppVersion(main="1.1.107"),
            ),
            detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
        )

        async def fake_versions(
            *,
            page_url: str,
            factorio_version: AppVersion | None,
        ) -> tuple[FactorioModPortalReleaseOption, ...]:
            self.assertEqual(page_url, "https://mods.factorio.com/mod/root")
            self.assertEqual(factorio_version, AppVersion(main="2.0.68"))
            return (
                FactorioModPortalReleaseOption(
                    version="2.1.0",
                    file_name="root_2.1.0.zip",
                    released_at="2026-02-01T00:00:00.000000Z",
                    factorio_version="2.0",
                ),
            )

        with patch(
            "apps.factorio.node_api.list_factorio_mod_portal_release_options",
            new=AsyncMock(side_effect=fake_versions),
        ):
            result = asyncio.run(
                NodeApiService().list_installed_mod_versions(
                    app=cast(App[Any], cast(object, app)),
                    mod_name="root_1.0.0.zip",
                )
            )

        manager.reload_mods.assert_awaited_once()
        manager.get.assert_called_once_with("root_1.0.0.zip")
        self.assertEqual(result.game_version, "2.0.68")
        self.assertEqual(tuple(version.version for version in result.versions), ("2.1.0",))

    def test_resolve_mod_link_dependencies_marks_installed_dependencies(self) -> None:
        installed_mod = Mock()
        installed_mod.native_metadata_id.return_value = "dep-installed"
        manager = Mock()
        manager.list_mods.return_value = (installed_mod,)
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            directory=Path("."),
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
                version=AppVersion(main="2.0.68"),
            ),
            mods=manager,
            has_mod_manager=manager,
            detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
        )
        resolution = FactorioModPortalResolution(
            requested_mod_id="root",
            candidates=(
                FactorioModPortalCandidate(
                    mod_id="root",
                    title="Root Mod",
                    page_url="https://mods.factorio.com/mod/root",
                    file_name="root_1.0.0.zip",
                    version="1.0.0",
                    required_by=(),
                    dependency_ids=("dep-new", "dep-installed"),
                ),
                FactorioModPortalCandidate(
                    mod_id="dep-new",
                    title="New Dependency",
                    page_url="https://mods.factorio.com/mod/dep-new",
                    file_name="dep-new_1.0.0.zip",
                    version="1.0.0",
                    required_by=("root",),
                    dependency_ids=(),
                ),
                FactorioModPortalCandidate(
                    mod_id="dep-installed",
                    title="Installed Dependency",
                    page_url="https://mods.factorio.com/mod/dep-installed",
                    file_name="dep-installed_1.0.0.zip",
                    version="1.0.0",
                    required_by=("root",),
                    dependency_ids=(),
                ),
            ),
        )

        with patch(
            "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
            new=AsyncMock(return_value=resolution),
        ):
            result = asyncio.run(
                NodeApiService().resolve_mod_link_dependencies(
                    app=cast(App[Any], cast(object, app)),
                    url="https://mods.factorio.com/mod/root",
                )
            )

        self.assertIsInstance(result, NodeModPortalResolveResult)
        self.assertEqual(
            tuple(entry.mod_id for entry in result.dependencies),
            ("root", "dep-new", "dep-installed"),
        )
        self.assertEqual(
            tuple(entry.selected_by_default for entry in result.dependencies),
            (True, True, False),
        )
        self.assertEqual(
            tuple(entry.installed for entry in result.dependencies),
            (False, False, True),
        )
        self.assertTrue(result.dependencies[0].is_root)
        self.assertEqual(result.dependencies[0].dependency_mod_ids, ("dep-new", "dep-installed"))
        self.assertEqual(result.dependencies[1].parent_mod_ids, ("root",))

    def test_resolve_mod_link_dependencies_marks_vanilla_dependencies_installed(
        self,
    ) -> None:
        manager = Mock()
        manager.list_mods.return_value = ()
        with TemporaryDirectory() as temp_dir:
            root_dir = Path(temp_dir)
            vanilla_dir = root_dir / "data" / "space-age"
            vanilla_dir.mkdir(parents=True)
            (vanilla_dir / "info.json").write_text(
                json.dumps({"name": "space-age", "title": "Space Age", "version": "2.1.9"}),
                encoding="utf-8",
            )
            app = SimpleNamespace(
                name="factorio_lab",
                friendly="Factorio Lab",
                scope="factorio",
                directory=root_dir,
                cfg=App_Config(
                    name="factorio_lab",
                    instance_key="lab",
                    friendly_name="Factorio Lab",
                    directory=root_dir,
                    apps_dir=root_dir,
                    scope="factorio",
                    version=AppVersion(main="2.1.9"),
                ),
                mods=manager,
                has_mod_manager=manager,
                detect_installed_version=Mock(return_value=AppVersion(main="2.1.9")),
            )
            resolution = FactorioModPortalResolution(
                requested_mod_id="root",
                candidates=(
                    FactorioModPortalCandidate(
                        mod_id="root",
                        title="Root Mod",
                        page_url="https://mods.factorio.com/mod/root",
                        file_name="root_1.0.0.zip",
                        version="1.0.0",
                        required_by=(),
                        dependency_ids=("space-age",),
                    ),
                    FactorioModPortalCandidate(
                        mod_id="space-age",
                        title="[reserved]",
                        page_url="https://mods.factorio.com/mod/space-age",
                        file_name="space-age_2.1.9.zip",
                        version="2.1.9",
                        required_by=("root",),
                        dependency_ids=(),
                    ),
                ),
            )

            with patch(
                "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
                new=AsyncMock(return_value=resolution),
            ):
                result = asyncio.run(
                    NodeApiService().resolve_mod_link_dependencies(
                        app=cast(App[Any], cast(object, app)),
                        url="https://mods.factorio.com/mod/root",
                    )
                )

        self.assertEqual(tuple(entry.mod_id for entry in result.dependencies), ("root", "space-age"))
        self.assertEqual(result.dependencies[1].title, "Space Age")
        self.assertFalse(result.dependencies[1].selected_by_default)
        self.assertTrue(result.dependencies[1].installed)

    def test_check_mod_update_reports_available_factorio_release(self) -> None:
        class _FactorioTestMod(_TestMod):
            def native_metadata_id(self) -> str:
                return "root"

        mod = _FactorioTestMod(
            Mod_Config(
                name="root_1.0.0.zip",
                directory=Path("."),
                version="1.0.0",
            ),
            nice_name="Root Mod",
        )
        manager = Mock()
        manager.reload_mods = AsyncMock()
        manager.get.return_value = mod
        manager.list_mods.return_value = (mod,)
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            directory=Path("."),
            mods=manager,
            has_mod_manager=manager,
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
                version=AppVersion(main="2.0.68"),
            ),
            detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
        )
        resolution = FactorioModPortalResolution(
            requested_mod_id="root",
            candidates=(
                FactorioModPortalCandidate(
                    mod_id="root",
                    title="Root Mod",
                    page_url="https://mods.factorio.com/mod/root",
                    file_name="root_1.1.0.zip",
                    version="1.1.0",
                    required_by=(),
                    dependency_ids=(),
                ),
            ),
        )

        with patch(
            "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
            new=AsyncMock(return_value=resolution),
        ) as resolve:
            result = asyncio.run(
                NodeApiService().check_mod_update(
                    app=cast(App[Any], cast(object, app)),
                    mod_name="root_1.0.0.zip",
                    version="1.1.0",
                )
            )

        manager.reload_mods.assert_awaited_once()
        manager.get.assert_called_once_with("root_1.0.0.zip")
        resolve.assert_awaited_once_with(
            page_url="https://mods.factorio.com/mod/root",
            factorio_version=AppVersion(main="2.0.68"),
            requested_mod_version="1.1.0",
        )
        self.assertEqual(result.status, NodeModUpdateStatus.UPDATE_AVAILABLE)
        self.assertEqual(result.current_version, "1.0.0")
        self.assertEqual(result.latest_version, "1.1.0")
        self.assertIn("1.0.0 -> 1.1.0", result.message)

    def test_check_mod_update_treats_vanilla_factorio_dependency_as_current(
        self,
    ) -> None:
        class _FactorioTestMod(_TestMod):
            def native_metadata_id(self) -> str:
                return "root"

        with TemporaryDirectory() as temp_dir:
            root_dir = Path(temp_dir)
            vanilla_dir = root_dir / "data" / "space-age"
            vanilla_dir.mkdir(parents=True)
            (vanilla_dir / "info.json").write_text(
                json.dumps({"name": "space-age", "title": "Space Age", "version": "2.1.9"}),
                encoding="utf-8",
            )
            mod = _FactorioTestMod(
                Mod_Config(
                    name="root_1.0.0.zip",
                    directory=root_dir / "mods",
                    version="1.0.0",
                ),
                nice_name="Root Mod",
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.list_mods.return_value = (mod,)
            app = SimpleNamespace(
                name="factorio_lab",
                friendly="Factorio Lab",
                scope="factorio",
                directory=root_dir,
                mods=manager,
                has_mod_manager=manager,
                cfg=App_Config(
                    name="factorio_lab",
                    instance_key="lab",
                    friendly_name="Factorio Lab",
                    directory=root_dir,
                    apps_dir=root_dir,
                    scope="factorio",
                    version=AppVersion(main="2.1.9"),
                ),
                detect_installed_version=Mock(return_value=AppVersion(main="2.1.9")),
            )
            resolution = FactorioModPortalResolution(
                requested_mod_id="root",
                candidates=(
                    FactorioModPortalCandidate(
                        mod_id="root",
                        title="Root Mod",
                        page_url="https://mods.factorio.com/mod/root",
                        file_name="root_1.1.0.zip",
                        version="1.1.0",
                        required_by=(),
                        dependency_ids=("space-age",),
                    ),
                    FactorioModPortalCandidate(
                        mod_id="space-age",
                        title="[reserved]",
                        page_url="https://mods.factorio.com/mod/space-age",
                        file_name="space-age_2.1.9.zip",
                        version="2.1.9",
                        required_by=("root",),
                        dependency_ids=(),
                    ),
                ),
            )

            with patch(
                "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
                new=AsyncMock(return_value=resolution),
            ):
                result = asyncio.run(
                    NodeApiService().check_mod_update(
                        app=cast(App[Any], cast(object, app)),
                        mod_name="root_1.0.0.zip",
                    )
                )

        self.assertEqual(
            tuple(dependency.mod_id for dependency in result.dependencies),
            ("space-age",),
        )
        self.assertEqual(result.dependencies[0].title, "Space Age")
        self.assertEqual(result.dependencies[0].action, NodeModUpdateDependencyAction.CURRENT)
        self.assertEqual(result.dependencies[0].current_version, "2.1.9")

    def test_update_mod_replaces_enabled_factorio_mod_with_latest_release(self) -> None:
        class _FactorioTestMod(_TestMod):
            def native_metadata_id(self) -> str:
                return "root"

        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "mods"
            mods_dir.mkdir()
            old_path = mods_dir / "root_1.0.0.zip"
            old_path.write_bytes(b"old")
            latest_path = mods_dir / "root_1.1.0.zip"
            latest_path.write_bytes(b"new")
            old_mod = _FactorioTestMod(
                Mod_Config(
                    name=old_path.name,
                    directory=mods_dir,
                    version="1.0.0",
                ),
                nice_name="Root Mod",
            )
            updated_mod = _FactorioTestMod(
                Mod_Config(
                    name=latest_path.name,
                    directory=mods_dir,
                    version="1.1.0",
                ),
                nice_name="Root Mod",
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = old_mod
            manager.list_mods.return_value = (old_mod,)
            manager.remove = AsyncMock(return_value=old_mod)
            manager.add = AsyncMock(return_value=updated_mod)
            app = SimpleNamespace(
                name="factorio_lab",
                friendly="Factorio Lab",
                scope="factorio",
                directory=Path("."),
                mods=manager,
                has_mod_manager=manager,
                cfg=App_Config(
                    name="factorio_lab",
                    instance_key="lab",
                    friendly_name="Factorio Lab",
                    directory=Path("."),
                    apps_dir=Path("."),
                    scope="factorio",
                    version=AppVersion(main="2.0.68"),
                ),
                detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
                check_running=Mock(return_value=False),
                invalidate_client_pack_content=Mock(),
            )
            resolution = FactorioModPortalResolution(
                requested_mod_id="root",
                candidates=(
                    FactorioModPortalCandidate(
                        mod_id="root",
                        title="Root Mod",
                        page_url="https://mods.factorio.com/mod/root",
                        file_name="root_1.1.0.zip",
                        version="1.1.0",
                        required_by=(),
                        dependency_ids=(),
                    ),
                ),
            )

            async def fake_download(
                *,
                page_url: str,
                destination_dir: Path,
                factorio_version: AppVersion | None,
                credentials: object,
                selected_mod_ids: tuple[str, ...],
                requested_mod_version: str | None,
            ) -> tuple[FactorioModPortalDownload, ...]:
                del credentials
                archive_path = destination_dir / "root_1.1.0.zip"
                archive_path.write_bytes(b"downloaded")
                self.assertEqual(page_url, "https://mods.factorio.com/mod/root")
                self.assertEqual(factorio_version, AppVersion(main="2.0.68"))
                self.assertEqual(selected_mod_ids, ("root",))
                self.assertEqual(requested_mod_version, "1.1.0")
                return (
                    FactorioModPortalDownload(
                        mod_id="root",
                        page_url=page_url,
                        file_name="root_1.1.0.zip",
                        version="1.1.0",
                        archive_path=archive_path,
                    ),
                )

            with (
                patch(
                    "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
                    new=AsyncMock(return_value=resolution),
                ),
                patch(
                    "apps.factorio.node_api.factorio_mod_portal_credentials_from_server_settings",
                    return_value=Mock(),
                ),
                patch(
                    "apps.factorio.node_api.download_factorio_mods_from_portal",
                    new=AsyncMock(side_effect=fake_download),
                ),
            ):
                result = asyncio.run(
                    NodeApiService().update_mod(
                        app=cast(App[Any], cast(object, app)),
                        mod_name=old_path.name,
                        actor_user_id=42,
                        version="1.1.0",
                    )
                )

            manager.remove.assert_awaited_once_with(old_mod, override_coremod=False)
            add_kwargs = manager.add.await_args.kwargs
            self.assertEqual(add_kwargs["placement"], ModPlacement.SERVER_ENABLED)
            self.assertTrue(str(manager.add.await_args.args[0]).endswith("root_1.1.0.zip"))
            self.assertEqual(tuple(mod.name for mod in result.mods), ("root_1.1.0.zip",))
            self.assertIn("1.0.0 to 1.1.0", result.message)

    def test_update_mod_installs_and_updates_required_factorio_dependencies(
        self,
    ) -> None:
        class _FactorioTestMod(_TestMod):
            def __init__(self, cfg: Mod_Config, *, native_id: str, nice_name: str) -> None:
                super().__init__(cfg, nice_name=nice_name)
                self._native_id = native_id

            def native_metadata_id(self) -> str:
                return self._native_id

        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "mods"
            mods_dir.mkdir()
            old_root_path = mods_dir / "root_1.0.0.zip"
            old_root_path.write_bytes(b"old-root")
            old_dependency_path = mods_dir / "dep-old_1.0.0.zip"
            old_dependency_path.write_bytes(b"old-dependency")
            old_root = _FactorioTestMod(
                Mod_Config(
                    name=old_root_path.name,
                    directory=mods_dir,
                    version="1.0.0",
                ),
                native_id="root",
                nice_name="Root Mod",
            )
            old_dependency = _FactorioTestMod(
                Mod_Config(
                    name=old_dependency_path.name,
                    directory=mods_dir,
                    version="1.0.0",
                ),
                native_id="dep-old",
                nice_name="Old Dependency",
            )
            updated_root = _FactorioTestMod(
                Mod_Config(
                    name="root_1.1.0.zip",
                    directory=mods_dir,
                    version="1.1.0",
                ),
                native_id="root",
                nice_name="Root Mod",
            )
            new_dependency = _FactorioTestMod(
                Mod_Config(
                    name="dep-new_1.0.0.zip",
                    directory=mods_dir,
                    version="1.0.0",
                ),
                native_id="dep-new",
                nice_name="New Dependency",
            )
            updated_dependency = _FactorioTestMod(
                Mod_Config(
                    name="dep-old_2.0.0.zip",
                    directory=mods_dir,
                    version="2.0.0",
                ),
                native_id="dep-old",
                nice_name="Old Dependency",
            )
            installed_by_name = {
                old_root.name: old_root,
                old_dependency.name: old_dependency,
            }
            added_by_name = {
                updated_root.name: updated_root,
                new_dependency.name: new_dependency,
                updated_dependency.name: updated_dependency,
            }
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.side_effect = lambda name: installed_by_name.get(name)
            manager.list_mods.return_value = (old_root, old_dependency)
            manager.remove = AsyncMock()

            async def add_mod(
                archive_path: Path,
                *,
                atomic: bool,
                placement: ModPlacement,
            ) -> _FactorioTestMod:
                self.assertTrue(atomic)
                self.assertIs(placement, ModPlacement.SERVER_ENABLED)
                return added_by_name[archive_path.name]

            manager.add = AsyncMock(side_effect=add_mod)
            app = SimpleNamespace(
                name="factorio_lab",
                friendly="Factorio Lab",
                scope="factorio",
                directory=Path("."),
                mods=manager,
                has_mod_manager=manager,
                cfg=App_Config(
                    name="factorio_lab",
                    instance_key="lab",
                    friendly_name="Factorio Lab",
                    directory=Path("."),
                    apps_dir=Path("."),
                    scope="factorio",
                    version=AppVersion(main="2.0.68"),
                ),
                detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
                check_running=Mock(return_value=False),
                invalidate_client_pack_content=Mock(),
            )
            resolution = FactorioModPortalResolution(
                requested_mod_id="root",
                candidates=(
                    FactorioModPortalCandidate(
                        mod_id="root",
                        title="Root Mod",
                        page_url="https://mods.factorio.com/mod/root",
                        file_name="root_1.1.0.zip",
                        version="1.1.0",
                        required_by=(),
                        dependency_ids=("dep-new", "dep-old"),
                    ),
                    FactorioModPortalCandidate(
                        mod_id="dep-new",
                        title="New Dependency",
                        page_url="https://mods.factorio.com/mod/dep-new",
                        file_name="dep-new_1.0.0.zip",
                        version="1.0.0",
                        required_by=("root",),
                        dependency_ids=(),
                    ),
                    FactorioModPortalCandidate(
                        mod_id="dep-old",
                        title="Old Dependency",
                        page_url="https://mods.factorio.com/mod/dep-old",
                        file_name="dep-old_2.0.0.zip",
                        version="2.0.0",
                        required_by=("root",),
                        dependency_ids=(),
                    ),
                ),
            )

            async def fake_download(
                *,
                page_url: str,
                destination_dir: Path,
                factorio_version: AppVersion | None,
                credentials: object,
                selected_mod_ids: tuple[str, ...],
                requested_mod_version: str | None,
            ) -> tuple[FactorioModPortalDownload, ...]:
                del credentials
                self.assertEqual(page_url, "https://mods.factorio.com/mod/root")
                self.assertEqual(factorio_version, AppVersion(main="2.0.68"))
                self.assertEqual(selected_mod_ids, ("root", "dep-new", "dep-old"))
                self.assertIsNone(requested_mod_version)
                file_names_by_id = {
                    "root": "root_1.1.0.zip",
                    "dep-new": "dep-new_1.0.0.zip",
                    "dep-old": "dep-old_2.0.0.zip",
                }
                versions_by_id = {
                    "root": "1.1.0",
                    "dep-new": "1.0.0",
                    "dep-old": "2.0.0",
                }
                downloads: list[FactorioModPortalDownload] = []
                for mod_id in selected_mod_ids:
                    archive_path = destination_dir / file_names_by_id[mod_id]
                    archive_path.write_bytes(b"downloaded")
                    downloads.append(
                        FactorioModPortalDownload(
                            mod_id=mod_id,
                            page_url=f"https://mods.factorio.com/mod/{mod_id}",
                            file_name=file_names_by_id[mod_id],
                            version=versions_by_id[mod_id],
                            archive_path=archive_path,
                        )
                    )
                return tuple(downloads)

            with (
                patch(
                    "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
                    new=AsyncMock(return_value=resolution),
                ),
                patch(
                    "apps.factorio.node_api.factorio_mod_portal_credentials_from_server_settings",
                    return_value=Mock(),
                ),
                patch(
                    "apps.factorio.node_api.download_factorio_mods_from_portal",
                    new=AsyncMock(side_effect=fake_download),
                ),
            ):
                result = asyncio.run(
                    NodeApiService().update_mod(
                        app=cast(App[Any], cast(object, app)),
                        mod_name=old_root_path.name,
                        actor_user_id=42,
                    )
                )

            self.assertEqual(
                [await_call.args[0] for await_call in manager.remove.await_args_list],
                [old_root, old_dependency],
            )
            self.assertEqual(manager.add.await_count, 3)
            self.assertEqual(
                tuple(mod.name for mod in result.mods),
                ("root_1.1.0.zip", "dep-new_1.0.0.zip", "dep-old_2.0.0.zip"),
            )
            self.assertIn("Updated 2 required dependencies", result.message)

    def test_update_mod_rejects_blocked_factorio_dependency(self) -> None:
        class _FactorioTestMod(_TestMod):
            def __init__(self, cfg: Mod_Config, *, native_id: str, nice_name: str) -> None:
                super().__init__(cfg, nice_name=nice_name)
                self._native_id = native_id

            def native_metadata_id(self) -> str:
                return self._native_id

        old_root = _FactorioTestMod(
            Mod_Config(
                name="root_1.0.0.zip",
                directory=Path("."),
                version="1.0.0",
            ),
            native_id="root",
            nice_name="Root Mod",
        )
        disabled_dependency = _FactorioTestMod(
            Mod_Config(
                name="dep_1.0.0.zip",
                directory=Path("."),
                placement=ModPlacement.SERVER_DISABLED,
                version="1.0.0",
            ),
            native_id="dep",
            nice_name="Dependency",
        )
        manager = Mock()
        manager.reload_mods = AsyncMock()
        manager.get.return_value = old_root
        manager.list_mods.return_value = (old_root, disabled_dependency)
        manager.remove = AsyncMock()
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            directory=Path("."),
            mods=manager,
            has_mod_manager=manager,
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
                version=AppVersion(main="2.0.68"),
            ),
            detect_installed_version=Mock(return_value=AppVersion(main="2.0.68")),
            check_running=Mock(return_value=False),
        )
        resolution = FactorioModPortalResolution(
            requested_mod_id="root",
            candidates=(
                FactorioModPortalCandidate(
                    mod_id="root",
                    title="Root Mod",
                    page_url="https://mods.factorio.com/mod/root",
                    file_name="root_1.1.0.zip",
                    version="1.1.0",
                    required_by=(),
                    dependency_ids=("dep",),
                ),
                FactorioModPortalCandidate(
                    mod_id="dep",
                    title="Dependency",
                    page_url="https://mods.factorio.com/mod/dep",
                    file_name="dep_1.0.0.zip",
                    version="1.0.0",
                    required_by=("root",),
                    dependency_ids=(),
                ),
            ),
        )

        with (
            patch(
                "apps.factorio.node_api.resolve_factorio_mod_portal_candidates",
                new=AsyncMock(return_value=resolution),
            ),
            patch("apps.factorio.node_api.factorio_mod_portal_credentials_from_server_settings") as credentials,
        ):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    NodeApiService().update_mod(
                        app=cast(App[Any], cast(object, app)),
                        mod_name="root_1.0.0.zip",
                        actor_user_id=42,
                    )
                )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("required dependencies are blocked", str(raised.exception.detail))
        manager.remove.assert_not_awaited()
        credentials.assert_not_called()

    def test_update_mod_rejects_disabled_factorio_mods(self) -> None:
        mod = _TestMod(
            Mod_Config(
                name="root_1.0.0.zip",
                directory=Path("."),
                placement=ModPlacement.SERVER_DISABLED,
                version="1.0.0",
            ),
            nice_name="Root Mod",
        )
        manager = Mock()
        manager.reload_mods = AsyncMock()
        manager.get.return_value = mod
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            scope="factorio",
            mods=manager,
            has_mod_manager=manager,
            cfg=App_Config(
                name="factorio_lab",
                instance_key="lab",
                friendly_name="Factorio Lab",
                directory=Path("."),
                apps_dir=Path("."),
                scope="factorio",
            ),
            check_running=Mock(return_value=False),
        )

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                NodeApiService().update_mod(
                    app=cast(App[Any], cast(object, app)),
                    mod_name="root_1.0.0.zip",
                    actor_user_id=42,
                )
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("Only enabled mods", str(raised.exception.detail))
        manager.reload_mods.assert_awaited_once()

    def test_upload_mod_path_passes_client_only_placement_to_manager(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "upload.tmp"
            source.write_bytes(b"client-mod")
            mods_dir = root / "mods"
            mods_dir.mkdir()
            installed_path = mods_dir / "ClientMod.jar.client"
            installed_path.write_bytes(b"client-mod")
            installed = _TestMod(
                Mod_Config(
                    name="ClientMod.jar",
                    directory=mods_dir,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.add = AsyncMock(return_value=installed)
            app = _build_app(manager)

            result = asyncio.run(
                NodeApiService().upload_mod_path(
                    app=app,
                    source_path=source,
                    upload_name="ClientMod.jar",
                    actor_user_id=42,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )

        self.assertIs(result.mod.placement, ModPlacement.CLIENT_ONLY)
        manager.add.assert_awaited_once()
        self.assertIs(manager.add.await_args.kwargs["placement"], ModPlacement.CLIENT_ONLY)

    def test_upload_mod_path_rejects_directory_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "node-upload.tmp"
            source.write_bytes(b"mod-data")
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.add = AsyncMock()
            app = _build_app(manager)

            with self.assertRaises(Exception) as raised:
                asyncio.run(
                    NodeApiService().upload_mod_path(
                        app=app,
                        source_path=source,
                        upload_name="../CoolMod.jar",
                        actor_user_id=42,
                    )
                )

        self.assertEqual(getattr(raised.exception, "status_code"), 400)
        manager.add.assert_not_awaited()

    def test_upload_mod_path_rejects_parent_directory_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "node-upload.tmp"
            source.write_bytes(b"mod-data")
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.add = AsyncMock()
            app = _build_app(manager)

            with self.assertRaises(Exception) as raised:
                asyncio.run(
                    NodeApiService().upload_mod_path(
                        app=app,
                        source_path=source,
                        upload_name="..",
                        actor_user_id=42,
                    )
                )

        self.assertEqual(getattr(raised.exception, "status_code"), 400)
        manager.add.assert_not_awaited()

    def test_rename_save_file_returns_save_mutation_result(self) -> None:
        current = AppSaveEntry(
            id="saves/old.zip",
            label="old.zip",
            relative_path="old.zip",
            root_id="saves",
            root_label="Saves",
            kind=AppSaveEntryKind.FILE,
            size_bytes=8,
            modified_at=datetime(2026, 5, 30, 12, 0, 0),
        )
        renamed = AppSaveEntry(
            id="saves/new.zip",
            label="new.zip",
            relative_path="new.zip",
            root_id="saves",
            root_label="Saves",
            kind=AppSaveEntryKind.FILE,
            size_bytes=8,
            modified_at=datetime(2026, 5, 30, 12, 1, 0),
        )
        app = SimpleNamespace(
            name="factorio_lab",
            friendly="Factorio Lab",
            supports_save_rename=True,
            list_save_files_async=AsyncMock(return_value=(current,)),
            relocate_save_file_async=AsyncMock(return_value=renamed),
        )

        result = asyncio.run(
            NodeApiService().storage.rename_save_file(
                app=cast(Any, app),
                save_id="saves/old.zip",
                new_name="new.zip",
                actor_user_id=42,
            )
        )

        self.assertIsInstance(result, NodeSaveMutationResult)
        self.assertEqual(result.save.id, "saves/new.zip")
        app.relocate_save_file_async.assert_awaited_once_with(
            save_id="saves/old.zip",
            destination_root_id="saves",
            destination_relative_path="new.zip",
        )

    def test_delete_save_file_returns_save_mutation_result(self) -> None:
        deleted = AppSaveEntry(
            id="world/world",
            label="world",
            relative_path="world",
            root_id="world",
            root_label="Current World",
            kind=AppSaveEntryKind.DIRECTORY,
            size_bytes=0,
            modified_at=datetime(2026, 6, 16, 12, 0, 0),
        )
        app = SimpleNamespace(
            name="sevendays_alpha",
            friendly="7D2D Alpha",
            supports_save_delete=True,
            delete_save_file_async=AsyncMock(return_value=deleted),
        )

        result = asyncio.run(
            NodeApiService().storage.delete_save_file(
                app=cast(Any, app),
                save_id="world/world",
                actor_user_id=42,
            )
        )

        self.assertIsInstance(result, NodeSaveMutationResult)
        self.assertEqual(result.save.id, "world/world")
        self.assertTrue(result.save.can_delete)
        app.delete_save_file_async.assert_awaited_once_with(file_id="world/world")

    def test_update_setting_and_save_settings_use_attached_settings_manager(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        int,
                        "Max Players",
                        "max_players",
                        value="8",
                        choice_spec=ChoiceSpec(ChoiceOption("8"), ChoiceOption("12"), ChoiceOption("16")),
                    )
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            acl = Access_Control(users_pointer)
            service = NodeApiService()
            service.set_acl(acl)

            update_result = asyncio.run(
                service.update_setting(app=app, setting_key="max_players", value="12", actor_user_id=42)
            )
            save_result = asyncio.run(service.save_settings(app=app, actor_user_id=42))
            settings_app.loaded = False
            reload_result = asyncio.run(service.reload_settings(app=app, actor_user_id=42))

        self.assertEqual(update_result.setting.value_text, "12")
        self.assertTrue(settings_app.saved)
        self.assertTrue(settings_app.loaded)
        self.assertEqual(save_result.message, "Saved settings for Minecraft Alpha.")
        self.assertEqual(reload_result.message, "Minecraft Alpha settings reloaded from disk.")

    def test_save_settings_only_requires_callers_pending_setting_level(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        int,
                        "Admin Slots",
                        "admin_slots",
                        value="4",
                        power_level=Power_Level.sudo,
                    )
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42], "sudo": [84]}', encoding="utf-8")
            acl = Access_Control(users_pointer)
            service = NodeApiService()
            service.set_acl(acl)

            asyncio.run(service.update_setting(app=app, setting_key="admin_slots", value="6", actor_user_id=84))

            save_result = asyncio.run(service.save_settings(app=app, actor_user_id=42))

            sudo_save_result = asyncio.run(service.save_settings(app=app, actor_user_id=84))

        self.assertTrue(settings_app.saved)
        self.assertEqual(save_result.message, "Saved settings for Minecraft Alpha.")
        self.assertEqual(sudo_save_result.message, "Saved settings for Minecraft Alpha.")

    def test_reload_settings_only_requires_callers_pending_setting_level(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [
                    _setting(
                        int,
                        "Admin Slots",
                        "admin_slots",
                        value="4",
                        power_level=Power_Level.sudo,
                    )
                ],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42], "sudo": [84]}', encoding="utf-8")
            acl = Access_Control(users_pointer)
            service = NodeApiService()
            service.set_acl(acl)

            asyncio.run(service.update_setting(app=app, setting_key="admin_slots", value="6", actor_user_id=84))

            reload_result = asyncio.run(service.reload_settings(app=app, actor_user_id=42))

            sudo_reload_result = asyncio.run(service.reload_settings(app=app, actor_user_id=84))

        self.assertTrue(settings_app.loaded)
        self.assertEqual(reload_result.message, "Minecraft Alpha settings reloaded from disk.")
        self.assertEqual(sudo_reload_result.message, "Minecraft Alpha settings reloaded from disk.")

    def test_node_app_entry_uses_safe_config_level_defaults(self) -> None:
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "supports_configs": True,
            }
        )

        self.assertEqual(entry.config_read_level, Power_Level.sudo)
        self.assertEqual(entry.config_write_level, Power_Level.root)
        self.assertEqual(entry.save_write_level, Power_Level.sudo)
        self.assertTrue(entry.enabled)
        self.assertFalse(entry.supports_chat)
        self.assertTrue(entry.steam_update_supported)
        self.assertIs(entry.install_profile, AppInstallProfile.STANDARD)
        mapped = entry.to_mapping()
        mapped["steam_update_supported"] = False
        self.assertFalse(NodeAppEntry.from_mapping(mapped).steam_update_supported)
        mapped["steam_update_supported"] = "false"
        with self.assertRaisesRegex(ValueError, "steam_update_supported"):
            NodeAppEntry.from_mapping(mapped)
        self.assertIsNone(entry.map_url)
        self.assertIsNone(entry.join_address)
        self.assertIsNone(entry.join_direct_ip_address)

    def test_node_app_entry_accepts_canonical_power_level_parser_inputs(self) -> None:
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "supports_configs": True,
                "config_read_level": "admins",
                "config_write_level": 3,
            }
        )

        self.assertEqual(entry.config_read_level, Power_Level.admin)
        self.assertEqual(entry.config_write_level, Power_Level.root)
        self.assertEqual(entry.save_write_level, Power_Level.sudo)
        self.assertTrue(entry.enabled)

    def test_node_app_entry_round_trips_map_url(self) -> None:
        map_url = "https://example.invalid/squaremap/?world=minecraft_overworld"
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "supports_configs": True,
                "map_url": map_url,
            }
        )

        self.assertEqual(entry.map_url, map_url)
        self.assertEqual(entry.to_mapping()["map_url"], map_url)

    def test_node_app_entry_round_trips_client_pack_kubejs_scripts(self) -> None:
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "client_pack_kubejs_scripts": [
                    {"relative_path": "server_scripts/events.js", "included": True},
                    {"relative_path": "startup_scripts/registry.js", "included": False},
                ],
            }
        )

        self.assertEqual(
            entry.client_pack_kubejs_scripts,
            (
                ClientPackKubeJsScript(
                    relative_path="server_scripts/events.js",
                    included=True,
                ),
                ClientPackKubeJsScript(
                    relative_path="startup_scripts/registry.js",
                    included=False,
                ),
            ),
        )
        self.assertEqual(
            entry.to_mapping()["client_pack_kubejs_scripts"],
            [
                {"relative_path": "server_scripts/events.js", "included": True},
                {"relative_path": "startup_scripts/registry.js", "included": False},
            ],
        )

    def test_node_app_entry_round_trips_client_pack_metadata(self) -> None:
        metadata = ClientPackMetadataConfig(
            name="Example Pack",
            description="Example description",
            filename_template="{pack_name}-{version}",
        )
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "client_pack_metadata": metadata.model_dump(mode="json"),
            }
        )

        self.assertEqual(entry.client_pack_metadata, metadata)
        self.assertEqual(
            entry.to_mapping()["client_pack_metadata"],
            metadata.model_dump(mode="json"),
        )

    def test_node_app_entry_round_trips_client_pack_automated_changelog(self) -> None:
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "client_pack_automated_changelog": "Added mods:\n- Sodium (0.5.11)",
            }
        )

        self.assertEqual(entry.client_pack_automated_changelog, "Added mods:\n- Sodium (0.5.11)")
        self.assertEqual(
            entry.to_mapping()["client_pack_automated_changelog"],
            "Added mods:\n- Sodium (0.5.11)",
        )

    def test_client_pack_automated_changelog_reports_added_removed_and_updated_mods(
        self,
    ) -> None:
        text = NodeClientPackService._automated_changelog_text(
            current=(
                ClientPackModSnapshot(name="alpha.jar", friendly="Alpha", version="2.0.0"),
                ClientPackModSnapshot(name="gamma.jar", friendly="Gamma", version=None),
            ),
            published=(
                ClientPackModSnapshot(name="alpha.jar", friendly="Alpha", version="1.0.0"),
                ClientPackModSnapshot(name="beta.jar", friendly="Beta", version="1.0.0"),
            ),
            has_published_pack=True,
        )

        self.assertEqual(
            text,
            "Added mods:\n"
            "- Gamma\n\n"
            "Removed mods:\n"
            "- Beta (1.0.0)\n\n"
            "Updated mods:\n"
            "- Alpha: 1.0.0 -> 2.0.0",
        )

    def test_client_pack_automated_changelog_treats_disabled_mod_as_removed(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "enabled.jar").write_bytes(b"enabled")
            (root / "disabled.jar.disabled").write_bytes(b"disabled")
            enabled = _TestMod(
                Mod_Config(
                    name="enabled.jar",
                    directory=root,
                    metadata_overrides=ModMetadataOverrides(friendly_name="Enabled Mod", version="1.0.0"),
                )
            )
            disabled = _TestMod(
                Mod_Config(
                    name="disabled.jar",
                    directory=root,
                    placement=ModPlacement.SERVER_DISABLED,
                    metadata_overrides=ModMetadataOverrides(friendly_name="Disabled Mod", version="1.0.0"),
                )
            )
            manager = Mock()
            manager.list_mods.return_value = (enabled, disabled)
            manager.get.side_effect = {
                enabled.name: enabled,
                disabled.name: disabled,
            }.__getitem__
            app = _build_app(manager)
            app.directory = root
            app.cfg.directory = root
            app.cfg.apps_dir = root
            service = NodeApiService()

            current = service._client_packs.default_mod_snapshots(app)

        text = NodeClientPackService._automated_changelog_text(
            current=current,
            published=(
                ClientPackModSnapshot(name="enabled.jar", friendly="Enabled Mod", version="1.0.0"),
                ClientPackModSnapshot(name="disabled.jar", friendly="Disabled Mod", version="1.0.0"),
            ),
            has_published_pack=True,
        )

        self.assertEqual(
            current,
            (ClientPackModSnapshot(name="enabled.jar", friendly="Enabled Mod", version="1.0.0"),),
        )
        self.assertEqual(text, "Removed mods:\n- Disabled Mod (1.0.0)")

    def test_client_pack_automated_changelog_matches_versioned_filename_changes_by_friendly_name(
        self,
    ) -> None:
        text = NodeClientPackService._automated_changelog_text(
            current=(
                ClientPackModSnapshot(name="alpha-2.0.0.jar", friendly="Alpha", version="2.0.0"),
                ClientPackModSnapshot(name="gamma.jar", friendly="Gamma", version=None),
            ),
            published=(
                ClientPackModSnapshot(name="alpha-1.0.0.jar", friendly="Alpha", version="1.0.0"),
                ClientPackModSnapshot(name="beta.jar", friendly="Beta", version="1.0.0"),
            ),
            has_published_pack=True,
        )

        self.assertEqual(
            text,
            "Added mods:\n"
            "- Gamma\n\n"
            "Removed mods:\n"
            "- Beta (1.0.0)\n\n"
            "Updated mods:\n"
            "- Alpha: 1.0.0 -> 2.0.0; file alpha-1.0.0.jar -> alpha-2.0.0.jar",
        )

    def test_node_app_entry_round_trips_join_addresses(self) -> None:
        entry = NodeAppEntry.from_mapping(
            {
                "name": "minecraft_alpha",
                "friendly": "Minecraft Alpha",
                "node": "erin",
                "supports_mods": True,
                "supports_configs": True,
                "join_address": "play.example.test:25565",
                "join_direct_ip_address": "203.0.113.10:25565",
            }
        )

        self.assertEqual(entry.join_address, "play.example.test:25565")
        self.assertEqual(entry.join_direct_ip_address, "203.0.113.10:25565")
        self.assertEqual(entry.to_mapping()["join_address"], "play.example.test:25565")
        self.assertEqual(entry.to_mapping()["join_direct_ip_address"], "203.0.113.10:25565")

    def test_missing_route_app_name_parses_app_paths(self) -> None:
        self.assertEqual(
            NodeApiService._missing_route_app_name("apps/minecraft_alpha/map/assets/icon/registered/spawn.png"),
            "minecraft_alpha",
        )
        self.assertIsNone(NodeApiService._missing_route_app_name("ping"))

    def test_missing_route_warning_is_suppressed_for_stopped_apps(self) -> None:
        app = _build_app(Mock())
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))

        self.assertFalse(service._should_log_missing_route_warning("apps/minecraft_alpha/map/assets/spawn.png"))

    def test_missing_route_warning_is_kept_for_running_apps(self) -> None:
        app = _build_app(Mock())
        app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))

        self.assertTrue(service._should_log_missing_route_warning("apps/minecraft_alpha/map/assets/spawn.png"))

    def test_list_apps_includes_chat_support_flag(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_overworld"

        app = _build_app(Mock(), app_type=_MappedApp)
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))

        entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].enabled)
        self.assertTrue(entries[0].supports_chat)
        self.assertEqual(entries[0].scope, "minecraft")
        self.assertEqual(
            entries[0].map_url,
            "https://example.invalid/squaremap/?world=minecraft_overworld",
        )

    def test_list_apps_includes_update_info(self) -> None:
        app = _build_app(Mock())
        app.updater = Mock()
        app.updater.info.return_value = AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD,
            provider_label="SteamCMD",
            app_id=294420,
            selected_branch_id="public",
            selected_branch_label="Stable",
            branches=(AppUpdateBranchState(branch_id="public", label="Stable", selected=True),),
            supports_verify=True,
        )
        app.updater.status.return_value = AppUpdateStatus(
            state=AppUpdateState.RUNNING,
            summary="Downloading",
            operation_kind=AppUpdateOperationKind.UPDATE,
            progress_percent=42.5,
        )
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))

        entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].supports_updates)
        assert entries[0].update_info is not None
        self.assertEqual(entries[0].update_info.selected_branch_label, "Stable")
        assert entries[0].update_status is not None
        self.assertEqual(entries[0].update_status.progress_percent, 42.5)

    def test_node_app_entry_rejects_incompatible_or_unknown_profiles(self) -> None:
        mapped = NodeApiService().build_app_entry(_build_app(Mock())).to_mapping()
        with self.assertRaisesRegex(ValueError, "requires the sevendays app scope"):
            NodeAppEntry.from_mapping({**mapped, "install_profile": "undead_legacy"})
        with self.assertRaisesRegex(ValueError, "install_profile"):
            NodeAppEntry.from_mapping({**mapped, "install_profile": "unknown"})

    def test_build_app_entry_captures_dashboard_metadata(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def steam_update_supported(self) -> bool:
                return False

            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_overworld"

        app = _build_app(Mock(), app_type=_MappedApp)
        app.cfg.title_font_preset = AppTitleFont.MINECRAFT_TEN.value
        app.cfg.notes = "Keep two slots reserved for staff."
        app.cfg.lifecycle_notice_started = False
        app.cfg.lifecycle_notice_stopped = True
        app.cfg.lifecycle_notice_crashed = False
        app.cfg.client_pack_content_dirty = True
        app.cfg.client_pack_published_changelog = "Added client performance fixes."
        app.cfg.join_host = "play.example.test"
        app.cfg.join_port = 25565
        app.cfg.resource_points = AppResourcePointProfile(
            running=config.ResourcePointSet(cpu_points=3, ram_points=6),
            startup=config.ResourcePointSet(cpu_points=5, ram_points=8),
        )
        app.chat_relay_outbound = True
        app.am_receiver = _DummyReceiver()

        with (
            patch.object(config, "PUBLIC_ADDR", "play.example.test"),
            patch.object(config, "PUBLIC_IP", "203.0.113.10"),
        ):
            entry = NodeApiService().build_app_entry(
                app,
                transition_state=NodeAppTransitionState.STARTING,
                player_count=2,
                player_capacity=8,
                connected_player_names=("Alice", "Bob"),
            )

        self.assertEqual(entry.name, app.name)
        self.assertEqual(entry.node, config.MOD_WEB_SERVER.node_name)
        self.assertEqual(entry.transition_state, NodeAppTransitionState.STARTING)
        self.assertEqual(entry.player_count, 2)
        self.assertEqual(entry.player_capacity, 8)
        self.assertEqual(entry.connected_player_names, ("Alice", "Bob"))
        self.assertTrue(entry.supports_chat)
        self.assertFalse(entry.steam_update_supported)
        self.assertFalse(NodeAppEntry.from_mapping(entry.to_mapping()).steam_update_supported)
        self.assertEqual(
            entry.map_url,
            "https://example.invalid/squaremap/?world=minecraft_overworld",
        )
        self.assertEqual(entry.join_address, "play.example.test:25565")
        self.assertEqual(entry.join_direct_ip_address, "203.0.113.10:25565")
        self.assertEqual(entry.title_font_preset, AppTitleFont.MINECRAFT_TEN.value)
        self.assertEqual(entry.notes, "Keep two slots reserved for staff.")
        self.assertFalse(entry.lifecycle_notice_started)
        self.assertTrue(entry.lifecycle_notice_stopped)
        self.assertFalse(entry.lifecycle_notice_crashed)
        self.assertTrue(entry.client_pack_content_dirty)
        self.assertEqual(entry.client_pack_published_changelog, "Added client performance fixes.")
        self.assertIsNone(entry.relay_notice_player_session)
        self.assertIsNone(entry.relay_notice_player_death)
        self.assertIsNone(entry.relay_notice_progress)
        self.assertIsNone(entry.relay_notice_progress_label)
        self.assertIsNone(entry.relay_advancements_enabled)
        self.assertIsNone(entry.relay_advancement_term)
        self.assertEqual(
            entry.resource_points,
            NodeAppResourcePointSummary(
                cpu_points_running=3, cpu_points_startup=5, ram_points_running=6, ram_points_startup=8,
                startup_defined=True,
            ),
        )

    def test_build_app_entry_defaults_startup_points_to_running_points(self) -> None:
        app = _build_app(Mock())
        app.cfg.resource_points = AppResourcePointProfile(running=config.ResourcePointSet(cpu_points=2, ram_points=3))
        entry = NodeApiService().build_app_entry(app)
        self.assertEqual(
            entry.resource_points,
            NodeAppResourcePointSummary(
                cpu_points_running=2, cpu_points_startup=2, ram_points_running=3, ram_points_startup=3,
                startup_defined=False,
            ),
        )

    def test_local_and_http_app_access_preserve_metadata_and_console_permissions(self) -> None:
        from mod_web_auth import ModWebUser
        from web_dash.node_access import HttpNodeAppAccess, LocalNodeAppAccess, NodeAppAccess
        from web_dash.service import ModWebService
        from web_dash.types import ModWebNodeLink

        async def exercise() -> None:
            action = ConsoleAction(
                key="say", label="Say", description="Broadcast to players.",
                power_level=Power_Level.sudo,
                execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
                parameter=ConsoleActionParameter[str](key="message", label="Message", value_type=str),
            )
            app = _build_console_action_app(actions=(action,))
            app.cfg.notes = "Reserve two player slots."
            api = NodeApiService()
            acl = Mock(spec=Access_Control)
            acl.can.return_value = False
            api.set_acl(acl)
            local: NodeAppAccess = LocalNodeAppAccess(api=api, app=app, actor_user_id=42)
            local_entry = await local.entry()
            local_console = await local.console_actions()
            node = ModWebNodeLink(
                node_name=local_entry.node, label="Test", url="/mod-web/nodes/test",
                api_base_url="https://node.invalid/api/node", api_url="/api/node-proxy/test/apps", is_current=False,
            )
            user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
            portal = ModWebService()
            reader = AsyncMock(side_effect=(
                json.loads(json.dumps(local_entry.to_mapping())),
                json.loads(json.dumps(local_console.to_mapping())),
            ))
            with patch.object(portal, "_remote_json_async", reader):
                remote: NodeAppAccess = HttpNodeAppAccess(reader=portal, node=node, app_name=app.name, user=user)
                self.assertEqual(await remote.entry(), local_entry)
                self.assertEqual(await remote.console_actions(), local_console)
            self.assertFalse(local_console.actions[0].can_run)
            self.assertEqual(local_entry.notes, "Reserve two player slots.")
            self.assertEqual(reader.await_args_list[-1].kwargs["scopes"], (NodeApiScope.APP_CONTROL,))
            acl.can.assert_any_call(42, Power_Level.sudo)

        asyncio.run(exercise())

    def test_property_read_uses_current_settings_without_building_a_live_entry(self) -> None:
        server = FastAPI()
        service = NodeApiService()
        app = _build_app(Mock(), app_type=_RelayApp)
        _attach_settings(app, _DummySettingsApp(Path(__file__), [_setting(int, "Max players", "max", value="8")]))
        app.set_activity_providers((_DayCounter(app),))
        app.cfg.disabled_activity_provider_ids = ("day",)
        with (
            patch.object(service, "_resolve_app", return_value=app),
            patch.object(service.request_auth, "require_access") as auth,
            patch.object(service, "build_live_app_entry", new_callable=AsyncMock) as live,
            patch.object(service._client_packs, "file_previews") as previews,
        ):
            service.register_routes(server)
            app.cfg.notes = "Current settings"
            response = asyncio.run(_asgi_request(
                server, method="GET", path=f"/api/node/apps/{app.name}?properties_only=true", headers={},
            ))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(auth.call_args.kwargs["scopes"], (NodeApiScope.APPS_READ,))
            live.assert_not_awaited()
            previews.assert_not_called()
        entry = NodeAppEntry.from_mapping(response.json())
        live_entry = service.build_app_entry(app)
        self.assertTrue(live_entry.supports_settings)
        self.assertEqual(entry.supports_settings, live_entry.supports_settings)
        self.assertEqual(entry.supports_chat, live_entry.supports_chat)
        self.assertEqual(entry.supports_console_actions, live_entry.supports_console_actions)
        self.assertEqual(entry.color_hex, live_entry.color_hex)
        self.assertEqual(entry.join_address, live_entry.join_address)
        self.assertEqual(entry.join_direct_ip_address, live_entry.join_direct_ip_address)
        values = entry.property_values()
        self.assertEqual(values, live_entry.property_values())
        self.assertEqual(values.notes, "Current settings")
        self.assertEqual(values.disabled_activity_provider_ids, ("day",))

    def test_build_app_entry_exposes_only_steam_game_server_login_token_status(self) -> None:
        app = _build_app(Mock(), app_type=_SteamGameServerLoginTokenApp)
        steam_app = cast(_SteamGameServerLoginTokenApp, app)
        steam_app._steam_game_server_login_token = "token-value"

        entry = NodeApiService().build_app_entry(steam_app)
        mapped = entry.to_mapping()

        self.assertIsNotNone(entry.steam_game_server_login_token_status)
        assert entry.steam_game_server_login_token_status is not None
        self.assertEqual(entry.steam_game_server_login_token_status.game_app_id, 440)
        self.assertTrue(entry.steam_game_server_login_token_status.configured)
        self.assertNotIn("token-value", json.dumps(mapped))
        self.assertEqual(NodeAppEntry.from_mapping(mapped), entry)

    def test_build_app_entry_captures_relay_advancement_metadata(self) -> None:
        app = _build_app(Mock(), app_type=_RelayApp)

        entry = NodeApiService().build_app_entry(app)

        self.assertFalse(entry.relay_advancements_enabled)
        self.assertEqual(entry.relay_advancement_term, "Advancement")

    def test_build_app_entry_captures_rcon_player_gate_metadata(self) -> None:
        action = ConsoleAction(
            key="say",
            label="Say",
            description="Broadcast to all players.",
            power_level=Power_Level.user,
            execute=AsyncMock(return_value=ConsoleActionResult(summary="ok")),
            transport=ConsoleResponseSource.RCON,
        )
        app = _build_console_action_app(actions=(action,))
        app.rcon_requires_online_players_default = True

        entry = NodeApiService().build_app_entry(app)

        self.assertTrue(entry.rcon_requires_online_players)

    def test_build_app_entry_captures_activity_provider_metadata(self) -> None:
        app = _build_app(Mock())
        app.set_activity_providers((_DayCounter(app),))
        app.cfg.disabled_activity_provider_ids = ("day",)

        entry = NodeApiService().build_app_entry(app)

        self.assertEqual(len(entry.activity_providers), 1)
        self.assertEqual(entry.activity_providers[0].provider_id, "day")
        self.assertEqual(entry.activity_providers[0].label, "Day Counter")
        self.assertFalse(entry.activity_providers[0].enabled)

    def test_app_activity_provider_requires_explicit_metadata(self) -> None:
        def define_provider() -> type[AppActivityProvider[_DummyApp]]:
            class _InvalidActivityProvider(AppActivityProvider[_DummyApp]):
                async def get(self) -> str | None:
                    return None

            return _InvalidActivityProvider

        with self.assertRaisesRegex(TypeError, "must define AppActivityProviderMetadata"):
            define_provider()

    def test_build_app_entry_captures_generic_relay_notice_metadata(self) -> None:
        class _RelayNoticeApp(_DummyApp):
            relay_notice_player_session_supported = True
            relay_notice_player_death_supported = True
            relay_notice_progress_supported = True

            @property
            def relay_progress_notice_term(self) -> str:
                return "Research"

        app = _build_app(Mock(), app_type=_RelayNoticeApp)
        app.cfg.relay_notice_player_session = False
        app.cfg.relay_notice_player_death = False
        app.cfg.relay_notice_progress = False

        entry = NodeApiService().build_app_entry(app)

        self.assertFalse(entry.relay_notice_player_session)
        self.assertFalse(entry.relay_notice_player_death)
        self.assertFalse(entry.relay_notice_progress)
        self.assertEqual(entry.relay_notice_progress_label, "Research")

    def test_build_map_manifest_uses_squaremap_settings_and_initial_world(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_nether"

            @property
            def map_proxy_url(self) -> str | None:
                return "http://localhost:8080"

        app = _build_app(Mock(), app_type=_MappedApp)
        response = Mock(status_code=200)
        response.content = (
            b'{"worlds":[{"name":"minecraft_overworld","display_name":"Overworld","type":"normal","order":2},'
            b'{"name":"minecraft_nether","display_name":"Nether","type":"nether","order":1}]}'
        )
        response.headers = {"Content-Type": "application/json"}

        with patch("node_api.map_service.requests.Session.get", return_value=response) as get_mock:
            manifest = NodeApiService().maps.build_manifest(app)

        self.assertEqual(manifest.initial_world_name, "minecraft_nether")
        self.assertEqual(
            [world.name for world in manifest.worlds],
            ["minecraft_nether", "minecraft_overworld"],
        )
        self.assertEqual(manifest.icon_base_url, "./assets")
        self.assertEqual(get_mock.call_args.args[0], "http://localhost:8080/tiles/settings.json")

    def test_map_annotation_creator_name_prefers_minecraft_alias(self) -> None:
        app = _build_app(Mock())
        user = SimpleNamespace(username="discord_user")
        relay_display_name = Mock(return_value="Yoko")

        with patch(
            "node_api.service.identity.Name_Cache",
            return_value=SimpleNamespace(discord_fallback_name=relay_display_name),
        ):
            created_by_name = NodeApiService._map_annotation_creator_name(app, actor_user_id=42, user=cast(Any, user))

        self.assertEqual(created_by_name, "Yoko")
        relay_display_name.assert_called_once_with(
            42,
            "discord_user",
            scope=app.scope,
            fallback_display_name="discord_user",
        )

    def test_map_annotation_creator_name_falls_back_to_discord_username(self) -> None:
        app = _build_app(Mock())
        user = SimpleNamespace(username="discord_user")

        with patch(
            "node_api.service.identity.Name_Cache",
            return_value=SimpleNamespace(discord_fallback_name=Mock(return_value="discord_user")),
        ):
            created_by_name = NodeApiService._map_annotation_creator_name(app, actor_user_id=42, user=cast(Any, user))

        self.assertEqual(created_by_name, "discord_user")

    def test_build_map_manifest_reads_local_squaremap_root_when_available(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_nether"

            @property
            def map_proxy_root_path(self) -> Path | None:
                return self.directory

        with TemporaryDirectory() as temp_dir:
            root_path = Path(temp_dir)
            tiles_path = root_path / "tiles"
            tiles_path.mkdir(parents=True, exist_ok=True)
            (tiles_path / "settings.json").write_text(
                json.dumps(
                    {
                        "worlds": [
                            {
                                "name": "minecraft_overworld",
                                "display_name": "Overworld",
                                "type": "normal",
                                "order": 2,
                            },
                            {
                                "name": "minecraft_nether",
                                "display_name": "Nether",
                                "type": "nether",
                                "order": 1,
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            app = _build_app(Mock(), app_type=_MappedApp)
            app.directory = root_path
            with patch("node_api.map_service.requests.Session.get") as get_mock:
                manifest = NodeApiService().maps.build_manifest(app)

        self.assertEqual(manifest.initial_world_name, "minecraft_nether")
        self.assertEqual(
            [world.name for world in manifest.worlds],
            ["minecraft_nether", "minecraft_overworld"],
        )
        get_mock.assert_not_called()

    def test_squaremap_proxy_response_reads_local_asset_when_available(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def map_proxy_root_path(self) -> Path | None:
                return self.directory

        with TemporaryDirectory() as temp_dir:
            root_path = Path(temp_dir)
            asset_path = root_path / "images" / "icon" / "registered"
            asset_path.mkdir(parents=True, exist_ok=True)
            expected_content = b"png-bits"
            (asset_path / "squaremap-spawn_icon.png").write_bytes(expected_content)
            app = _build_app(Mock(), app_type=_MappedApp)
            app.directory = root_path
            with patch("node_api.map_service.requests.Session.get") as get_mock:
                response = NodeApiService().maps.proxy_response(
                    app=app,
                    relative_path="images/icon/registered/squaremap-spawn_icon.png",
                )

        self.assertEqual(response.content, expected_content)
        self.assertEqual(response.media_type, "image/png")
        get_mock.assert_not_called()

    def test_squaremap_does_not_receive_node_access_tokens(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/"

        app = _build_app(Mock(), app_type=_MappedApp)
        response = Mock(status_code=200, content=b"{}")
        response.headers = {"Content-Type": "application/json"}
        with patch("node_api.map_service.requests.Session.get", return_value=response) as get:
            NodeApiService().maps.proxy_response(
                app=app, relative_path="tiles/players.json", raw_query="access_token=private-node-token&tile_rev=5",
            )
        self.assertEqual(get.call_args.kwargs["params"], {"tile_rev": ["5"]})
        maps = NodeApiService().maps
        with (
            patch("node_api.map_service.requests.Session.get", side_effect=requests.Timeout),
            patch.object(maps._log, "warning") as warning,
        ):
            with self.assertRaises(HTTPException):
                maps.proxy_response(
                    app=app, relative_path="tiles/players.json", raw_query="access_token=private-node-token&tile_rev=5",
                )
        self.assertNotIn("private-node-token", str(warning.call_args))

    def test_build_map_manifest_uses_cached_squaremap_settings_when_upstream_is_unavailable(
        self,
    ) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_nether"

        live_response = Mock(status_code=200)
        live_response.content = (
            b'{"worlds":[{"name":"minecraft_overworld","display_name":"Overworld","type":"normal","order":2},'
            b'{"name":"minecraft_nether","display_name":"Nether","type":"nether","order":1}]}'
        )
        live_response.headers = {"Content-Type": "application/json"}

        with TemporaryDirectory() as temp_dir:
            app = _build_app(Mock(), app_type=_MappedApp)
            app.directory = Path(temp_dir)
            service = NodeApiService()
            with patch("node_api.map_service.requests.Session.get", return_value=live_response):
                service.maps.build_manifest(app)
            with patch("node_api.map_service.requests.Session.get", side_effect=requests.ConnectionError("offline")):
                cached_manifest = service.maps.build_manifest(app)

        self.assertEqual(cached_manifest.initial_world_name, "minecraft_nether")
        self.assertEqual(
            [world.name for world in cached_manifest.worlds],
            ["minecraft_nether", "minecraft_overworld"],
        )

    def test_squaremap_proxy_response_uses_cached_world_settings_when_upstream_is_unavailable(
        self,
    ) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_overworld"

        live_response = Mock(status_code=200)
        live_response.content = (
            b'{"spawn":{"x":0,"z":0},"zoom":{"def":1,"max":4,"extra":2},"player_tracker":{"enabled":true}}'
        )
        live_response.headers = {"Content-Type": "application/json"}

        with TemporaryDirectory() as temp_dir:
            app = _build_app(Mock(), app_type=_MappedApp)
            app.directory = Path(temp_dir)
            service = NodeApiService()
            with patch("node_api.map_service.requests.Session.get", return_value=live_response):
                service.maps.proxy_response(
                    app=app,
                    relative_path="tiles/minecraft_overworld/settings.json",
                    allow_stale_on_error=True,
                )
            with patch("node_api.map_service.requests.Session.get", side_effect=requests.Timeout("slow")):
                cached_response = service.maps.proxy_response(
                    app=app,
                    relative_path="tiles/minecraft_overworld/settings.json",
                    allow_stale_on_error=True,
                )

        self.assertTrue(cached_response.is_stale)
        self.assertEqual(
            json.loads(cached_response.content.decode("utf-8")),
            {
                "spawn": {"x": 0, "z": 0},
                "zoom": {"def": 1, "max": 4, "extra": 2},
                "player_tracker": {"enabled": True},
            },
        )
        self.assertIsNotNone(cached_response.cache_updated_at_unix_ms)

    def test_map_annotation_round_trip_uses_shared_store(self) -> None:
        class _MappedApp(_DummyApp):
            @property
            def public_map_url(self) -> str | None:
                return "https://example.invalid/squaremap/?world=minecraft_overworld"

        with TemporaryDirectory() as temp_dir:
            app = _build_app(Mock(), app_type=_MappedApp)
            app.directory = Path(temp_dir)
            service = NodeApiService()
            draft = MapAnnotationDraft.from_mapping(
                {
                    "world_name": "minecraft_overworld",
                    "shape": "marker",
                    "label": "Home Base",
                    "color_hex": "#22C55E",
                    "points": [{"x": 12, "z": -48}],
                }
            )

            created = service.maps.create_annotation(
                app=app,
                draft=draft,
                created_by_user_id=42,
                created_by_name="Taylor",
            )
            listed = service.maps.build_annotation_list(app)
            self.assertIsNotNone(created.annotation)
            assert created.annotation is not None
            deleted = service.maps.delete_annotation(
                app=app,
                annotation_id=created.annotation.annotation_id,
            )
            after_delete = service.maps.build_annotation_list(app)

        self.assertEqual(created.annotation.label, "Home Base")
        self.assertEqual(created.annotation.created_by_name, "Taylor")
        self.assertEqual(len(listed.annotations), 1)
        self.assertEqual(deleted.deleted_annotation_id, created.annotation.annotation_id)
        self.assertEqual(after_delete.annotations, ())

    def test_list_apps_includes_player_counts_for_running_apps(self) -> None:
        app = _build_app(Mock())
        app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
        app.player_count = AsyncMock(return_value=(3, 20))  # type: ignore[method-assign]
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))

        entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].player_count, 3)
        self.assertEqual(entries[0].player_capacity, 20)

    def test_player_snapshot_includes_sevendays_names_from_completed_telnet_response(self) -> None:
        app = object.__new__(SevenDays)
        app.name = "sevendays_udl"
        app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
        app._tail_matchers = set()
        app._console_response_matchers = set()
        app._console_response_resetters = set()
        app._players = SevenDaysPlayers(app)
        service = NodeApiService()

        async def check_snapshot() -> None:
            for line in (
                "Max players: 4",
                "0. id=177, CustardCreamTV, pos=(1, 2, 3), rot=(0, 0, 0)",
                "Total of 1 in the game",
            ):
                await app._players.match_players(line)
            snapshot = await service._app_player_snapshot(app)
            assert snapshot is not None
            self.assertEqual(snapshot.player_count, 1)
            self.assertEqual(snapshot.player_capacity, 4)
            self.assertEqual(snapshot.connected_player_names, ("CustardCreamTV",))

        asyncio.run(check_snapshot())

    def test_list_apps_includes_cached_transition_state(self) -> None:
        app = _build_app(Mock())
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(apps={app.name: app})))
        service._app_mutations.remember_transition_state(app.name, NodeAppTransitionState.STARTING)

        entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].transition_state, NodeAppTransitionState.STARTING)

    def test_build_app_entries_ignores_deleted_app_snapshot_failure(self) -> None:
        app = _build_app(Mock())
        manager = SimpleNamespace(apps={app.name: app})
        service = NodeApiService()
        service.set_manager(cast(Any, manager))

        async def _build_removed_app_entry(_: App) -> NodeAppEntry:
            manager.apps.pop(app.name)
            raise FileNotFoundError("serverconfig.xml was deleted")

        with patch.object(service, "_build_live_app_entry", new=AsyncMock(side_effect=_build_removed_app_entry)):
            entries = asyncio.run(service._build_app_entries())

        self.assertEqual(entries, ())

    def test_build_chat_room_snapshot_returns_limited_history(self) -> None:
        app = _build_app(Mock())
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        hub = ChatHub()
        hub.clear_room(app.name)
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.app(app.name), app.friendly))
        first_event = ChatEvent(
            room_id=app.name,
            source=ChatEndpointId.app(app.name),
            author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Yoko"),
            content="one",
        )
        second_event = ChatEvent(
            room_id=app.name,
            source=ChatEndpointId.app(app.name),
            author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Yoko"),
            content="two",
        )
        hub.publish(first_event)
        hub.publish(second_event)
        service = NodeApiService()

        try:
            snapshot = service.chat.build_room_snapshot(app, limit=1)
        finally:
            hub.clear_room(app.name)

        self.assertEqual(snapshot.room_id, app.name)
        self.assertEqual(snapshot.endpoint_count, 0)
        self.assertEqual(snapshot.endpoint_summaries, ())
        self.assertEqual(snapshot.events, (second_event,))

    def test_node_web_chat_request_accepts_reply_target(self) -> None:
        request = NodeWebChatRequest.model_validate(
            {
                "session_id": "session-1",
                "author_display_name": "Tester",
                "content": "hello",
                "reply_to_event_id": "event-1",
            }
        )

        self.assertEqual(request.reply_to_event_id, "event-1")

    def test_node_web_chat_request_rejects_blank_reply_target(self) -> None:
        with self.assertRaises(ValueError):
            NodeWebChatRequest.model_validate(
                {
                    "session_id": "session-1",
                    "author_display_name": "Tester",
                    "content": "hello",
                    "reply_to_event_id": "   ",
                }
            )

    def test_node_chat_injection_request_accepts_a_chat_event(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Yoko"),
            content="hello",
        )

        request = NodeChatInjectionRequest.model_validate({"event": event.to_mapping()})

        self.assertEqual(request.to_chat_event(), event)

    def test_node_chat_injection_request_rejects_invalid_event(self) -> None:
        with self.assertRaises(ValueError):
            NodeChatInjectionRequest.model_validate({"event": {"room_id": "minecraft_alpha"}})

    def test_chat_injection_scope_requires_root(self) -> None:
        service = NodeApiService()

        self.assertEqual(
            service.request_auth.required_web_level(app_name="minecraft_alpha", scopes=(NodeApiScope.CHAT_INJECT,)),
            Power_Level.root,
        )

    def test_publish_app_fake_chat_targets_the_selected_app_relay(self) -> None:
        app = _build_app(Mock())
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        event = ChatEvent(
            room_id=app.name,
            source=ChatEndpointId.app(app.name),
            author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Yoko"),
            content="hello",
        )
        relay = SimpleNamespace(publish_chat_event=AsyncMock(return_value=event))
        service = NodeApiService()
        service.chat.set_relay(cast(Any, relay))

        result = asyncio.run(service.chat.publish_fake_chat(app=app, event=event))

        self.assertEqual(result, event)
        relay.publish_chat_event.assert_awaited_once_with(event=event)

    def test_publish_app_fake_chat_rejects_another_apps_room(self) -> None:
        app = _build_app(Mock())
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        event = ChatEvent(
            room_id="other_app",
            source=ChatEndpointId.app("other_app"),
            author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Yoko"),
            content="hello",
        )
        service = NodeApiService()

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(service.chat.publish_fake_chat(app=app, event=event))

        self.assertEqual(raised.exception.status_code, 400)

    def test_serve_chat_stream_ignores_disconnect_while_closing_websocket(self) -> None:
        class _DisconnectingWebSocket:
            async def accept(self) -> None:
                return None

            async def receive(self) -> dict[str, str]:
                return {"type": "websocket.disconnect"}

            async def send_json(self, payload: object) -> None:
                del payload

            async def close(self) -> None:
                raise WebSocketDisconnect(code=1006)

        service = NodeApiService()
        service.chat.build_room_snapshot = Mock(
            return_value=NodeChatRoomSnapshot(room_id="minecraft_alpha", endpoint_count=0, events=())
        )  # type: ignore[method-assign]
        service.chat._build_live_runtime_summary = AsyncMock(return_value=None)  # type: ignore[method-assign]
        service._app_state_subscriptions.subscribe_app_runtime = Mock(return_value=Mock())  # type: ignore[method-assign]
        app = _build_app(Mock())

        asyncio.run(service.chat.serve_stream(websocket=cast(Any, _DisconnectingWebSocket()), app=app))

    def test_serve_presence_stream_returns_pong_with_sample_id(self) -> None:
        sent_payloads: list[object] = []

        class _PresenceWebSocket:
            def __init__(self) -> None:
                self._messages = iter(
                    (
                        {
                            "type": "websocket.receive",
                            "text": json.dumps({"type": "ping", "sample_id": "sample-1"}),
                        },
                        {"type": "websocket.disconnect"},
                    )
                )

            async def accept(self) -> None:
                return None

            async def receive(self) -> dict[str, str]:
                return next(self._messages)

            async def send_json(self, payload: object) -> None:
                sent_payloads.append(payload)

            async def close(self) -> None:
                return None

        service = NodeApiService()

        asyncio.run(service.realtime.serve_presence_stream(websocket=cast(Any, _PresenceWebSocket())))

        self.assertEqual(
            sent_payloads,
            [{"type": "pong", "node": service.node_name, "sample_id": "sample-1"}],
        )

    def test_serve_presence_stream_does_not_expose_diagnostic_discord_health(self) -> None:
        sent_payloads: list[object] = []

        class _PresenceWebSocket:
            def __init__(self) -> None:
                self._messages = iter(
                    (
                        {"type": "websocket.receive", "text": json.dumps({"type": "ping"})},
                        {"type": "websocket.disconnect"},
                    )
                )

            async def accept(self) -> None:
                return None

            async def receive(self) -> dict[str, str]:
                return next(self._messages)

            async def send_json(self, payload: object) -> None:
                sent_payloads.append(payload)

            async def close(self) -> None:
                return None

        health = DiscordHealthSnapshot(
            service_state=DiscordServiceState.GATEWAY_DEGRADED,
            command_state=DiscordHealthComponentState.READY,
            gateway_state=DiscordHealthComponentState.DEGRADED,
            rest_state=DiscordHealthComponentState.READY,
            state_changed_at=datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc),
            last_rest_success_at=datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc),
            last_rest_failure_at=None,
            next_retry_at=None,
            last_error="1 gateway shard reconnecting.",
            gateway_latency_ms=None,
            reconnecting_shard_ids=(0,),
        )
        service = NodeApiService()
        service.set_discord_health(health)

        asyncio.run(service.realtime.serve_presence_stream(websocket=cast(Any, _PresenceWebSocket())))

        self.assertEqual(
            sent_payloads,
            [
                {
                    "type": "pong",
                    "node": service.node_name,
                    "sample_id": None,
                    "discord_service_state": "gateway_degraded",
                }
            ],
        )

    def test_discord_heartbeat_latency_is_reported_for_bot_nodes(self) -> None:
        service = NodeApiService()
        service._manager = cast(Any, SimpleNamespace(bot=SimpleNamespace(heartbeat_latency=0.042)))
        for profile_name in config.BotProfileName:
            with self.subTest(profile=profile_name):
                profile = config.BOT_PROFILES[profile_name]
                with patch.object(config, "ACTIVE_BOT_PROFILE", profile):
                    expected = None if profile_name is config.BotProfileName.PORTAL else 42
                    self.assertEqual(service._discord_heartbeat_latency_ms(), expected)

    def test_portal_latency_targets_include_all_discord_bot_profiles(self) -> None:
        snapshots = tuple(
            config.BotMetadataSnapshot(
                profile=config.BotMetadataProfile(id=str(index), bot_profile=profile_name),
                features=config.BotMetadataFeatures(
                    mod_web=config.BotMetadataModWeb(
                        node_name=profile_name.value,
                        public_base_url=f"https://{profile_name.value}.example",
                        node_api_base_url=f"https://{profile_name.value}.example/api/node",
                    )
                ),
            )
            for index, profile_name in enumerate(config.BotProfileName, start=1)
        )
        unprofiled = snapshots[0].model_copy(update={"profile": config.BotMetadataProfile(id="999", bot_profile=None)})
        with patch.object(authority_service, "load_known_bot_snapshots", return_value=(*snapshots, unprofiled)):
            self.assertEqual(
                NodeApiService._portal_node_latency_targets(),
                (
                    ("yuki", "https://yuki.example/api/node/ping"),
                    ("erin", "https://erin.example/api/node/ping"),
                    ("reina", "https://reina.example/api/node/ping"),
                ),
            )

    def test_node_ping_headers_include_bot_discord_latency(self) -> None:
        service = NodeApiService()
        service._manager = cast(Any, SimpleNamespace(bot=SimpleNamespace(heartbeat_latency=0.042)))
        yuki_profile = config.BOT_PROFILES[config.BotProfileName.YUKI]

        with patch.object(config, "ACTIVE_BOT_PROFILE", yuki_profile):
            headers = service._node_ping_headers()

        self.assertEqual(headers, {"X-Yukibot-Discord-Latency-Ms": "42"})

    def test_node_ping_headers_include_discord_service_state(self) -> None:
        service = NodeApiService()
        service.set_discord_service_state(node_api.DiscordServiceState.DEGRADED)

        self.assertEqual(
            service._node_ping_headers(),
            {"X-Yukibot-Discord-Service-State": "degraded"},
        )

    def test_portal_latency_probe_reads_node_discord_latency_from_ping_header(self) -> None:
        response = Mock(spec=requests.Response, headers={"X-Yukibot-Discord-Latency-Ms": "42"})
        with patch("node_api.service.requests.get", return_value=response):
            probe = NodeApiService._measure_node_latency_probe("https://erin.example/api/node/ping")

        self.assertGreaterEqual(probe.latency_ms or 0, 1)
        self.assertEqual(probe.discord_latency_ms, 42)

    def test_portal_latency_probe_reads_discord_service_state_from_ping_header(self) -> None:
        response = Mock(spec=requests.Response, headers={"X-Yukibot-Discord-Service-State": "degraded"})
        with patch("node_api.service.requests.get", return_value=response):
            probe = NodeApiService._measure_node_latency_probe("https://erin.example/api/node/ping")

        self.assertEqual(probe.discord_service_state, node_api.DiscordServiceState.DEGRADED)

    def test_presence_stream_does_not_trigger_portal_latency_probes(self) -> None:
        sent_payloads: list[object] = []

        class _PresenceWebSocket:
            def __init__(self) -> None:
                self._messages = iter(
                    (
                        {
                            "type": "websocket.receive",
                            "text": json.dumps({"type": "node_latencies"}),
                        },
                        {"type": "websocket.disconnect"},
                    )
                )

            async def accept(self) -> None:
                return None

            async def receive(self) -> dict[str, str]:
                return next(self._messages)

            async def send_json(self, payload: object) -> None:
                sent_payloads.append(payload)

            async def close(self) -> None:
                return None

        service = NodeApiService()
        portal_latencies = AsyncMock(return_value={"yuki": 12, "erin": 34})
        with patch.object(service, "portal_node_latencies_async", new=portal_latencies):
            asyncio.run(service.realtime.serve_presence_stream(websocket=cast(Any, _PresenceWebSocket())))

        self.assertEqual(
            sent_payloads,
            [
                {
                    "type": "pong",
                    "node": service.node_name,
                    "sample_id": None,
                }
            ],
        )
        portal_latencies.assert_not_awaited()

    def test_serve_presence_stream_ignores_disconnect_while_closing_websocket(
        self,
    ) -> None:
        class _DisconnectingWebSocket:
            async def accept(self) -> None:
                return None

            async def receive(self) -> dict[str, str]:
                return {"type": "websocket.disconnect"}

            async def send_json(self, payload: object) -> None:
                del payload

            async def close(self) -> None:
                raise WebSocketDisconnect(code=1006)

        service = NodeApiService()

        asyncio.run(service.realtime.serve_presence_stream(websocket=cast(Any, _DisconnectingWebSocket())))

    def test_build_chat_room_snapshot_counts_discord_guilds_as_separate_endpoints(
        self,
    ) -> None:
        app = _build_app(Mock())
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
        hub = ChatHub()
        hub.clear_room(app.name)
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.app(app.name), app.friendly))
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.discord_channel("100"), "Discord 100"))
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.discord_channel("101"), "Discord 101"))
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.discord_channel("200"), "Discord 200"))
        service = NodeApiService()
        service.set_manager(
            cast(
                Any,
                SimpleNamespace(
                    bot=SimpleNamespace(
                        cache=SimpleNamespace(
                            get_guild_channel=lambda channel_id: {
                                100: SimpleNamespace(guild_id=1, name="relay-a"),
                                101: SimpleNamespace(guild_id=1, name="relay-b"),
                                200: SimpleNamespace(guild_id=2, name="relay-c"),
                            }.get(int(channel_id)),
                            get_guild=lambda guild_id: {
                                1: SimpleNamespace(name="Friends"),
                                2: SimpleNamespace(name="Builders"),
                            }.get(int(guild_id)),
                        )
                    )
                ),
            )
        )

        try:
            snapshot = service.chat.build_room_snapshot(app, limit=1)
        finally:
            hub.clear_room(app.name)

        self.assertEqual(snapshot.endpoint_count, 3)
        self.assertEqual(
            [summary.label for summary in snapshot.endpoint_summaries],
            [f"Game: {app.friendly}", "Discord: Friends", "Discord: Builders"],
        )

    def test_build_chat_room_snapshot_omits_game_endpoint_when_app_is_stopped(
        self,
    ) -> None:
        app = _build_app(Mock())
        app.am_receiver = _DummyReceiver()
        app.chat_relay_outbound = True
        hub = ChatHub()
        hub.clear_room(app.name)
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.app(app.name), app.friendly))
        hub.bind(app.name, ChatEndpoint(ChatEndpointId.discord_channel("100"), "Discord 100"))
        service = NodeApiService()
        service.set_manager(
            cast(
                Any,
                SimpleNamespace(
                    bot=SimpleNamespace(
                        cache=SimpleNamespace(
                            get_guild_channel=lambda channel_id: {
                                100: SimpleNamespace(guild_id=1, name="relay-a"),
                            }.get(int(channel_id)),
                            get_guild=lambda guild_id: {
                                1: SimpleNamespace(name="Friends"),
                            }.get(int(guild_id)),
                        )
                    )
                ),
            )
        )

        try:
            snapshot = service.chat.build_room_snapshot(app, limit=1)
        finally:
            hub.clear_room(app.name)

        self.assertEqual(snapshot.endpoint_count, 1)
        self.assertEqual(
            [summary.label for summary in snapshot.endpoint_summaries],
            ["Discord: Friends"],
        )

    def test_update_setting_allows_blank_string_for_freeform_text_settings(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings_pointer = root / "settings.json"
            settings_pointer.write_text("{}", encoding="utf-8")
            app = _build_app(Mock())
            settings_app = _DummySettingsApp(
                settings_pointer,
                [_setting(str, "Level Seed", "level-seed", value="8675309")],
            )
            _attach_settings(app, settings_app)

            users_pointer = root / "users.json"
            users_pointer.write_text('{"user": [42]}', encoding="utf-8")
            service = NodeApiService()
            service.set_acl(Access_Control(users_pointer))

            update_result = asyncio.run(
                service.update_setting(app=app, setting_key="level-seed", value="", actor_user_id=42)
            )

        self.assertEqual(update_result.setting.value_text, "")

    def test_actor_user_id_from_subject_requires_web_prefix(self) -> None:
        auth = NodeApiService().request_auth
        self.assertEqual(auth._actor_user_id_from_subject("web:42"), 42)
        with self.assertRaises(Exception) as raised:
            auth._actor_user_id_from_subject("relay-tts:erin")

        self.assertEqual(getattr(raised.exception, "status_code"), 403)

    def test_actor_level_requirement_returns_forbidden_for_insufficient_level(
        self,
    ) -> None:
        service = NodeApiService()
        acl = Access_Control(pointer=Path("missing-users.json"))
        acl._roles = {42: Power_Level.sudo}  # type: ignore[attr-defined]
        service.set_acl(acl)
        grant = NodeAccessGrant(
            subject="web:42",
            node="erin",
            app="factorio_alpha",
            scopes=frozenset({NodeApiScope.CONFIGS_READ}),
            expires_at=2_000_000_000,
        )

        with self.assertRaisesRegex(HTTPException, "Insufficient level: Sudo < Root") as raised:
            asyncio.run(
                service.request_auth.require_actor_level(
                    NodeRequestContext(grant=grant),
                    Power_Level.root,
                )
            )

        self.assertEqual(raised.exception.status_code, 403)

    def test_factorio_mod_settings_access_requires_sudo(self) -> None:
        self.assertEqual(FACTORIO_MOD_SETTINGS_ACCESS_LEVEL, Power_Level.sudo)

    def test_required_mod_mutation_level_allows_admin_toggle_for_regular_mods(
        self,
    ) -> None:
        self.assertEqual(required_mod_mutation_level(NodeModMutationAction.ENABLE), Power_Level.admin)
        self.assertEqual(
            required_mod_mutation_level(NodeModMutationAction.DISABLE),
            Power_Level.admin,
        )
        self.assertEqual(
            required_mod_mutation_level(NodeModMutationAction.ENABLE, is_protected=True),
            Power_Level.sudo,
        )
        self.assertEqual(required_mod_mutation_level(NodeModMutationAction.DELETE), Power_Level.sudo)
        self.assertEqual(
            required_mod_mutation_level(NodeModMutationAction.UPDATE_CLIENT_REQUIRED),
            Power_Level.sudo,
        )

    def test_mod_entry_includes_explicit_client_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mods_dir = root / "mods"
            mods_dir.mkdir()
            mod_path = mods_dir / "example.jar"
            mod_path.write_bytes(b"mod-data")
            client_mod_path = root / "client-mods" / "example.jar"
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=mods_dir, client_path=client_mod_path))

            entry = NodeModService._mod_entry(mod)

        self.assertEqual(entry.client_path, str(client_mod_path))
        self.assertEqual(
            NodeModEntry.from_mapping(entry.to_mapping()).client_path,
            str(client_mod_path),
        )

    def test_node_mod_entry_accepts_legacy_local_inventory_payload(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir)
            mod_path = mods_dir / "example.jar"
            mod_path.write_bytes(b"mod-data")
            entry = NodeModService._mod_entry(_TestMod(Mod_Config(name=mod_path.name, directory=mods_dir)))

        payload = entry.to_mapping()
        for key in ("id", "source", "available_actions", "artifact_available"):
            payload.pop(key)
        restored = NodeModEntry.from_mapping(payload)

        self.assertEqual(restored.reference, ModReference.local("example.jar"))
        self.assertEqual(restored.available_actions, ())
        self.assertTrue(restored.artifact_available)

    def test_mod_list_keeps_duplicate_local_and_workshop_names_distinct(self) -> None:
        workshop_state = NodeGmodWorkshopSourceState(
            collection_id="100",
            collection_title="Example collection",
            auto_update=False,
            server_mounted_count=1,
            client_content_ids=("200",),
            client_required_count=1,
        )
        local = NodeModEntry(
            name="shared-addon",
            friendly="Shared addon",
            enabled=True,
            mod_type=ModType.REGULAR,
            coremod=False,
            downloadable=True,
            download_block_reason=None,
            download_block_label=None,
            origin="Local filesystem",
            version="1.0.0",
            added="2026-01-01 00:00:00+00:00",
            size_bytes=12,
            size_text="12B",
            placement=ModPlacement.SERVER_ENABLED,
            server_loadable=True,
            client_pack_eligible=True,
            archive_name="shared-addon.zip",
            source_path="/mods/shared-addon.zip",
            available_actions=(ModAction.DOWNLOAD, ModAction.DELETE),
        )
        workshop = replace(
            local,
            source=ModSourceKind.STEAM_WORKSHOP,
            source_key="200",
            downloadable=False,
            version=None,
            size_bytes=0,
            size_text="Remote",
            client_pack_eligible=False,
            source_path="steam_workshop:200",
            client_pack=ClientPackConfig(included_in_client=False),
            available_actions=(),
            artifact_available=False,
            client_required=True,
        )
        mod_list = NodeModList(
            app_name="gmod_alpha",
            app_friendly="GMod Alpha",
            node="yuki",
            summary=NodeModSummary(
                total_count=2,
                enabled_count=2,
                disabled_count=0,
                coremod_count=0,
                downloadable_count=1,
                non_downloadable_count=1,
            ),
            mods=(local, workshop),
            source_statuses=(
                NodeModSourceStatus(source=ModSourceKind.LOCAL, label="Local"),
                NodeModSourceStatus(
                    source=ModSourceKind.STEAM_WORKSHOP,
                    label="Steam Workshop",
                    healthy=False,
                    warning="Steam Workshop unavailable; showing cached data.",
                    using_cached_entries=True,
                    gmod_workshop_state=workshop_state,
                ),
            ),
        )

        restored = NodeModList.from_mapping(mod_list.to_mapping())

        self.assertEqual(tuple(entry.name for entry in restored.mods), ("shared-addon", "shared-addon"))
        self.assertEqual(tuple(entry.friendly for entry in restored.mods), ("Shared addon", "Shared addon"))
        self.assertNotEqual(restored.mods[0].id, restored.mods[1].id)
        self.assertIs(restored.mods[1].source, ModSourceKind.STEAM_WORKSHOP)
        self.assertTrue(restored.mods[1].client_required)
        self.assertFalse(restored.mods[1].artifact_available)
        self.assertFalse(restored.mods[1].supports_action(ModAction.DELETE))
        self.assertTrue(restored.source_statuses[1].using_cached_entries)
        self.assertEqual(restored.source_statuses[1].gmod_workshop_state, workshop_state)

    def test_gmod_workshop_source_state_api_round_trip(self) -> None:
        state = NodeGmodWorkshopSourceState(
            collection_id="100",
            collection_title="Example collection",
            auto_update=False,
            server_mounted_count=3,
            client_content_ids=("200", "300"),
            client_required_count=3,
        )
        status = NodeModSourceStatus(
            source=ModSourceKind.STEAM_WORKSHOP,
            label="Steam Workshop",
            gmod_workshop_state=state,
        )

        restored = NodeModSourceStatus.from_mapping(status.to_mapping())

        self.assertEqual(restored, status)
        self.assertEqual(restored.gmod_workshop_state, state)

    def test_app_can_register_a_catalog_source_without_a_local_mod_manager(self) -> None:
        app = object.__new__(_DummyApp)
        app.mod_catalog = None

        app.add_mod_source(LocalModSource(cast(Any, Mock())))

        self.assertEqual(len(app.has_mod_catalog.sources), 1)

    def test_mod_entry_includes_launcher_description(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mods_dir = root / "mods"
            mods_dir.mkdir()
            mod_path = mods_dir / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name=mod_path.name,
                    directory=mods_dir,
                    platforms=ModPlatformMetadata(
                        modrinth=ModrinthModMetadata(
                            page_url="https://modrinth.com/mod/example/version/abc123",
                            project_id="example-project",
                            version_id="abc123",
                            download_url=("https://cdn.modrinth.com/data/example-project/versions/abc123/example.jar"),
                            description="Example launcher description.",
                            filename="example.jar",
                        )
                    ),
                )
            )

            entry = NodeModService._mod_entry(mod)

        self.assertEqual(entry.description, "Example launcher description.")
        self.assertEqual(NodeModEntry.from_mapping(entry.to_mapping()).description, entry.description)

    def test_mod_entry_includes_local_mod_description(self) -> None:
        class _DescriptionMod(_TestMod):
            def detect_description(self) -> str | None:
                return "Example local description."

        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir)
            mod_path = mods_dir / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _DescriptionMod(Mod_Config(name="example.jar", directory=mods_dir))

            entry = NodeModService._mod_entry(mod)

        self.assertEqual(entry.description, "Example local description.")
        self.assertEqual(NodeModEntry.from_mapping(entry.to_mapping()).description, entry.description)

    def test_mod_entry_exposes_client_only_placement_and_artifact_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mods_dir = root / "mods"
            mods_dir.mkdir()
            client_path = mods_dir / "example.jar.client"
            client_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name="example.jar",
                    directory=mods_dir,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )

            entry = NodeModService._mod_entry(mod)

        self.assertIs(entry.placement, ModPlacement.CLIENT_ONLY)
        self.assertFalse(entry.server_loadable)
        self.assertTrue(entry.client_pack_eligible)
        self.assertEqual(entry.archive_name, "example.jar")
        self.assertEqual(entry.source_path, str(client_path))
        self.assertEqual(NodeModEntry.from_mapping(entry.to_mapping()), entry)

    def test_mod_entry_marks_server_disabled_mod_as_client_pack_ineligible(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir)
            disabled_path = mods_dir / "example.jar.disabled"
            disabled_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name="example.jar",
                    directory=mods_dir,
                    placement=ModPlacement.SERVER_DISABLED,
                )
            )

            entry = NodeModService._mod_entry(mod)

        self.assertFalse(entry.client_pack_eligible)
        self.assertFalse(NodeModEntry.from_mapping(entry.to_mapping()).client_pack_eligible)

    def test_mutate_mod_enable_requires_admin_for_regular_mods(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name="example.jar", directory=Path(temp_dir), enabled=False))
            updated = _TestMod(Mod_Config(name="example.jar", directory=Path(temp_dir), enabled=True))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.set_enabled = AsyncMock(return_value=updated)
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            result = asyncio.run(
                service.mutate_mod(
                    app=app,
                    mod_name="example.jar",
                    action=NodeModMutationAction.ENABLE,
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.admin)
        manager.set_enabled.assert_awaited_once_with(mod, True, override_coremod=False)
        self.assertEqual(result.action, NodeModMutationAction.ENABLE)
        self.assertEqual(result.message, "Enabled example.jar.")

    def test_mutate_mod_enable_updates_manager_with_coremod_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name="example.jar",
                    directory=Path(temp_dir),
                    enabled=False,
                    mod_type=ModType.COREMOD,
                )
            )
            updated = _TestMod(
                Mod_Config(
                    name="example.jar",
                    directory=Path(temp_dir),
                    enabled=True,
                    mod_type=ModType.COREMOD,
                )
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.set_enabled = AsyncMock(return_value=updated)
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            result = asyncio.run(
                service.mutate_mod(
                    app=app,
                    mod_name="example.jar",
                    action=NodeModMutationAction.ENABLE,
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        manager.set_enabled.assert_awaited_once_with(mod, True, override_coremod=True)
        self.assertEqual(result.action, NodeModMutationAction.ENABLE)
        self.assertEqual(result.message, "Enabled example.jar.")

    def test_mutate_mod_enable_rejects_client_only_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=Path(temp_dir),
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.set_enabled = AsyncMock()
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            with self.assertRaises(Exception) as raised:
                asyncio.run(
                    service.mutate_mod(
                        app=app,
                        mod_name=mod.name,
                        action=NodeModMutationAction.ENABLE,
                        actor_user_id=42,
                    )
                )

        self.assertEqual(getattr(raised.exception, "status_code"), 409)
        manager.set_enabled.assert_not_awaited()

    def test_mutate_mod_toggle_coremod_rejects_builtin_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "builtin.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name=mod_path.name,
                    directory=Path(temp_dir),
                    download_block_reason=ModDownloadBlockReason.BUILTIN,
                )
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            with self.assertRaises(Exception) as raised:
                asyncio.run(
                    service.mutate_mod(
                        app=app,
                        mod_name=mod.name,
                        action=NodeModMutationAction.TOGGLE_COREMOD,
                        actor_user_id=42,
                    )
                )

        self.assertEqual(getattr(raised.exception, "status_code"), 409)

    def test_mutate_mod_rejects_client_requirement_outside_the_gmod_workshop_source(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod = _TestMod(Mod_Config(name="example.jar", directory=Path(temp_dir)))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    service.mutate_mod(
                        app=app,
                        mod_name=mod.name,
                        action=NodeModMutationAction.UPDATE_CLIENT_REQUIRED,
                        actor_user_id=42,
                    )
                )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("GMod Workshop source", raised.exception.detail)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        manager.reload_mods.assert_not_awaited()

    def test_mutate_mod_enable_blocks_when_target_app_is_running(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name="example.jar", directory=Path(temp_dir), enabled=False))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.set_enabled = AsyncMock()
            app = _build_app(manager)
            app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            with self.assertRaises(Exception) as raised:
                asyncio.run(
                    service.mutate_mod(
                        app=app,
                        mod_name="example.jar",
                        action=NodeModMutationAction.ENABLE,
                        actor_user_id=42,
                    )
                )

        self.assertEqual(getattr(raised.exception, "status_code"), 409)
        manager.set_enabled.assert_not_awaited()

    def test_update_mod_properties_persists_typed_values_with_sudo_access(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=Path(temp_dir)))
            overrides = ModMetadataOverrides(
                friendly_name="Example Override",
                version="3.0.0",
                origin="curated",
            )
            client_pack = ClientPackConfig(
                policy=ClientPackPolicy.OPTIONAL,
                default_selected=False,
            )
            mod_pages = (
                ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example"),
            )
            updated = _TestMod(
                Mod_Config(
                    name=mod_path.name,
                    directory=Path(temp_dir),
                    mod_type=ModType.CLIENT,
                    download_block_reason=ModDownloadBlockReason.ARTIFACT,
                    mod_pages=mod_pages,
                    metadata_overrides=overrides,
                )
            )
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            manager.update_properties = AsyncMock(return_value=updated)
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            result = asyncio.run(
                service.update_mod_properties(
                    app=app,
                    mod_name=mod.name,
                    update=NodeModPropertiesUpdateRequest(
                        mod_type=ModType.CLIENT,
                        download_block_reason=ModDownloadBlockReason.ARTIFACT,
                        metadata_overrides=overrides,
                        mod_pages=mod_pages,
                        client_pack=client_pack,
                        launcher_urls=LauncherProviderUrls(),
                    ),
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        manager.update_properties.assert_awaited_once_with(
            mod,
            mod_type=ModType.CLIENT,
            download_block_reason=ModDownloadBlockReason.ARTIFACT,
            metadata_overrides=overrides,
            mod_pages=mod_pages,
            client_pack=client_pack,
            platforms=ModPlatformMetadata(),
        )
        self.assertEqual(result.action, NodeModMutationAction.UPDATE_PROPERTIES)
        self.assertIsNotNone(result.mod)
        assert result.mod is not None
        self.assertEqual(result.mod.friendly, "Example Override")
        self.assertEqual(result.mod.version, "3.0.0")
        self.assertEqual(result.mod.metadata_overrides, overrides)
        self.assertEqual(result.mod.mod_pages, mod_pages)

    def test_mod_properties_save_uses_current_inventory_and_serializes_client_pack_updates(self) -> None:
        async def exercise(directory: Path) -> None:
            mod = _TestMod(Mod_Config(name="managed.zip", directory=directory, mod_type=ModType.YUKIBOT))
            current_mod = _TestMod(Mod_Config(
                name=mod.name, directory=directory, mod_type=ModType.YUKIBOT,
                client_pack=ClientPackConfig(included_in_client=True),
            ))
            manager = Mock(
                reload_mods=AsyncMock(), get=Mock(return_value=mod),
                update_properties=AsyncMock(return_value=current_mod),
                update_client_pack_configs=AsyncMock(return_value=()),
            )
            app = _build_app(manager)
            service = NodeApiService()
            service.set_acl(cast(Any, Mock(perm_check=AsyncMock())))
            started = asyncio.Event()
            release = asyncio.Event()

            async def resolve(**_kwargs: object) -> ModPlatformMetadata:
                started.set()
                await release.wait()
                return ModPlatformMetadata()

            async with asyncio.timeout(2):
                with patch("node_api.mod_service.resolve_launcher_metadata", side_effect=resolve):
                    properties = asyncio.create_task(service.update_mod_properties(
                        app=app, mod_name=mod.name, actor_user_id=42,
                        update=NodeModPropertiesUpdateRequest(
                            mod_type=ModType.YUKIBOT, download_block_reason=None,
                            metadata_overrides=ModMetadataOverrides(),
                        ),
                    ))
                    await started.wait()
                    manager.get.return_value = current_mod
                    pack = asyncio.create_task(service.update_client_pack_config(
                        app=app, actor_user_id=42, update=NodeClientPackConfigUpdateRequest(mods=()),
                    ))
                    await asyncio.sleep(0)
                    self.assertFalse(pack.done())
                    manager.reload_mods.assert_awaited_once()
                    release.set()
                    await asyncio.gather(properties, pack)
            self.assertIs(manager.update_properties.call_args.args[0], current_mod)
            self.assertIs(manager.update_properties.call_args.kwargs["client_pack"], current_mod.cfg.client_pack)
            self.assertEqual(manager.reload_mods.await_count, 2)

        with TemporaryDirectory() as temp_dir:
            asyncio.run(exercise(Path(temp_dir)))

    def test_fetch_mod_launcher_metadata_resolves_without_updating_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod = _TestMod(Mod_Config(name="client.jar", directory=Path(temp_dir)))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            launcher_urls = LauncherProviderUrls(
                modrinth="https://modrinth.com/mod/client-mod/version/client-version"
            )
            expected = LauncherMetadataResolution(
                suggested_mod_type=ModType.CLIENT,
                suggestion_provider=Provider.MODRINTH,
            )

            with patch(
                "node_api.mod_service.resolve_launcher_metadata_resolution",
                new=AsyncMock(return_value=expected),
            ) as resolve_metadata:
                result = asyncio.run(
                    service.fetch_mod_launcher_metadata(
                        app=app,
                        mod_name=mod.name,
                        fetch_request=NodeModMetadataFetchRequest(
                            launcher_urls=launcher_urls,
                            providers=(Provider.MODRINTH,),
                        ),
                        actor_user_id=42,
                    )
                )

        self.assertEqual(result, expected)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        resolve_metadata.assert_awaited_once_with(
            scope=app.scope,
            urls=launcher_urls,
            local_filename=mod.name,
            local_path=mod.storage_path,
            providers=(Provider.MODRINTH,),
        )
        manager.update_properties.assert_not_called()

    def test_fetch_mod_launcher_metadata_returns_404_when_mod_disappears(self) -> None:
        manager = Mock()
        manager.reload_mods = AsyncMock()
        manager.get.side_effect = ModuleNotFoundError("No such Mod: removed.jar")
        app = _build_app(manager)
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with self.assertRaises(Exception) as raised:
            asyncio.run(
                service.fetch_mod_launcher_metadata(
                    app=app,
                    mod_name="removed.jar",
                    fetch_request=NodeModMetadataFetchRequest(
                        launcher_urls=LauncherProviderUrls()
                    ),
                    actor_user_id=42,
                )
            )

        self.assertEqual(getattr(raised.exception, "status_code"), 404)
        self.assertEqual(getattr(raised.exception, "detail"), "No such Mod: removed.jar")
        manager.reload_mods.assert_awaited_once_with()
        acl.perm_check.assert_not_awaited()

    def test_resolve_mod_launcher_metadata_uses_effective_pages_without_mutating_mod(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=Path(temp_dir)))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            app = _build_app(manager)
            app.cfg.version = AppVersion(main="1.20.1", loader="forge")
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            mod_pages = (
                ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example"),
            )
            existing_urls = LauncherProviderUrls(
                curseforge="https://www.curseforge.com/minecraft/mc-mods/example/files/123"
            )
            expected = LauncherMetadataDiscovery()

            with patch(
                "node_api.mod_service.discover_launcher_metadata",
                new=AsyncMock(return_value=expected),
            ) as discover_metadata:
                result = asyncio.run(
                    service.resolve_mod_launcher_metadata(
                        app=app,
                        mod_name=mod.name,
                        resolve_request=NodeModMetadataResolveRequest(
                            mod_pages=mod_pages,
                            existing_launcher_urls=existing_urls,
                            providers=(Provider.MODRINTH,),
                        ),
                        actor_user_id=42,
                    )
                )

        self.assertEqual(result, expected)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        discover_metadata.assert_awaited_once_with(
            scope=app.scope,
            mod_pages=mod_pages,
            existing_urls=existing_urls,
            local_path=mod.storage_path,
            local_filename=mod.name,
            game_version="1.20.1",
            loader="forge",
            providers=(Provider.MODRINTH,),
        )
        manager.update_properties.assert_not_called()

    def test_find_mod_pages_uses_local_mod_data_without_mutating_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=Path(temp_dir)))
            mod.friendly = "Example Mod"
            mod.cfg.version = "2.0.0"
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.return_value = mod
            app = _build_app(manager)
            app.cfg.version = AppVersion(main="1.20.1", loader="forge")
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            mod_pages = (
                ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example"),
            )
            expected = ModPageDiscovery()

            with patch(
                "node_api.mod_service.discover_mod_pages",
                new=AsyncMock(return_value=expected),
            ) as discover_pages:
                result = asyncio.run(
                    service.find_mod_pages(
                        app=app,
                        mod_name=mod.name,
                        resolve_request=NodeModPageResolveRequest(
                            mod_pages=mod_pages,
                            providers=(Provider.CURSEFORGE,),
                        ),
                        actor_user_id=42,
                    )
                )

        self.assertEqual(result, expected)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        discover_pages.assert_awaited_once_with(
            scope=app.scope,
            existing_mod_pages=mod_pages,
            local_path=mod.storage_path,
            local_filename=mod.name,
            friendly_name="Example Mod",
            detected_version="2.0.0",
            game_version="1.20.1",
            loader="forge",
            providers=(Provider.CURSEFORGE,),
        )
        manager.update_properties.assert_not_called()

    def test_bulk_metadata_targets_only_include_recoverable_missing_pages(self) -> None:
        modrinth = ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example")
        curseforge = ModPageLink(name="CurseForge", url="https://www.curseforge.com/minecraft/mc-mods/example")
        platforms = ModPlatformMetadata(
            modrinth=ModrinthModMetadata(
                page_url=modrinth.url,
                project_id="project-id",
                version_id="version-id",
                download_url="https://cdn.modrinth.com/example.jar",
            ),
            curseforge=CurseForgeModMetadata(project_id=1, file_id=2, page_url=curseforge.url),
        )
        manager = Mock()
        manager.list_mods.return_value = [
            _TestMod(Mod_Config(name=name, directory=Path("."), mod_pages=pages, platforms=metadata))
            for name, pages, metadata in (
                ("complete.jar", (modrinth, curseforge), platforms),
                ("missing-modrinth.jar", (curseforge,), platforms),
                ("missing-curseforge.jar", (modrinth,), platforms),
                ("no-curseforge-url.jar", (modrinth,), ModPlatformMetadata(
                    modrinth=platforms.modrinth, curseforge=CurseForgeModMetadata(project_id=1, file_id=2),
                )),
            )
        ]
        targets = NodeModService._bulk_launcher_metadata_targets(
            manager=manager, discovery_request=NodeBulkLauncherMetadataRequest(),
        )
        self.assertEqual(tuple(target.mod_name for target in targets), ("missing-modrinth.jar", "missing-curseforge.jar"))

    def test_bulk_metadata_discovery_uses_all_non_builtin_mods_without_mutating(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=Path(temp_dir)))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.list_mods.return_value = [mod]
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            expected = BulkLauncherMetadataDiscovery()

            with patch(
                "node_api.mod_service.discover_bulk_launcher_metadata",
                new=AsyncMock(return_value=expected),
            ) as discover_metadata:
                async def exercise() -> BulkLauncherMetadataDiscovery:
                    operation = await service.start_bulk_metadata_discovery(
                        app=app,
                        discovery_request=NodeBulkLauncherMetadataRequest(),
                        actor_user_id=42,
                    )
                    for _ in range(10):
                        if service.operations.get(operation.operation_id).state.terminal:
                            break
                        await asyncio.sleep(0)
                    return await service.bulk_metadata_discovery_result(
                        app=app,
                        operation_id=operation.operation_id,
                        actor_user_id=42,
                    )

                result = asyncio.run(exercise())

        self.assertEqual(result, expected)
        self.assertEqual(
            acl.perm_check.await_args_list,
            [call(42, Power_Level.sudo), call(42, Power_Level.sudo)],
        )
        (discovery,) = discover_metadata.await_args_list
        targets = discovery.kwargs["targets"]
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0].mod_name, mod.name)
        manager.apply_discovered_launcher_metadata.assert_not_called()

    def test_bulk_metadata_apply_uses_cached_exact_matches_without_provider_requests(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            exact_path = Path(temp_dir) / "exact.jar"
            unmatched_path = Path(temp_dir) / "unmatched.jar"
            exact_path.write_bytes(b"exact")
            unmatched_path.write_bytes(b"unmatched")
            exact_mod = _TestMod(Mod_Config(name=exact_path.name, directory=Path(temp_dir)))
            unmatched_mod = _TestMod(Mod_Config(name=unmatched_path.name, directory=Path(temp_dir)))
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.get.side_effect = lambda name: {
                exact_mod.name: exact_mod,
                unmatched_mod.name: unmatched_mod,
            }[name]
            manager.apply_discovered_launcher_metadata = AsyncMock(return_value=exact_mod)
            app = _build_app(manager)
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            exact_entry = BulkLauncherMetadataEntry(
                mod_name=exact_mod.name,
                friendly_name="Exact",
                status=BulkLauncherMetadataStatus.EXACT,
                platforms=ModPlatformMetadata(
                    modrinth=ModrinthModMetadata(
                        page_url="https://modrinth.com/mod/exact/version/version-id",
                        project_id="project-id",
                        version_id="version-id",
                        download_url="https://cdn.modrinth.com/exact.jar",
                    )
                ),
                suggested_mod_type=ModType.SERVER,
                matched_providers=(Provider.MODRINTH,),
            )
            unmatched_entry = BulkLauncherMetadataEntry(
                mod_name=unmatched_mod.name,
                friendly_name="Unmatched",
                status=BulkLauncherMetadataStatus.UNMATCHED,
            )
            discovery = BulkLauncherMetadataDiscovery(entries=(exact_entry, unmatched_entry))
            with (
                patch(
                    "node_api.mod_service.discover_bulk_launcher_metadata",
                    new=AsyncMock(return_value=discovery),
                ) as discover_metadata,
                patch.object(service, "_invalidate_client_pack_content"),
                patch.object(service, "_invalidate_mod_inventory"),
            ):
                async def exercise() -> NodeBulkLauncherMetadataApplyResult:
                    discovery_operation = await service.start_bulk_metadata_discovery(
                        app=app,
                        discovery_request=NodeBulkLauncherMetadataRequest(
                            mod_names=(exact_mod.name, unmatched_mod.name),
                        ),
                        actor_user_id=42,
                    )
                    for _ in range(10):
                        if service.operations.get(discovery_operation.operation_id).state.terminal:
                            break
                        await asyncio.sleep(0)
                    apply_operation = await service.start_bulk_metadata_apply(
                        app=app,
                        apply_request=NodeBulkLauncherMetadataApplyRequest(
                            discovery_operation_id=discovery_operation.operation_id,
                            mod_names=(exact_mod.name,),
                            apply_suggested_type_mod_names=(exact_mod.name,),
                        ),
                        actor_user_id=42,
                    )
                    for _ in range(10):
                        if service.operations.get(apply_operation.operation_id).state.terminal:
                            break
                        await asyncio.sleep(0)
                    return await service.bulk_metadata_apply_result(
                        app=app,
                        operation_id=apply_operation.operation_id,
                        actor_user_id=42,
                    )

                result = asyncio.run(exercise())

        self.assertEqual(result.applied_mod_names, (exact_mod.name,))
        self.assertEqual(result.applied_type_mod_names, (exact_mod.name,))
        discover_metadata.assert_awaited_once()
        manager.apply_discovered_launcher_metadata.assert_awaited_once_with(
            exact_mod.name,
            exact_entry,
            apply_suggested_mod_type=True,
        )

    def test_bulk_metadata_apply_type_selections_must_be_selected_mods(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires at least one selected mod"):
            NodeBulkLauncherMetadataApplyRequest(
                discovery_operation_id="c50f39cb-acde-441f-ab92-3fd507c7b295",
            )
        with self.assertRaisesRegex(ValueError, "must be selected for apply"):
            NodeBulkLauncherMetadataApplyRequest(
                discovery_operation_id="c50f39cb-acde-441f-ab92-3fd507c7b295",
                mod_names=("metadata-only.jar",),
                apply_suggested_type_mod_names=("type-only.jar",),
            )

    def test_bulk_metadata_operation_can_be_cancelled_by_operation_id(self) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temp_dir:
                mod_path = Path(temp_dir) / "example.jar"
                mod_path.write_bytes(b"mod-data")
                mod = _TestMod(Mod_Config(name=mod_path.name, directory=Path(temp_dir)))
                manager = Mock()
                manager.reload_mods = AsyncMock()
                manager.list_mods.return_value = [mod]
                app = _build_app(manager)
                acl = Mock()
                acl.perm_check = AsyncMock()
                service = NodeApiService()
                service.set_acl(cast(Any, acl))
                discovery_started = asyncio.Event()
                allow_discovery_to_finish = asyncio.Event()

                async def discover(*, scope: str, targets: object) -> BulkLauncherMetadataDiscovery:
                    del scope, targets
                    discovery_started.set()
                    await allow_discovery_to_finish.wait()
                    return BulkLauncherMetadataDiscovery()

                with patch(
                    "node_api.mod_service.discover_bulk_launcher_metadata",
                    new=discover,
                ):
                    operation = await service.start_bulk_metadata_discovery(
                        app=app,
                        discovery_request=NodeBulkLauncherMetadataRequest(),
                        actor_user_id=42,
                    )
                    await discovery_started.wait()
                    cancelled = await service.operation_api.cancel_operation(
                        operation_id=operation.operation_id,
                        actor_user_id=42,
                        kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                        app_name=app.name,
                    )
                    self.assertEqual(
                        cancelled.record.state,
                        NodeOperationState.CANCEL_REQUESTED,
                    )
                    for _ in range(10):
                        if service.operations.get(operation.operation_id).state.terminal:
                            break
                        await asyncio.sleep(0)
                    self.assertEqual(
                        service.operations.get(operation.operation_id).state,
                        NodeOperationState.CANCELLED,
                    )

        asyncio.run(exercise())

    def test_update_client_pack_config_while_running_uses_admin_access_and_single_bulk_write(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            alpha = _TestMod(Mod_Config(name="alpha.jar", directory=Path(temp_dir)))
            beta = _TestMod(Mod_Config(name="beta.jar", directory=Path(temp_dir)))
            alpha_config = ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=True)
            beta_config = ClientPackConfig(policy=ClientPackPolicy.REQUIRED)
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.update_client_pack_configs = AsyncMock(return_value=(alpha, beta))
            app = _build_app(manager, running=True)
            app.cfg.client_pack_current_hash = "a" * 64
            app.cfg.client_pack_published_hash = "a" * 64
            app.cfg.client_pack_published_version = "2026-07-03"
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            service._app_state_cache._app_entries = cast(Any, object())
            persisted_overrides: list[dict[str, object]] = []
            app.set_instance_config_change_handler(
                lambda changed_app: persisted_overrides.append(dict(changed_app.instance_config_overrides))
            )

            result = asyncio.run(
                service.update_client_pack_config(
                    app=app,
                    update=NodeClientPackConfigUpdateRequest(
                        mods=(
                            NodeClientPackModConfigUpdate(mod_name=alpha.name, client_pack=alpha_config),
                            NodeClientPackModConfigUpdate(mod_name=beta.name, client_pack=beta_config),
                        )
                    ),
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.admin)
        manager.update_client_pack_configs.assert_awaited_once_with(
            {alpha.name: alpha_config, beta.name: beta_config}
        )
        self.assertEqual(result["updated_count"], 2)
        self.assertTrue(app.cfg.client_pack_content_dirty)
        self.assertEqual(app.cfg.client_pack_published_version, "2026-07-03")
        self.assertTrue(persisted_overrides[-1]["client_pack_content_dirty"])
        self.assertIsNone(service._app_state_cache._app_entries)

    def test_yukibot_client_pack_configuration_requires_sudo_before_any_updates(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            mod = _TestMod(Mod_Config(name="managed.zip", directory=directory, mod_type=ModType.YUKIBOT))
            regular = _TestMod(Mod_Config(name="regular.zip", directory=directory))
            users = directory / "users.json"
            users.write_text('{"admin": [41], "sudo": [42]}')
            manager = Mock(
                reload_mods=AsyncMock(), update_client_pack_configs=AsyncMock(return_value=(regular, mod)),
            )
            manager.get.side_effect = {regular.name: regular, mod.name: mod}.__getitem__
            app = _build_app(manager)
            service = NodeApiService()
            service.set_acl(Access_Control(users))
            for included in (True, False):
                with self.subTest(included=included):
                    mod.cfg.client_pack = ClientPackConfig(included_in_client=not included)
                    manager.update_client_pack_configs.reset_mock()
                    update = NodeClientPackConfigUpdateRequest(mods=tuple(
                        NodeClientPackModConfigUpdate(
                            mod_name=item.name, client_pack=ClientPackConfig(included_in_client=included),
                        )
                        for item in (regular, mod)
                    ))
                    with self.assertRaises(PermissionError):
                        asyncio.run(service.update_client_pack_config(app=app, update=update, actor_user_id=41))
                    manager.update_client_pack_configs.assert_not_awaited()
                    result = asyncio.run(service.update_client_pack_config(app=app, update=update, actor_user_id=42))
                    self.assertEqual(result["updated_count"], 2)
                    manager.update_client_pack_configs.assert_awaited_once()

            unchanged_inclusion = NodeClientPackConfigUpdateRequest(mods=(
                NodeClientPackModConfigUpdate(
                    mod_name=mod.name,
                    client_pack=ClientPackConfig(
                        included_in_client=mod.cfg.client_pack.included_in_client,
                        policy=ClientPackPolicy.OPTIONAL,
                    ),
                ),
            ))
            asyncio.run(service.update_client_pack_config(app=app, update=unchanged_inclusion, actor_user_id=41))

    def test_client_pack_service_resolves_acl_before_reloading_mods(self) -> None:
        manager = Mock()
        manager.reload_mods = AsyncMock()
        acl_error = HTTPException(
            status_code=503,
            detail="Mod web permissions are not available.",
        )
        require_acl = Mock(side_effect=acl_error)
        service = NodeClientPackService(
            node_name=lambda: "yuki",
            require_acl=require_acl,
            http_exception=node_api._http_exception,
            invalidate_app_state=lambda _app_name: None,
            invalidate_mod_inventory=lambda _app_name: None,
        )

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.update_config(
                    app=_build_app(manager),
                    update=NodeClientPackConfigUpdateRequest(mods=()),
                    actor_user_id=42,
                )
            )

        self.assertIs(raised.exception, acl_error)
        require_acl.assert_called_once_with()
        manager.reload_mods.assert_not_awaited()

    def test_client_pack_configuration_checks_permission_before_loading_mods(self) -> None:
        manager = Mock(reload_mods=AsyncMock())
        acl = Mock(perm_check=AsyncMock(side_effect=PermissionError("Admin access required")))
        service = NodeApiService()
        service.set_acl(cast(Any, acl))
        with self.assertRaises(PermissionError):
            asyncio.run(service.update_client_pack_config(
                app=_build_app(manager), update=NodeClientPackConfigUpdateRequest(mods=()), actor_user_id=42,
            ))
        manager.reload_mods.assert_not_awaited()

    def test_client_pack_configuration_waits_for_publication_before_reloading_mods(self) -> None:
        async def exercise() -> None:
            manager = Mock(reload_mods=AsyncMock(), update_client_pack_configs=AsyncMock(return_value=()))
            app = _build_app(manager)
            acl = Mock(perm_check=AsyncMock())
            service = NodeApiService()
            service.set_acl(cast(Any, acl))
            async with service._client_packs._client_pack_lock(app.name):
                update = asyncio.create_task(service.update_client_pack_config(
                    app=app, update=NodeClientPackConfigUpdateRequest(mods=()), actor_user_id=42,
                ))
                await asyncio.sleep(0.02)
                manager.reload_mods.assert_not_awaited()
            await update
            manager.reload_mods.assert_awaited_once()
        asyncio.run(exercise())

    def test_mod_download_waits_for_publication_before_reloading_mods(self) -> None:
        async def exercise() -> None:
            manager = Mock(reload_mods=AsyncMock())
            manager.list_mods.return_value = ()
            app = _build_app(manager)
            service = NodeApiService()
            async with service._client_packs._client_pack_lock(app.name):
                download = asyncio.create_task(service.build_mod_download_response(app=app, request=NodeDownloadRequest()))
                await asyncio.sleep(0.02)
                manager.reload_mods.assert_not_awaited()
            with self.assertRaises(HTTPException) as raised:
                await download
            self.assertEqual(raised.exception.status_code, 404)
            manager.reload_mods.assert_awaited_once()
        asyncio.run(exercise())

    def test_mod_download_releases_inventory_lock_before_building_archive(self) -> None:
        async def exercise(root: Path) -> None:
            source = root / "example.jar"
            source.write_bytes(b"example")
            mod = _TestMod(Mod_Config(name=source.name, directory=root))
            manager = Mock(reload_mods=AsyncMock())
            manager.list_mods.return_value = (mod,)
            app = _build_app(manager)
            service = NodeApiService()

            async def compress(
                entries: Collection[WritableArchiveEntry], archive_name: str, *, unique_output: bool,
            ) -> Path:
                del entries, archive_name, unique_output
                self.assertFalse(service._client_packs._client_pack_lock(app.name).locked())
                return root / "download.zip"

            with patch("node_api.client_pack.compress_mod_archive_entries", side_effect=compress):
                response = await service.build_mod_download_response(app=app, request=NodeDownloadRequest())
            self.assertIsInstance(response, FileResponse)

        with TemporaryDirectory() as temp_dir:
            asyncio.run(exercise(Path(temp_dir)))

    def test_update_client_pack_config_persists_minecraft_kubejs_exclusions(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            instance_directory = Path(temp_dir)
            script_directory = instance_directory / "kubejs" / "server_scripts"
            script_directory.mkdir(parents=True)
            (script_directory / "events.js").write_text("events", encoding="utf-8")
            manager = Mock()
            manager.reload_mods = AsyncMock()
            manager.update_client_pack_configs = AsyncMock(return_value=())
            app = Mock(spec=Minecraft)
            app.name = "minecraft_alpha"
            app.directory = instance_directory
            app.has_mod_manager = manager
            app.cfg = App_Config(
                name="minecraft_alpha",
                instance_key="alpha",
                friendly_name="Minecraft Alpha",
                directory=instance_directory,
                apps_dir=instance_directory,
                mods_dir=None,
                scope="minecraft",
            )
            acl = Mock()
            acl.perm_check = AsyncMock()
            service = NodeApiService()
            service.set_acl(cast(Any, acl))

            result = asyncio.run(
                service.update_client_pack_config(
                    app=cast(App, app),
                    update=NodeClientPackConfigUpdateRequest(
                        mods=(),
                        metadata=ClientPackMetadataConfig(
                            name="Example Pack",
                            description="Example description",
                            filename_template="{pack_name}-{version}",
                            include_servers_dat=False,
                            include_options_txt=False,
                        ),
                        kubejs_scripts=(
                            ClientPackKubeJsScript(
                                relative_path="server_scripts/events.js",
                                included=False,
                            ),
                        ),
                    ),
                    actor_user_id=42,
                )
            )

        self.assertEqual(result["updated_count"], 0)
        self.assertEqual(
            app.cfg.client_pack_excluded_kubejs_scripts,
            ("server_scripts/events.js",),
        )
        self.assertEqual(app.cfg.client_pack_metadata.name, "Example Pack")
        self.assertFalse(app.cfg.client_pack_metadata.include_servers_dat)
        self.assertFalse(app.cfg.client_pack_metadata.include_options_txt)
        app.invalidate_client_pack_content.assert_called_once_with()
        app.persist_instance_config_overrides.assert_called_once_with()

    def test_minecraft_client_pack_entries_generate_servers_dat_and_filter_options_txt(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            overrides = root / "client-overrides"
            overrides.mkdir()
            (overrides / "options.txt").write_text("client options", encoding="utf-8")
            (overrides / "config.toml").write_text("client config", encoding="utf-8")
            (root / "required.jar").write_bytes(b"required")
            required = _TestMod(Mod_Config(name="required.jar", directory=root))
            manager = Mock()
            manager.list_mods.return_value = (required,)
            manager.get.side_effect = {required.name: required}.__getitem__
            app = Mock(spec=Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = root
            app.has_mod_manager = manager
            app.mod_capabilities = SimpleNamespace(include_client_overrides=True)
            app.cfg = App_Config(
                name="minecraft_alpha",
                instance_key="alpha",
                friendly_name="Minecraft Alpha",
                directory=root,
                apps_dir=root,
                mods_dir=None,
                client_overrides_dir=overrides,
                scope="minecraft",
                join_host="play.example.test",
                join_port=25565,
                client_pack_metadata=ClientPackMetadataConfig(
                    name="Example Pack",
                    description="Example description",
                    include_servers_dat=True,
                    include_options_txt=False,
                ),
            )
            service = NodeApiService()

            with (
                patch.object(NodeApiService, "node_name", new=property(lambda _service: "erin")),
                patch.object(NodeClientPackService, "_known_bot_snapshots", return_value=()),
            ):
                entries = service._client_packs.entries(
                    ClientPackSelection(),
                    app=cast(App, app),
                    include_kubejs_scripts=True,
                )

        archive_paths = {entry.archive_path.as_posix(): entry for entry in entries}
        self.assertIn("required.jar", archive_paths)
        self.assertIn("overrides/config.toml", archive_paths)
        self.assertNotIn("overrides/options.txt", archive_paths)
        self.assertIn("overrides/servers.dat", archive_paths)
        servers_dat = archive_paths["overrides/servers.dat"]
        self.assertIsInstance(servers_dat, ArchiveDataEntry)
        assert isinstance(servers_dat, ArchiveDataEntry)
        self.assertEqual(
            _parse_servers_dat(servers_dat.content),
            (_ServersDatEntry(name="ErinServer", ip="play.example.test:25565"),),
        )

    def test_minecraft_client_pack_entries_prefer_direct_join_address_for_servers_dat(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "required.jar").write_bytes(b"required")
            required = _TestMod(Mod_Config(name="required.jar", directory=root))
            manager = Mock()
            manager.list_mods.return_value = (required,)
            manager.get.side_effect = {required.name: required}.__getitem__
            app = Mock(spec=Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = root
            app.has_mod_manager = manager
            app.mod_capabilities = SimpleNamespace(include_client_overrides=True)
            app.cfg = App_Config(
                name="minecraft_alpha",
                instance_key="alpha",
                friendly_name="Minecraft Alpha",
                directory=root,
                apps_dir=root,
                mods_dir=None,
                scope="minecraft",
                join_host="play.example.test",
                join_port=25565,
                client_pack_metadata=ClientPackMetadataConfig(
                    name="Example Pack",
                    description="Example description",
                    include_servers_dat=True,
                ),
            )
            service = NodeApiService()

            with (
                patch.object(NodeApiService, "node_name", new=property(lambda _service: "erin")),
                patch.object(NodeClientPackService, "_known_bot_snapshots", return_value=()),
                patch.object(config, "PUBLIC_ADDR", "play.example.test"),
                patch.object(config, "PUBLIC_IP", "203.0.113.10"),
            ):
                entries = service._client_packs.entries(
                    ClientPackSelection(),
                    app=cast(App, app),
                    include_kubejs_scripts=False,
                )

        archive_paths = {entry.archive_path.as_posix(): entry for entry in entries}
        servers_dat = archive_paths["overrides/servers.dat"]
        self.assertIsInstance(servers_dat, ArchiveDataEntry)
        assert isinstance(servers_dat, ArchiveDataEntry)
        self.assertEqual(
            _parse_servers_dat(servers_dat.content),
            (_ServersDatEntry(name="ErinServer", ip="203.0.113.10:25565"),),
        )

    def test_minecraft_client_pack_entries_honor_download_file_overrides(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            overrides = root / "client-overrides"
            overrides.mkdir()
            (overrides / "options.txt").write_text("client options", encoding="utf-8")
            (root / "required.jar").write_bytes(b"required")
            required = _TestMod(Mod_Config(name="required.jar", directory=root))
            manager = Mock()
            manager.list_mods.return_value = (required,)
            manager.get.side_effect = {required.name: required}.__getitem__
            app = Mock(spec=Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.directory = root
            app.has_mod_manager = manager
            app.mod_capabilities = SimpleNamespace(include_client_overrides=True)
            app.cfg = App_Config(
                name="minecraft_alpha",
                instance_key="alpha",
                friendly_name="Minecraft Alpha",
                directory=root,
                apps_dir=root,
                mods_dir=None,
                client_overrides_dir=overrides,
                scope="minecraft",
                join_host="play.example.test",
                join_port=25565,
                client_pack_metadata=ClientPackMetadataConfig(
                    name="Example Pack",
                    description="Example description",
                    include_servers_dat=True,
                    include_options_txt=True,
                ),
            )

            entries = NodeApiService()._client_packs.entries(
                ClientPackSelection(),
                app=cast(App, app),
                include_kubejs_scripts=True,
                include_servers_dat=False,
                include_options_txt=False,
            )

        archive_paths = {entry.archive_path.as_posix() for entry in entries}
        self.assertIn("required.jar", archive_paths)
        self.assertNotIn("overrides/options.txt", archive_paths)
        self.assertNotIn("overrides/servers.dat", archive_paths)

    def test_client_pack_server_name_uses_node_label_when_available(self) -> None:
        service = NodeApiService()
        snapshot = SimpleNamespace(
            profile=SimpleNamespace(label="Yoko"),
            features=SimpleNamespace(mod_web=SimpleNamespace(node_name="yuki")),
        )

        with patch.object(NodeClientPackService, "_known_bot_snapshots", return_value=(snapshot,)):
            server_name = service._client_packs._minecraft_servers_dat_server_name(service._client_packs._node_label())

        self.assertEqual(server_name, "YokoServer")

    def test_client_pack_archive_name_uses_configured_metadata_template(self) -> None:
        app = Mock(spec=Minecraft)
        app.name = "minecraft_alpha"
        app.friendly = "Minecraft Alpha"
        app.cfg = App_Config(
            name="minecraft_alpha",
            instance_key="alpha",
            friendly_name="Minecraft Alpha",
            directory=Path("/tmp/minecraft-alpha"),
            apps_dir=Path("/tmp"),
            mods_dir=None,
            scope="minecraft",
            version=AppVersion(main="1.21.1", loader="fabric", framework="0.16.10"),
            client_pack_metadata=ClientPackMetadataConfig(
                name="Example Pack",
                description="Example description",
                filename_template="{pack_name}-{version}",
            ),
        )

        archive_name = NodeApiService()._client_packs.archive_name(
            app=cast(App, app),
            entries=(),
            request=NodeDownloadRequest(
                pack_purpose=PackPurpose.CLIENT,
                pack_format=PackFormat.MODRINTH,
            ),
            client_pack_version="2026-07-04.2",
        )

        self.assertEqual(archive_name, "Example_Pack-2026-07-04.2.mrpack")

    def test_minecraft_client_pack_content_hash_includes_pack_author(self) -> None:
        app = Mock(spec=Minecraft)
        app.name = "minecraft_alpha"
        app.friendly = "Minecraft Alpha"
        app.cfg = SimpleNamespace(
            version=AppVersion(main="1.21.1", loader="fabric", framework="0.16.10"),
            client_pack_metadata=ClientPackMetadataConfig(
                name="Example Pack",
                description="Example description",
            ),
            notes=None,
            pack_author="First Author",
        )
        service = NodeClientPackService(
            node_name=lambda: "erin",
            require_acl=lambda: cast(Access_Control, Mock()),
            http_exception=node_api._http_exception,
            invalidate_app_state=lambda _app_name: None,
            invalidate_mod_inventory=lambda _app_name: None,
        )
        entries = (ArchiveDataEntry(PurePosixPath("overrides/options.txt"), b"options"),)

        first_hash = asyncio.run(service.content_hash(app=cast(App, app), entries=entries))
        app.cfg.pack_author = "Second Author"
        second_hash = asyncio.run(service.content_hash(app=cast(App, app), entries=entries))

        self.assertNotEqual(first_hash, second_hash)

    def test_client_pack_hash_cache_is_shared_across_game_types_and_keeps_apps_separate(self) -> None:
        service = NodeApiService()._client_packs
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "mod.bin"
            source.write_bytes(b"mod content")
            entries = (ArchiveEntry(source, PurePosixPath("mod.bin")),)
            apps: list[App] = []
            for app_type, scope in ((Minecraft, "minecraft"), (SevenDays, "sevendays")):
                app = Mock(spec=app_type)
                app.name = f"{scope}_alpha"
                app.friendly = "Example Pack"
                app.undead_legacy_installation = None
                app.cfg = App_Config(
                    name=app.name, instance_key="alpha", scope=scope,
                    directory=root, apps_dir=root,
                )
                apps.append(cast(App, app))

            with patch("node_api.client_pack.client_pack_content_hash", wraps=client_pack_content_hash) as compute:
                first_hashes = tuple(asyncio.run(service.content_hash(app=app, entries=entries)) for app in apps)
                cached_hashes = tuple(asyncio.run(service.content_hash(app=app, entries=entries)) for app in apps)

            self.assertEqual(cached_hashes, first_hashes)
            self.assertEqual(compute.call_count, len(apps))

    def test_client_pack_hash_cache_coalesces_concurrent_requests_and_retains_cancelled_workers(self) -> None:
        async def exercise(*, cancel_first: bool) -> None:
            service = NodeApiService()._client_packs
            app = _build_app(Mock())
            entries = (ArchiveDataEntry(PurePosixPath("example.bin"), b"content"),)
            started, release = Event(), Event()

            def compute(
                entries: Collection[WritableArchiveEntry], *, format_name: str,
                expected_file_hashes: Mapping[PurePosixPath, str] | None = None,
                cancelled: Event | None = None,
            ) -> str:
                started.set()
                if not release.wait(timeout=2):
                    raise TimeoutError("Test did not release hashing worker")
                return client_pack_content_hash(
                    entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
                )

            with patch("node_api.client_pack.client_pack_content_hash", side_effect=compute) as calculate:
                first = asyncio.create_task(service.content_hash(app=app, entries=entries))
                second: asyncio.Task[str] | None = None
                try:
                    self.assertTrue(await run_blocking(started.wait, 1))
                    if cancel_first:
                        first.cancel()
                    second = asyncio.create_task(service.content_hash(app=app, entries=entries))
                    await asyncio.sleep(0.02)
                    self.assertEqual(calculate.call_count, 1)
                finally:
                    release.set()
                    tasks = (first,) if second is None else (first, second)
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                if cancel_first:
                    self.assertIsInstance(results[0], asyncio.CancelledError)
                else:
                    self.assertEqual(results[0], results[1])
                self.assertIsInstance(results[1], str)
                self.assertEqual(calculate.call_count, 2 if cancel_first else 1)

        for cancel_first in (False, True):
            with self.subTest(cancel_first=cancel_first):
                asyncio.run(exercise(cancel_first=cancel_first))

    def test_client_pack_changes_are_dirty_before_first_publication(self) -> None:
        app = _build_app(Mock())
        persisted_overrides: list[dict[str, object]] = []
        app.set_instance_config_change_handler(
            lambda changed_app: persisted_overrides.append(dict(changed_app.instance_config_overrides))
        )

        app.invalidate_client_pack_content()

        self.assertTrue(app.cfg.client_pack_content_dirty)
        self.assertTrue(persisted_overrides[-1]["client_pack_content_dirty"])

    def test_saved_names_automatically_supply_a_client_pack_changelog(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mod = Mock(spec=Mod)
            mod.name = "eko"
            mod.path = root / "Mods" / mod.name
            mod.native_metadata_id.return_value = "EkoZombieNames_UL"
            path = mod.path / "Config/SupporterNames.txt"
            path.parent.mkdir(parents=True)
            path.write_text("Alice\n", encoding="utf-8")
            manager = Mock()
            manager.list_mods.return_value = (mod,)
            app = _build_app(manager)
            app.directory = root
            app.scope = "sevendays"
            snapshot = ClientPackModSnapshot(name=mod.name, friendly="Eko", version="1.0")
            app.cfg.client_pack_published_mods = (snapshot,)
            app.cfg.client_pack_published_hash = "a" * 64
            service = NodeApiService()
            acl = Mock(spec=Access_Control)
            acl.perm_check = AsyncMock()
            service.set_acl(acl)
            groups = load_name_groups(app)
            assert groups is not None
            group = groups[0]

            saved = asyncio.run(service.app_games.update_name_group(
                app=app,
                group_id=group.group_id,
                update=NodeNameGroupUpdate(names=("Alice", "Bob"), expected_revision=group.revision),
                actor_user_id=42,
            ))

            self.assertEqual(path.read_text(encoding="utf-8"), "Alice\nBob\n")
            self.assertTrue(app.cfg.client_pack_content_dirty)
            self.assertEqual(app.cfg.client_pack_name_changes[0].original_revision, group.revision)
            with patch.object(service._client_packs, "default_mod_snapshots", return_value=(snapshot,)):
                changelog = service._client_packs.automated_changelog(app)
                self.assertEqual(changelog, f"Updated names lists:\n- {saved.label}")
                app.publish_client_pack("b" * 64, changelog=changelog, mods=(snapshot,))
                self.assertEqual(service._client_packs.automated_changelog(app), "No automated client-pack changes detected.")
            self.assertEqual(app.cfg.client_pack_published_changelog, changelog)
            self.assertEqual(app.instance_config_overrides["client_pack_name_changes"], [])

    def test_pending_names_entries_survive_reload_without_duplicates_and_support_reverts(self) -> None:
        app = _build_app(Mock())
        persisted_overrides: list[dict[str, object]] = []
        app.set_instance_config_change_handler(
            lambda changed_app: persisted_overrides.append(dict(changed_app.instance_config_overrides))
        )
        first = NameGroup("rebirth:RandomNamesGroup1", "Rebirth Light · Zombies", revision="b" * 64)
        second = NameGroup("rebirth:RandomNamesGroup2", "Rebirth Light · Feral", revision="d" * 64)
        app.record_client_pack_name_change(first, previous_revision="a" * 64)
        app.record_client_pack_name_change(replace(first, revision="c" * 64), previous_revision=first.revision)
        app.record_client_pack_name_change(second, previous_revision="e" * 64)

        app.cfg = App_Config.model_validate({**app.cfg.model_dump(), **persisted_overrides[-1]})
        self.assertEqual(len(app.cfg.client_pack_name_changes), 2)
        self.assertEqual(len(persisted_overrides), 2)
        self.assertTrue(app.cfg.client_pack_content_dirty)
        service = NodeApiService()._client_packs
        with patch.object(service, "default_mod_snapshots", return_value=()):
            self.assertEqual(
                service.automated_changelog(app),
                f"Updated names lists:\n- {second.label}\n- {first.label}",
            )
        app.record_client_pack_name_change(replace(first, revision="a" * 64), previous_revision="c" * 64)
        self.assertEqual(tuple(change.group_id for change in app.cfg.client_pack_name_changes), (second.group_id,))
        app.record_client_pack_name_change(replace(second, revision="e" * 64), previous_revision=second.revision)
        self.assertEqual(app.cfg.client_pack_name_changes, ())
        self.assertEqual(persisted_overrides[-1]["client_pack_name_changes"], [])

    def test_unchanged_names_and_rejected_publications_preserve_pending_entries(self) -> None:
        app = _build_app(Mock())
        group = NameGroup("eko:custom", "Eko names", revision="b" * 64)
        with patch.object(app, "persist_instance_config_overrides") as persist:
            app.record_client_pack_name_change(group, previous_revision=group.revision)
            persist.assert_not_called()
            self.assertEqual(app.cfg.client_pack_name_changes, ())
        app.record_client_pack_name_change(group, previous_revision="a" * 64)
        changes = app.cfg.client_pack_name_changes
        with self.assertRaisesRegex(ValueError, "must be at most"):
            app.publish_client_pack("a" * 64, changelog="x" * (CLIENT_PACK_CHANGELOG_MAX_LENGTH + 1))
        self.assertEqual(app.cfg.client_pack_name_changes, changes)

    def test_names_changelog_is_appended_to_automated_mod_changes(self) -> None:
        app = _build_app(Mock())
        group = NameGroup("eko:custom", "Eko names", revision="b" * 64)
        app.record_client_pack_name_change(group, previous_revision="a" * 64)
        snapshot = ClientPackModSnapshot(name="alpha.jar", friendly="Alpha", version="2.0")
        service = NodeApiService()._client_packs
        with patch.object(service, "default_mod_snapshots", return_value=(snapshot,)):
            self.assertEqual(
                service.automated_changelog(app),
                "Initial client pack contents:\n- Alpha (2.0)\n\nUpdated names lists:\n- Eko names",
            )
            app.cfg.client_pack_published_hash = "a" * 64
            app.cfg.client_pack_published_mods = (snapshot.model_copy(update={"version": "1.0"}),)
            self.assertEqual(
                service.automated_changelog(app),
                "Updated mods:\n- Alpha: 1.0 -> 2.0\n\nUpdated names lists:\n- Eko names",
            )

    def test_publication_adds_missing_names_entries_without_duplicating_existing_entries(self) -> None:
        changes = (
            ClientPackNameChange(group_id="eko:custom", label="Eko names", original_revision="a" * 64),
            ClientPackNameChange(group_id="rebirth:RandomNamesGroup1", label="Rebirth zombies:", original_revision="b" * 64),
        )
        for notes in (
            "", "Manual notes.", "Updated names lists:\n- Eko names", "Added mods:\n- Eko names",
            "Updated names lists:\n- Eko names\n- Rebirth zombies:",
        ):
            with self.subTest(notes=notes):
                app = _build_app(Mock())
                app.cfg.client_pack_name_changes = changes
                app.publish_client_pack("c" * 64, changelog=notes)
                published = app.cfg.client_pack_published_changelog
                assert published is not None
                self.assertIn("Updated names lists:\n", published)
                self.assertEqual(published.count("- Rebirth zombies:"), 1)
                self.assertEqual(published.count("- Eko names"), 2 if notes.startswith("Added mods:") else 1)
                self.assertEqual(app.cfg.client_pack_name_changes, ())

    def test_failed_publication_persistence_restores_pack_state_and_pending_names(self) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_published_hash = "a" * 64
        app.cfg.client_pack_published_version = "2026-07-03"
        app.cfg.client_pack_published_changelog = "Previous release."
        group = NameGroup("eko:custom", "Eko names", revision="b" * 64)
        app.record_client_pack_name_change(group, previous_revision="a" * 64)
        original_config = app.cfg
        original_state = app.cfg.model_dump()
        with patch.object(app, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with self.assertRaisesRegex(OSError, "Disk full"):
                app.publish_client_pack("c" * 64, changelog="New release.")
        self.assertIs(app.cfg, original_config)
        self.assertEqual(app.cfg.model_dump(), original_state)
        app.publish_client_pack("c" * 64, changelog="New release.")
        self.assertEqual(app.cfg.client_pack_name_changes, ())
        self.assertEqual(app.cfg.client_pack_published_changelog, "New release.\n\nUpdated names lists:\n- Eko names")

    def test_matching_content_hash_does_not_clear_pending_names_changes(self) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_published_hash = "a" * 64
        app.record_client_pack_name_change(NameGroup("eko:custom", "Eko names", revision="b" * 64), previous_revision="a" * 64)
        changes = app.cfg.client_pack_name_changes
        app.record_client_pack_content_hash(app.cfg.client_pack_published_hash)
        self.assertTrue(app.cfg.client_pack_content_dirty)
        self.assertEqual(app.cfg.client_pack_name_changes, changes)

    def test_names_save_waits_for_publication_before_recording_the_next_release(self) -> None:
        async def exercise() -> None:
            app = _build_app(Mock(reload_mods=AsyncMock()))
            service = NodeApiService()
            acl = Mock(spec=Access_Control)
            acl.perm_check = AsyncMock()
            service.set_acl(acl)
            preflight_started, finish_publication = asyncio.Event(), asyncio.Event()
            saved = NameGroup("eko:custom", "Eko names", revision="b" * 64)

            async def preflight(**_kwargs: object) -> None:
                preflight_started.set()
                await finish_publication.wait()

            with (
                patch.object(service._client_packs, "entries", return_value=(ArchiveDataEntry(PurePosixPath("mod.bin"), b"mod"),)),
                patch.object(service._client_packs, "content_hash", new=AsyncMock(return_value="a" * 64)),
                patch.object(service._client_packs, "default_mod_snapshots", return_value=()),
                patch.object(service._client_packs, "_preflight_curseforge_client_pack", new=preflight),
                patch("node_api.app_game_service.save_name_group", return_value=saved) as save,
            ):
                publishing = asyncio.create_task(service.publish_client_pack_config(
                    app=app, update=NodeClientPackPublishRequest(changelog="Initial release."), actor_user_id=42,
                ))
                saving: asyncio.Task[NameGroup] | None = None
                try:
                    await asyncio.wait_for(preflight_started.wait(), timeout=2)
                    saving = asyncio.create_task(service.app_games.update_name_group(
                        app=app, group_id=saved.group_id,
                        update=NodeNameGroupUpdate(names=("New",), expected_revision="a" * 64), actor_user_id=42,
                    ))
                    await asyncio.sleep(0)
                    save.assert_not_called()
                finally:
                    finish_publication.set()
                    await publishing
                    if saving is not None:
                        await saving
            self.assertTrue(app.cfg.client_pack_content_dirty)
            self.assertEqual(tuple(change.group_id for change in app.cfg.client_pack_name_changes), (saved.group_id,))
            self.assertEqual(app.cfg.client_pack_published_changelog, "Initial release.")

        asyncio.run(exercise())

    def test_publication_reports_a_validation_error_if_automatic_names_notes_exceed_the_limit(self) -> None:
        app = _build_app(Mock(reload_mods=AsyncMock()))
        app.record_client_pack_name_change(NameGroup("eko:custom", "Eko names", revision="b" * 64), previous_revision="a" * 64)
        service = NodeApiService()
        acl = Mock(spec=Access_Control)
        acl.perm_check = AsyncMock()
        service.set_acl(acl)
        changes = app.cfg.client_pack_name_changes
        with (
            patch.object(service._client_packs, "entries", return_value=(ArchiveDataEntry(PurePosixPath("mod.bin"), b"mod"),)),
            patch.object(service._client_packs, "content_hash", new=AsyncMock(return_value="a" * 64)),
            patch.object(service._client_packs, "default_mod_snapshots", return_value=()),
            patch.object(service._client_packs, "_preflight_curseforge_client_pack", new=AsyncMock()),
        ):
            with self.assertRaisesRegex(HTTPException, "must be at most") as invalid:
                asyncio.run(service.publish_client_pack_config(
                    app=app,
                    update=NodeClientPackPublishRequest(changelog="x" * CLIENT_PACK_CHANGELOG_MAX_LENGTH), actor_user_id=42,
                ))
        self.assertEqual(invalid.exception.status_code, 400)
        self.assertEqual(app.cfg.client_pack_name_changes, changes)
        self.assertIsNone(app.cfg.client_pack_published_hash)

    def test_publish_client_pack_requires_changelog(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires a changelog"):
            NodeClientPackPublishRequest(changelog="   ")

    def test_client_pack_publish_flag_requires_a_client_pack_request(self) -> None:
        app = _build_app(Mock(reload_mods=AsyncMock()))

        with self.assertRaisesRegex(HTTPException, "requires a client-pack request") as raised:
            asyncio.run(
                NodeApiService().build_mod_download_response(
                    app=app,
                    request=NodeDownloadRequest(
                        publish_client_pack=True,
                        publish_changelog="This is not a client-pack request.",
                    ),
                )
            )

        self.assertEqual(raised.exception.status_code, 400)

    def test_publish_client_pack_config_while_running_saves_default_pack_without_downloading(
        self,
    ) -> None:
        manager = Mock()
        manager.reload_mods = AsyncMock()
        app = _build_app(manager, running=True)
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with TemporaryDirectory() as temp_dir:
            app.directory = Path(temp_dir)
            with (
                patch(
                    "node_api.client_pack.build_client_pack_entries",
                    return_value=(Mock(),),
                ),
                patch.object(
                    service._client_packs,
                    "content_hash",
                    new=AsyncMock(return_value="a" * 64),
                ),
                patch.object(
                    service._client_packs,
                    "default_mod_snapshots",
                    return_value=(ClientPackModSnapshot(name="alpha.jar", friendly="Alpha", version="1.0.0"),),
                ),
                patch("apps._app.next_client_pack_version", return_value="2026-07-04"),
            ):
                result = asyncio.run(
                    service.publish_client_pack_config(
                        app=app,
                        update=NodeClientPackPublishRequest(changelog="Initial release."),
                        actor_user_id=42,
                    )
                )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.admin)
        self.assertEqual(result["published_version"], "2026-07-04")
        self.assertEqual(app.cfg.client_pack_published_hash, "a" * 64)
        self.assertEqual(app.cfg.client_pack_published_changelog, "Initial release.")
        self.assertEqual(
            app.cfg.client_pack_releases,
            (ClientPackRelease(version="2026-07-04", changelog="Initial release."),),
        )
        self.assertEqual(
            app.cfg.client_pack_published_mods,
            (ClientPackModSnapshot(name="alpha.jar", friendly="Alpha", version="1.0.0"),),
        )
        self.assertFalse(app.cfg.client_pack_content_dirty)

    def test_publish_minecraft_client_pack_config_requires_curseforge_preflight(
        self,
    ) -> None:
        manager = Mock()
        manager.reload_mods = AsyncMock()
        app = Mock(spec=Minecraft)
        app.name = "minecraft_alpha"
        app.friendly = "Minecraft Alpha"
        app.next_client_pack_version = "2026-08-11"
        app.has_mod_manager = manager
        app.mod_capabilities = SimpleNamespace(supports_client_pack=True)
        app.cfg = App_Config(
            name=app.name,
            instance_key="alpha",
            friendly_name=app.friendly,
            directory=Path("."),
            apps_dir=Path("."),
            mods_dir=None,
            scope="minecraft",
            version=AppVersion(main="1.21.1", loader="fabric", framework="0.16.10"),
        )
        acl = Mock()
        acl.perm_check = AsyncMock()
        service = NodeApiService()
        service.set_acl(cast(Any, acl))

        with (
            patch.object(
                service._client_packs,
                "entries",
                return_value=(ArchiveDataEntry(PurePosixPath("overrides/options.txt"), b"options"),),
            ),
            patch.object(
                service._client_packs,
                "content_hash",
                new=AsyncMock(return_value="a" * 64),
            ),
            patch.object(
                service._client_packs,
                "default_mod_snapshots",
                return_value=(),
            ),
            patch(
                "node_api.client_pack.preflight_minecraft_pack",
                new=AsyncMock(
                    side_effect=MinecraftPackExportError("Unsupported CurseForge loader: unsupported")
                ),
            ) as preflight_pack,
        ):
            with self.assertRaisesRegex(HTTPException, "CurseForge client-pack preflight failed") as raised:
                asyncio.run(
                    service.publish_client_pack_config(
                        app=cast(App, app),
                        update=NodeClientPackPublishRequest(changelog="Initial release."),
                        actor_user_id=42,
                    )
                )

        self.assertEqual(raised.exception.status_code, 409)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.admin)
        preflight_pack.assert_awaited_once()
        export_spec = preflight_pack.await_args_list[0].args[1]
        self.assertEqual(export_spec.format, PackFormat.CURSEFORGE)
        self.assertEqual(export_spec.purpose, PackPurpose.CLIENT)
        app.publish_client_pack.assert_not_called()

    def test_publish_client_pack_keeps_version_when_content_hash_is_unchanged(
        self,
    ) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_published_hash = "a" * 64
        app.cfg.client_pack_published_version = "2026-07-04"
        app.cfg.client_pack_content_dirty = True

        with patch("apps._app.next_client_pack_version") as next_version:
            published_version = app.publish_client_pack(
                "a" * 64,
                changelog="Clarified release notes.",
            )

        next_version.assert_not_called()
        self.assertEqual(published_version, "2026-07-04")
        self.assertEqual(app.cfg.client_pack_published_changelog, "Clarified release notes.")
        self.assertEqual(
            app.cfg.client_pack_releases,
            (ClientPackRelease(version="2026-07-04", changelog="Clarified release notes."),),
        )
        self.assertFalse(app.cfg.client_pack_content_dirty)

    def test_publish_client_pack_rejects_duplicate_mod_snapshots_before_persisting(
        self,
    ) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_content_dirty = True

        with self.assertRaisesRegex(ValueError, "duplicate.jar"):
            app.publish_client_pack(
                "a" * 64,
                changelog="Initial release.",
                mods=(
                    ClientPackModSnapshot(name="duplicate.jar", friendly="Duplicate"),
                    ClientPackModSnapshot(name="duplicate.jar", friendly="Duplicate"),
                ),
            )

        self.assertEqual(app.cfg.client_pack_published_mods, ())
        self.assertTrue(app.cfg.client_pack_content_dirty)

    def test_publish_client_pack_retains_previous_release_changelogs(self) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_published_hash = "a" * 64
        app.cfg.client_pack_published_version = "2026-07-03"
        app.cfg.client_pack_published_changelog = "Initial release."

        with patch("apps._app.next_client_pack_version", return_value="2026-07-04"):
            app.publish_client_pack("b" * 64, changelog="Added renderer options.")

        self.assertEqual(
            app.cfg.client_pack_releases,
            (
                ClientPackRelease(version="2026-07-03", changelog="Initial release."),
                ClientPackRelease(version="2026-07-04", changelog="Added renderer options."),
            ),
        )
        self.assertEqual(
            app.instance_config_overrides["client_pack_releases"],
            [
                {"version": "2026-07-03", "changelog": "Initial release."},
                {"version": "2026-07-04", "changelog": "Added renderer options."},
            ],
        )

    def test_client_pack_releases_reconciles_current_release_into_incomplete_history(
        self,
    ) -> None:
        app = _build_app(Mock())
        app.cfg.client_pack_published_version = "2026-07-04.3"
        app.cfg.client_pack_published_changelog = "Current changes."
        app.cfg.client_pack_releases = (
            ClientPackRelease(version="2026-07-04", changelog="Initial release."),
        )

        self.assertEqual(
            app.client_pack_releases,
            (
                ClientPackRelease(version="2026-07-04", changelog="Initial release."),
                ClientPackRelease(version="2026-07-04.3", changelog="Current changes."),
            ),
        )
        self.assertEqual(
            app.instance_config_overrides["client_pack_releases"],
            [
                {"version": "2026-07-04", "changelog": "Initial release."},
                {"version": "2026-07-04.3", "changelog": "Current changes."},
            ],
        )

    def test_missing_client_overrides_directory_creates_logged_yukibot_fallback(
        self,
    ) -> None:
        app = _build_app(Mock())
        with TemporaryDirectory() as temp_dir:
            app.directory = Path(temp_dir)
            app.cfg.client_overrides_dir = Path(temp_dir) / "client-overrides"

            with self.assertLogs("node_api.client_pack", level="WARNING") as captured:
                resolved = NodeClientPackService.overrides_dir(app)

            assert resolved is not None
            self.assertEqual(resolved, Path(temp_dir) / ".yukibot" / "client-overrides")
            self.assertTrue(resolved.is_dir())
        self.assertIn("Created fallback client overrides directory", "\n".join(captured.output))

    def test_mutate_app_start_blocks_when_another_app_is_running(self) -> None:
        service = NodeApiService()
        manager = Mock()
        manager.start_blocker = Mock(
            return_value=AppStartBlocker(
                kind=AppStartBlockerKind.SAME_SCOPE,
                message="Cannot start Minecraft Alpha; Factorio Lab is already running for scope `minecraft`.",
                blocking_app_name="factorio_lab",
                blocking_app_friendly="Factorio Lab",
            )
        )
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        app = _build_app(Mock())

        with self.assertRaises(Exception) as raised:
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.START),
                    actor_user_id=42,
                )
            )

        self.assertEqual(getattr(raised.exception, "status_code"), 409)

    def test_mutate_app_sets_steam_game_server_login_token_without_auditing_secret(self) -> None:
        app = _build_app(Mock(), app_type=_SteamGameServerLoginTokenApp)
        steam_app = cast(_SteamGameServerLoginTokenApp, app)
        steam_app._steam_game_server_login_token = None
        service = NodeApiService()
        service.set_manager(cast(Any, Mock()))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        runtime_summary = NodeAppRuntimeSummary(
            running=False,
            enabled=True,
            version=None,
            player_count=None,
            player_capacity=None,
            relay_support=steam_app.chat_relay_support,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )

        with (
            patch.object(service, "build_app_runtime_summary", new=AsyncMock(return_value=runtime_summary)),
            patch("node_api.app_state.audit_log") as audit_log,
        ):
            result = asyncio.run(
                service.mutate_app(
                    app=steam_app,
                    mutation=NodeAppTokenRequest(steam_game_server_login_token="  token-value  "),
                    actor_user_id=42,
                )
            )

        self.assertEqual(steam_app._steam_game_server_login_token, "token-value")
        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        audit_log.assert_called_once_with(
            "node.app.steam_game_server_login_token.updated",
            actor_user_id=42,
            node=service.node_name,
            app_name=steam_app.name,
            scope=steam_app.scope,
            configured=True,
        )
        self.assertEqual(result.action, NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN)
        self.assertEqual(result.message, "Updated Steam game server login token for Minecraft Alpha.")

    def test_mutate_app_clears_steam_game_server_login_token(self) -> None:
        app = _build_app(Mock(), app_type=_SteamGameServerLoginTokenApp)
        steam_app = cast(_SteamGameServerLoginTokenApp, app)
        steam_app._steam_game_server_login_token = "token-value"
        service = NodeApiService()
        service.set_manager(cast(Any, Mock()))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        runtime_summary = NodeAppRuntimeSummary(
            running=False,
            enabled=True,
            version=None,
            player_count=None,
            player_capacity=None,
            relay_support=steam_app.chat_relay_support,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )

        with (
            patch.object(service, "build_app_runtime_summary", new=AsyncMock(return_value=runtime_summary)),
            patch("node_api.app_state.audit_log") as audit_log,
        ):
            result = asyncio.run(
                service.mutate_app(
                    app=steam_app,
                    mutation=NodeAppActionRequest(
                        action=NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN
                    ),
                    actor_user_id=42,
                )
            )

        self.assertIsNone(steam_app._steam_game_server_login_token)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        audit_log.assert_called_once_with(
            "node.app.steam_game_server_login_token.cleared",
            actor_user_id=42,
            node=service.node_name,
            app_name=steam_app.name,
            scope=steam_app.scope,
            configured=False,
        )
        self.assertEqual(result.action, NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN)
        self.assertEqual(result.message, "Removed Steam game server login token from Minecraft Alpha.")

    def test_mutate_app_redacts_game_server_login_token_writer_failures(self) -> None:
        app = _build_app(Mock(), app_type=_LeakySteamGameServerLoginTokenApp)
        steam_app = cast(_LeakySteamGameServerLoginTokenApp, app)
        service = NodeApiService()
        service.set_manager(cast(Any, Mock()))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        token = "token-value"

        with self.assertRaises(Exception) as raised:
            asyncio.run(
                service.mutate_app(
                    app=steam_app,
                    mutation=NodeAppTokenRequest(steam_game_server_login_token=token),
                    actor_user_id=42,
                )
            )

        self.assertEqual(getattr(raised.exception, "status_code"), 400)
        self.assertEqual(getattr(raised.exception, "detail"), "Unable to update the Steam game server login token.")
        self.assertNotIn(token, str(raised.exception))
        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)

    def test_mutate_app_disable_updates_enabled_state(self) -> None:
        app = _build_app(Mock())
        app.cfg.enabled = True
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.toggle = Mock()
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=False,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            result = asyncio.run(
                service._app_mutations.mutate(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.DISABLE),
                    actor_user_id=42,
                )
            )

        manager.toggle.assert_called_once_with(app.name, False)
        self.assertEqual(result.action, NodeAppMutationAction.DISABLE)

    def test_mutate_app_rename_updates_friendly_name(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.set_app_friendly_name = Mock(
            side_effect=lambda current_app, friendly_name: (
                setattr(current_app, "friendly", friendly_name) or friendly_name
            )
        )
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            result = asyncio.run(
                service.mutate_app(
                    app=app, mutation=NodeAppRenameRequest(friendly_name="Demo Alpha"), actor_user_id=42
                )
            )

        manager.set_app_friendly_name.assert_called_once_with(app, "Demo Alpha")
        self.assertEqual(result.action, NodeAppMutationAction.RENAME)
        self.assertEqual(result.app_friendly, "Demo Alpha")
        self.assertEqual(result.message, "Renamed Minecraft Alpha to Demo Alpha.")

    def test_mutate_app_update_details_persists_notes_and_notice_flags(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)

        def _update_details(current_app: _DummyApp, details: object) -> str:
            setattr(current_app, "friendly", "Demo Alpha")
            current_app.cfg.notes = "Main shard"
            current_app.cfg.lifecycle_notice_started = False
            current_app.cfg.lifecycle_notice_stopped = True
            current_app.cfg.lifecycle_notice_crashed = False
            return "Demo Alpha"

        manager.update_app_details = Mock(side_effect=_update_details)
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            result = asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppDetailsRequest(
                        expected_revision=service.build_property_entry(app).property_values().revision,
                        friendly_name="Demo Alpha",
                        title_font_preset=AppTitleFont.MINECRAFT_TEN.value,
                        notes="Main shard",
                        lifecycle_notice_started=False,
                        lifecycle_notice_stopped=True,
                        lifecycle_notice_crashed=False,
                        rcon_requires_online_players=False,
                        disabled_activity_provider_ids=("day",),
                        running_cpu_points=3,
                        running_ram_points=7,
                        startup_cpu_points=None,
                        startup_ram_points=None,
                        steam_update_enabled=True,
                        steam_update_selected_branch="latest_experimental",
                    ),
                    actor_user_id=42,
                )
            )

        details = manager.update_app_details.call_args.args[1]
        with self.assertRaises(HTTPException) as conflict:
            asyncio.run(service.mutate_app(app=app, mutation=details, actor_user_id=42))
        self.assertEqual(conflict.exception.status_code, 412)
        manager.update_app_details.assert_called_once()
        self.assertEqual(details.title_font_preset, AppTitleFont.MINECRAFT_TEN.value)
        self.assertEqual(details.running_cpu_points, 3)
        self.assertEqual(details.running_ram_points, 7)
        self.assertIsNone(details.startup_cpu_points)
        self.assertIsNone(details.startup_ram_points)
        self.assertFalse(details.rcon_requires_online_players)
        self.assertEqual(details.disabled_activity_provider_ids, ("day",))
        self.assertTrue(details.steam_update_enabled)
        self.assertEqual(details.steam_update_selected_branch, "latest_experimental")
        self.assertEqual(result.action, NodeAppMutationAction.UPDATE_DETAILS)
        self.assertEqual(result.app_friendly, "Demo Alpha")
        self.assertEqual(result.message, "Updated details for Demo Alpha.")

    def test_mutate_app_update_details_reserves_only_changed_update_configuration(self) -> None:
        app = _build_app(Mock())
        app.cfg.steam_update = SteamUpdateConfig(app_id=294420)
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.update_app_details = Mock(return_value="Demo Alpha")
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        service._app_update_operations.has_active_update_operation = Mock(return_value=True)
        service._app_update_operations.ensure_update_configuration_available = Mock()
        runtime_summary = NodeAppRuntimeSummary(
            running=False,
            enabled=True,
            version=None,
            player_count=None,
            player_capacity=None,
            relay_support=app.chat_relay_support,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )

        async def _update_details(selected_branch: str) -> None:
            await service.mutate_app(
                app=app,
                mutation=NodeAppDetailsRequest(
                    friendly_name="Demo Alpha",
                    notes="Main shard",
                    lifecycle_notice_started=False,
                    lifecycle_notice_stopped=True,
                    lifecycle_notice_crashed=False,
                    running_cpu_points=3,
                    running_ram_points=7,
                    startup_cpu_points=None,
                    startup_ram_points=None,
                    steam_update_enabled=True,
                    steam_update_selected_branch=selected_branch,
                ),
                actor_user_id=42,
            )

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(return_value=runtime_summary),
        ):
            asyncio.run(_update_details("PUBLIC"))
            service._app_update_operations.ensure_update_configuration_available.assert_not_called()

            asyncio.run(_update_details("beta"))

        service._app_update_operations.ensure_update_configuration_available.assert_called_once_with(app)

    def test_mutate_app_blocks_lifecycle_changes_while_update_work_is_active(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.delete_instance = AsyncMock()
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        service._app_update_operations.ensure_no_active_update_operation = Mock(
            side_effect=HTTPException(409, "Update work is active.")
        )

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.START),
                    actor_user_id=42,
                )
            )
        self.assertEqual(raised.exception.status_code, 409)
        manager.start_blocker.assert_not_called()

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.DELETE),
                    actor_user_id=42,
                )
            )
        self.assertEqual(raised.exception.status_code, 409)
        manager.delete_instance.assert_not_awaited()

    def test_mutate_app_update_waits_for_an_active_lifecycle_change(self) -> None:
        async def _run() -> None:
            app = _build_app(Mock())
            manager = Mock()
            service = NodeApiService()
            service.set_manager(cast(Any, manager))
            acl = Mock()
            acl.perm_check = AsyncMock()
            service.set_acl(cast(Any, acl))
            release_lifecycle_task = asyncio.Event()

            async def _wait_for_lifecycle_change() -> None:
                await release_lifecycle_task.wait()

            lifecycle_task = asyncio.create_task(_wait_for_lifecycle_change())
            service._app_mutations._tasks[app.name.casefold()] = lifecycle_task
            try:
                with self.assertRaises(HTTPException) as raised:
                    await service.mutate_app(
                        app=app,
                        mutation=NodeAppActionRequest(action=NodeAppMutationAction.UPDATE),
                        actor_user_id=42,
                    )
                self.assertEqual(raised.exception.status_code, 409)
                self.assertFalse(service._app_update_operations.has_active_update_operation(app))
            finally:
                release_lifecycle_task.set()
                await lifecycle_task

        asyncio.run(_run())

    def test_mutate_app_update_rechecks_lifecycle_after_authorisation(self) -> None:
        async def _run() -> None:
            app = _build_app(Mock())
            manager = Mock()
            service = NodeApiService()
            service.set_manager(cast(Any, manager))
            permission_started = asyncio.Event()
            release_permission = asyncio.Event()

            async def _permit(*_args: object) -> None:
                permission_started.set()
                await release_permission.wait()

            acl = Mock()
            acl.perm_check = AsyncMock(side_effect=_permit)
            service.set_acl(cast(Any, acl))
            release_lifecycle_task = asyncio.Event()

            async def _wait_for_lifecycle_change() -> None:
                await release_lifecycle_task.wait()

            update_task = asyncio.create_task(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.UPDATE),
                    actor_user_id=42,
                )
            )
            await permission_started.wait()
            lifecycle_task = asyncio.create_task(_wait_for_lifecycle_change())
            service._app_mutations._tasks[app.name.casefold()] = lifecycle_task
            release_permission.set()
            try:
                with self.assertRaises(HTTPException) as raised:
                    await update_task
                self.assertEqual(raised.exception.status_code, 409)
                self.assertFalse(service._app_update_operations.has_active_update_operation(app))
            finally:
                release_lifecycle_task.set()
                await lifecycle_task

        asyncio.run(_run())

    def test_mutate_app_update_details_passes_relay_advancement_toggle(self) -> None:
        app = _build_app(Mock(), app_type=_RelayApp)
        app.apply_relay_advancements_enabled(True)
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.update_app_details = Mock(return_value="Demo Alpha")
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppDetailsRequest(
                        friendly_name="Demo Alpha",
                        notes="Main shard",
                        lifecycle_notice_started=False,
                        lifecycle_notice_stopped=True,
                        lifecycle_notice_crashed=False,
                        relay_advancements_enabled=False,
                        running_cpu_points=3,
                        running_ram_points=7,
                        startup_cpu_points=None,
                        startup_ram_points=None,
                    ),
                    actor_user_id=42,
                )
            )

        manager.update_app_details.assert_called_once()
        details = manager.update_app_details.call_args.args[1]
        self.assertFalse(details.relay_advancements_enabled)

    def test_mutate_app_update_details_passes_generic_relay_notice_toggles(
        self,
    ) -> None:
        class _RelayNoticeApp(_DummyApp):
            relay_notice_player_session_supported = True
            relay_notice_player_death_supported = True
            relay_notice_progress_supported = True

            @property
            def relay_progress_notice_term(self) -> str:
                return "Research"

        app = _build_app(Mock(), app_type=_RelayNoticeApp)
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.update_app_details = Mock(return_value="Demo Alpha")
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppDetailsRequest(
                        friendly_name="Demo Alpha",
                        notes="Main shard",
                        lifecycle_notice_started=False,
                        lifecycle_notice_stopped=True,
                        lifecycle_notice_crashed=False,
                        relay_notice_player_session=False,
                        relay_notice_player_death=False,
                        relay_notice_progress=False,
                        running_cpu_points=3,
                        running_ram_points=7,
                        startup_cpu_points=None,
                        startup_ram_points=None,
                    ),
                    actor_user_id=42,
                )
            )

        manager.update_app_details.assert_called_once()
        details = manager.update_app_details.call_args.args[1]
        self.assertFalse(details.relay_notice_player_session)
        self.assertFalse(details.relay_notice_player_death)
        self.assertFalse(details.relay_notice_progress)

    def test_mutate_app_update_details_allows_single_resource_startup_override(
        self,
    ) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.update_app_details = Mock(return_value="Demo Alpha")
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppDetailsRequest(
                        friendly_name="Demo Alpha",
                        notes="Main shard",
                        lifecycle_notice_started=False,
                        lifecycle_notice_stopped=True,
                        lifecycle_notice_crashed=False,
                        running_cpu_points=3,
                        running_ram_points=7,
                        startup_cpu_points=None,
                        startup_ram_points=9,
                    ),
                    actor_user_id=42,
                )
            )

        manager.update_app_details.assert_called_once()
        details = manager.update_app_details.call_args.args[1]
        self.assertIsNone(details.startup_cpu_points)
        self.assertEqual(details.startup_ram_points, 9)

    def test_mutate_app_select_update_branch_uses_updater(self) -> None:
        app = _build_app(Mock())
        app.updater = Mock()
        app.updater.select_branch.return_value = AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD,
            provider_label="SteamCMD",
            app_id=294420,
            selected_branch_id="latest_experimental",
            selected_branch_label="Experimental",
            branches=(
                AppUpdateBranchState(branch_id="public", label="Stable", selected=False),
                AppUpdateBranchState(branch_id="latest_experimental", label="Experimental", selected=True),
            ),
            supports_verify=True,
        )
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            result = asyncio.run(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppBranchRequest(update_branch_id="latest_experimental"),
                    actor_user_id=42,
                )
            )

        app.updater.select_branch.assert_called_once_with("latest_experimental")
        self.assertEqual(result.action, NodeAppMutationAction.SELECT_UPDATE_BRANCH)
        self.assertEqual(result.message, "Selected update branch Experimental for Minecraft Alpha.")

    def test_mutate_app_update_queues_a_durable_updater_operation(self) -> None:
        app = _build_app(Mock())
        app.updater = Mock()
        app.updater.status.return_value = None
        update_started = asyncio.Event()
        allow_update_completion = asyncio.Event()

        async def _update_selected() -> AppUpdateOperationResult:
            update_started.set()
            await allow_update_completion.wait()
            return AppUpdateOperationResult(
                kind=AppUpdateOperationKind.UPDATE,
                message="Updated Minecraft Alpha on Steam branch Stable.",
                selected_branch_id="public",
                selected_branch_label="Stable",
            )

        app.updater.update_selected = AsyncMock(side_effect=_update_selected)
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):
            async def _run() -> tuple[NodeAppMutationResult, NodeOperationRecord]:
                result = await service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.UPDATE),
                    actor_user_id=42,
                )
                if result.operation_id is None:
                    raise AssertionError("Update mutation did not return an operation ID.")
                try:
                    await update_started.wait()
                    operation_view = service.operation_api.get_operation(
                        operation_id=result.operation_id,
                        kind=NodeOperationKind.APP_UPDATE,
                        app_name=app.name,
                    )
                    self.assertFalse(operation_view.cancellable)
                    with self.assertRaisesRegex(
                        ValueError,
                        "not in a cancellable state",
                    ):
                        await service.operation_api.cancel_operation(
                            operation_id=result.operation_id,
                            actor_user_id=42,
                            kind=NodeOperationKind.APP_UPDATE,
                            app_name=app.name,
                        )
                finally:
                    allow_update_completion.set()
                for _ in range(20):
                    operation = service.operations.get(result.operation_id)
                    if operation.state.terminal:
                        return result, operation
                    await asyncio.sleep(0)
                raise AssertionError("Update operation did not finish.")

            result, operation = asyncio.run(_run())

        app.updater.update_selected.assert_awaited_once()
        self.assertEqual(result.action, NodeAppMutationAction.UPDATE)
        self.assertEqual(result.message, "Update queued for Minecraft Alpha.")
        self.assertIsNotNone(result.operation_id)
        self.assertEqual(operation.kind, NodeOperationKind.APP_UPDATE)
        self.assertEqual(operation.app_name, app.name)
        self.assertEqual(operation.state, NodeOperationState.SUCCEEDED)
        self.assertEqual(operation.summary, "Updated Minecraft Alpha on Steam branch Stable.")
        self.assertEqual(
            service.operation_api.get_operation(
                operation_id=operation.operation_id,
                kind=NodeOperationKind.APP_UPDATE,
                app_name=app.name,
            ).record,
            operation,
        )
        with self.assertRaises(LookupError):
            service.operation_api.get_operation(
                operation_id=operation.operation_id,
                kind=NodeOperationKind.APP_UPDATE,
                app_name="factorio_alpha",
            )

    def test_mutate_node_capacity_requires_root_and_returns_result(self) -> None:
        manager = Mock()
        manager.set_node_capacity = Mock(
            return_value=config.NodeCapacityProfile(
                cpu_points_total=8,
                ram_points_total=12,
                cpu_points_reserved=2,
                ram_points_reserved=3,
            )
        )
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        result = asyncio.run(
            service.node_management.mutate_capacity(
                capacity=config.NodeCapacityProfile(
                    cpu_points_total=8,
                    ram_points_total=12,
                    cpu_points_reserved=2,
                    ram_points_reserved=3,
                ),
                actor_user_id=42,
            )
        )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        manager.set_node_capacity.assert_called_once()
        self.assertEqual(
            result,
            NodeCapacityMutationResult(
                node=config.MOD_WEB_SERVER.node_name,
                message=f"Updated node capacity for {config.MOD_WEB_SERVER.node_name}.",
                capacity=config.NodeCapacityProfile(
                    cpu_points_total=8,
                    ram_points_total=12,
                    cpu_points_reserved=2,
                    ram_points_reserved=3,
                ),
            ),
        )

    def test_app_installer_settings_require_root_and_expose_supported_apps(self) -> None:
        manager = Mock()
        settings = config.AppInstallerSettings(allowed_scopes=("satisfactory",))
        manager.app_installer_settings = Mock(return_value=settings)
        manager.list_install_recipes = Mock(
            return_value=(SimpleNamespace(scope="satisfactory", label="Satisfactory"),)
        )
        manager.set_app_installer_settings = Mock(return_value=config.AppInstallerSettings(allowed_scopes=()))
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        erin_profile = config.BOT_PROFILES[config.BotProfileName.ERIN]

        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", erin_profile),
            patch("node_api.node_service.audit_log") as audit,
        ):
            state = service.node_management.read_app_installer_settings()
            result = asyncio.run(
                service.node_management.mutate_app_installer_settings(
                    settings=config.AppInstallerSettings(allowed_scopes=()),
                    actor_user_id=42,
                )
            )

        self.assertEqual(
            state,
            NodeAppInstallerSettingsState(
                node=config.MOD_WEB_SERVER.node_name,
                settings=settings,
                available_apps=(NodeAppInstallScopeOption(scope="satisfactory", label="Satisfactory"),),
            ),
        )
        self.assertEqual(NodeAppInstallerSettingsState.from_mapping(state.to_mapping()), state)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        manager.set_app_installer_settings.assert_called_once_with(config.AppInstallerSettings(allowed_scopes=()))
        self.assertEqual(
            result,
            NodeAppInstallerSettingsMutationResult(
                node=config.MOD_WEB_SERVER.node_name,
                message=f"Updated app install settings for {config.MOD_WEB_SERVER.node_name}.",
                settings=config.AppInstallerSettings(allowed_scopes=()),
            ),
        )
        self.assertEqual(NodeAppInstallerSettingsMutationResult.from_mapping(result.to_mapping()), result)
        audit.assert_called_once_with(
            "node.app_installer_settings.updated",
            actor_user_id=42,
            node=config.MOD_WEB_SERVER.node_name,
            allowed_scopes=(),
        )

    def test_mutate_node_font_sources_requires_sudo_and_refreshes_assets(self) -> None:
        manager = Mock()
        manager.set_node_font_sources = Mock(
            return_value=config.NodeFontSourceSettings(
                google_font_urls=("https://fonts.googleapis.com/css2?family=Black+Ops+One&display=swap",)
            )
        )
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch("node_api.node_service.font_assets.schedule_startup_refresh") as schedule_refresh:
            result = asyncio.run(
                service.node_management.mutate_font_sources(
                    settings=config.NodeFontSourceSettings(
                        google_font_urls=("https://fonts.google.com/specimen/Black+Ops+One",)
                    ),
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        manager.set_node_font_sources.assert_called_once()
        schedule_refresh.assert_called_once_with(
            google_font_urls=("https://fonts.googleapis.com/css2?family=Black+Ops+One&display=swap",)
        )
        self.assertEqual(
            result,
            NodeFontSourceSettingsMutationResult(
                node=config.MOD_WEB_SERVER.node_name,
                message=f"Updated node font sources for {config.MOD_WEB_SERVER.node_name}.",
                settings=config.NodeFontSourceSettings(
                    google_font_urls=("https://fonts.googleapis.com/css2?family=Black+Ops+One&display=swap",)
                ),
            ),
        )

    def test_mutate_node_disk_settings_requires_root_and_returns_secondary_disk_state(
        self,
    ) -> None:
        preferences = config.PersistedDiskPreferences(
            activity_mounts=["/mnt/data"],
            labels={"/mnt/data": "Data"},
            primary_mount="/mnt/data",
            secondary_mount="/mnt/backups",
        )
        settings = NodeDiskManagementState(
            node=config.MOD_WEB_SERVER.node_name,
            disks=(
                NodeDiskEntry(
                    mountpoint="/mnt/data",
                    display_name="Data",
                    is_activity=True,
                    is_primary=True,
                    is_secondary=False,
                    is_bot_disk=True,
                ),
                NodeDiskEntry(
                    mountpoint="/mnt/backups",
                    display_name="Backups",
                    is_activity=False,
                    is_primary=False,
                    is_secondary=True,
                    is_bot_disk=False,
                ),
            ),
            preferences=preferences,
        )
        stats = Mock()
        stats.set_disk_preferences = Mock(return_value=preferences)
        service = NodeApiService()
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with (
            patch("node_api.node_service.Stats_System", return_value=stats),
            patch.object(service.node_management, "read_disk_settings", return_value=settings),
        ):
            result = asyncio.run(
                service.node_management.mutate_disk_settings(
                    preferences=preferences,
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        stats.set_disk_preferences.assert_called_once_with(preferences)
        self.assertEqual(
            result,
            NodeDiskSettingsMutationResult(
                node=config.MOD_WEB_SERVER.node_name,
                message=f"Updated node disk settings for {config.MOD_WEB_SERVER.node_name}.",
                settings=settings,
            ),
        )
        self.assertEqual(NodeDiskSettingsMutationResult.from_mapping(result.to_mapping()), result)

    def test_mutate_discord_settings_requires_sudo_and_refreshes_activity(self) -> None:
        manager = Mock()
        manager.discord_settings = Mock(
            return_value=config.DiscordSettings(
                activity=config.DiscordActivitySettings(
                    fallback_text="Watching over Erin",
                    refresh_interval_seconds=3,
                    fields=(config.DiscordActivityField.APP,),
                )
            )
        )
        manager.set_discord_settings = Mock(
            return_value=config.DiscordSettings(
                activity=config.DiscordActivitySettings(
                    fallback_text="Watching over Erin",
                    refresh_interval_seconds=3,
                    fields=(config.DiscordActivityField.APP,),
                )
            )
        )
        manager.activity_manager = SimpleNamespace(refresh=AsyncMock())
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        settings = config.DiscordSettings(
            activity=config.DiscordActivitySettings(
                fallback_text="Watching over Erin",
                refresh_interval_seconds=3,
                fields=(config.DiscordActivityField.APP,),
            )
        )

        result = asyncio.run(
            service.node_management.mutate_discord_settings(
                settings=settings,
                actor_user_id=42,
            )
        )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        manager.set_discord_settings.assert_called_once_with(settings)
        manager.activity_manager.refresh.assert_awaited_once()
        self.assertEqual(
            result,
            NodeDiscordSettingsMutationResult(
                node=config.MOD_WEB_SERVER.node_name,
                message=f"Updated Discord settings for {config.MOD_WEB_SERVER.node_name}.",
                settings=settings,
            ),
        )

    def test_mutate_discord_settings_requires_root_when_refresh_interval_changes(
        self,
    ) -> None:
        manager = Mock()
        manager.discord_settings = Mock(
            return_value=config.DiscordSettings(
                activity=config.DiscordActivitySettings(
                    refresh_interval_seconds=3,
                )
            )
        )
        manager.set_discord_settings = Mock(
            return_value=config.DiscordSettings(
                activity=config.DiscordActivitySettings(
                    refresh_interval_seconds=5,
                )
            )
        )
        manager.activity_manager = SimpleNamespace(refresh=AsyncMock())
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        asyncio.run(
            service.node_management.mutate_discord_settings(
                settings=config.DiscordSettings(
                    activity=config.DiscordActivitySettings(
                        refresh_interval_seconds=5,
                    )
                ),
                actor_user_id=42,
            )
        )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)

    def test_mutate_app_start_returns_before_launch_finishes(self) -> None:
        app = _build_app(Mock())
        app.cfg.enabled = True
        launch_started = asyncio.Event()
        allow_launch_finish = asyncio.Event()

        async def _launch(_: object) -> None:
            launch_started.set()
            await allow_launch_finish.wait()

        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.launch = AsyncMock(side_effect=_launch)
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        runtime_summary = NodeAppRuntimeSummary(
            running=False,
            enabled=True,
            version=None,
            transition_state=NodeAppTransitionState.STARTING,
            player_count=None,
            player_capacity=None,
            relay_support=app.chat_relay_support,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )

        async def _run_test() -> NodeAppMutationResult:
            with patch.object(
                service,
                "build_live_app_runtime_summary",
                new=AsyncMock(return_value=runtime_summary),
            ):
                result = await service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.START),
                    actor_user_id=42,
                )
            await asyncio.sleep(0)
            self.assertTrue(launch_started.is_set())
            self.assertFalse(allow_launch_finish.is_set())
            self.assertEqual(result.message, "Start requested for Minecraft Alpha.")
            self.assertEqual(result.app_stats, runtime_summary)
            pending_task = service._app_mutations._tasks.get(app.name.casefold())
            self.assertIsNotNone(pending_task)
            allow_launch_finish.set()
            if pending_task is not None:
                await pending_task
            return result

        result = asyncio.run(_run_test())

        manager.launch.assert_awaited_once_with(app)
        self.assertEqual(result.action, NodeAppMutationAction.START)
        self.assertNotIn(app.name.casefold(), service._app_mutations._tasks)

    def test_mutate_app_stop_uses_manager_end_and_live_summary(self) -> None:
        app = _build_app(Mock())
        app.cfg.enabled = True
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.end = AsyncMock(return_value={app.name.title()})
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))
        runtime_summary = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version=None,
            transition_state=NodeAppTransitionState.STOPPING,
            player_count=None,
            player_capacity=None,
            relay_support=app.chat_relay_support,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )

        with (
            patch.object(
                service,
                "build_live_app_runtime_summary",
                new=AsyncMock(return_value=runtime_summary),
            ),
            patch.object(service, "build_app_runtime_summary", new=AsyncMock()) as full_summary_mock,
        ):

            async def _run_test() -> NodeAppMutationResult:
                result = await service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.STOP),
                    actor_user_id=42,
                )
                pending_task = service._app_mutations._tasks.get(app.name.casefold())
                self.assertIsNotNone(pending_task)
                if pending_task is not None:
                    await pending_task
                return result

            result = asyncio.run(_run_test())

        manager.end.assert_awaited_once_with(app.name)
        full_summary_mock.assert_not_awaited()
        self.assertEqual(result.action, NodeAppMutationAction.STOP)
        self.assertEqual(result.message, "Stop requested for Minecraft Alpha.")
        self.assertEqual(result.app_stats, runtime_summary)

    def test_mutate_app_kill_uses_manager_kill(self) -> None:
        app = _build_app(Mock())
        app.cfg.enabled = True
        manager = Mock()
        manager.start_blocker = Mock(return_value=None)
        manager.kill = AsyncMock(return_value={app.name.title()})
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch.object(
            service,
            "build_live_app_runtime_summary",
            new=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=app.chat_relay_support,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
        ):

            async def _run_test() -> NodeAppMutationResult:
                result = await service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.KILL),
                    actor_user_id=42,
                )
                pending_task = service._app_mutations._tasks.get(app.name.casefold())
                self.assertIsNotNone(pending_task)
                if pending_task is not None:
                    await pending_task
                return result

            result = asyncio.run(_run_test())

        manager.kill.assert_awaited_once_with(app.name)
        self.assertEqual(result.action, NodeAppMutationAction.KILL)
        self.assertEqual(result.message, "Kill requested for Minecraft Alpha.")

    def test_mutate_app_delete_requires_root_and_removes_instance(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.delete_instance = AsyncMock()
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        with patch("node_api.app_state.audit_log") as audit:
            result = asyncio.run(
                service._app_mutations.mutate(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.DELETE),
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.root)
        manager.delete_instance.assert_awaited_once_with(app)
        self.assertEqual(result.action, NodeAppMutationAction.DELETE)
        self.assertEqual(result.message, "Deleted Minecraft Alpha.")
        self.assertIsNone(result.app_stats)
        audit.assert_called_once_with(
            "node.app.deleted",
            actor_user_id=42,
            node=config.MOD_WEB_SERVER.node_name,
            app_name=app.name,
            scope=app.scope,
        )

    def test_mutate_app_delete_rejects_pending_runtime_mutation(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        manager.delete_instance = AsyncMock()
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        async def _run_test() -> HTTPException:
            pending_task = asyncio.create_task(asyncio.sleep(60))
            service._app_mutations._tasks[app.name.casefold()] = pending_task
            try:
                with self.assertRaises(HTTPException) as raised:
                    await service.mutate_app(
                        app=app,
                        mutation=NodeAppActionRequest(action=NodeAppMutationAction.DELETE),
                        actor_user_id=42,
                    )
                return raised.exception
            finally:
                pending_task.cancel()
                try:
                    await pending_task
                except asyncio.CancelledError:
                    pass

        error = asyncio.run(_run_test())

        self.assertEqual(error.status_code, 409)
        manager.delete_instance.assert_not_awaited()

    def test_mutate_app_delete_rejects_a_concurrent_delete(self) -> None:
        app = _build_app(Mock())
        manager = Mock()
        deletion_started = asyncio.Event()
        allow_deletion_finish = asyncio.Event()

        async def _delete_instance(_: object) -> None:
            deletion_started.set()
            await allow_deletion_finish.wait()

        manager.delete_instance = AsyncMock(side_effect=_delete_instance)
        service = NodeApiService()
        service.set_manager(cast(Any, manager))
        acl = Mock()
        acl.perm_check = AsyncMock()
        service.set_acl(cast(Any, acl))

        async def _run_test() -> HTTPException:
            first_delete = asyncio.create_task(
                service.mutate_app(
                    app=app,
                    mutation=NodeAppActionRequest(action=NodeAppMutationAction.DELETE),
                    actor_user_id=42,
                )
            )
            await deletion_started.wait()
            try:
                with self.assertRaises(HTTPException) as raised:
                    await service.mutate_app(
                        app=app,
                        mutation=NodeAppActionRequest(action=NodeAppMutationAction.DELETE),
                        actor_user_id=42,
                    )
                return raised.exception
            finally:
                allow_deletion_finish.set()
                await first_delete

        error = asyncio.run(_run_test())

        self.assertEqual(error.status_code, 409)
        manager.delete_instance.assert_awaited_once_with(app)

    def test_build_mod_list_uses_local_mod_manager(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "example.jar"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=mod_path.parent))
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = [mod]
            app = _build_app(mod_manager)
            app.player_count = AsyncMock(return_value=(2, 16))  # type: ignore[method-assign]
            app.chat_relay_outbound = True
            app.am_receiver = _DummyReceiver()
            updater = Update_Manager(app)
            updater.version = (1, 2, 3)
            app.updater = updater
            app.process = Mock()
            app.process.poll.return_value = None
            app.check_running = Mock(return_value=True)  # type: ignore[method-assign]

            server = replace(config.MOD_WEB_SERVER, node_name="erin")
            fake_disk = SimpleNamespace(
                percent=42,
                free_bytes=20 * 1024**3,
                total_bytes=50 * 1024**3,
            )
            fake_stats = Mock()
            fake_stats.disk_snapshot_for_path.return_value = fake_disk
            with (
                patch.object(config, "MOD_WEB_SERVER", server),
                patch("node_api.service.Stats_System", return_value=fake_stats),
                patch.object(NodeApiService, "_app_footprint_size_bytes", return_value=8),
            ):
                service = NodeApiService()

                async def build_twice() -> tuple[NodeModList, NodeModList]:
                    return await service.build_mod_list(app), await service.build_mod_list(app)

                model, second_model = asyncio.run(build_twice())

        self.assertEqual(model.node, "erin")
        self.assertEqual(second_model, model)
        mod_manager.reload_mods.assert_awaited_once_with()
        self.assertEqual(model.summary.total_count, 1)
        self.assertEqual(model.summary.enabled_count, 1)
        self.assertEqual(model.summary.server_enabled_count, 1)
        self.assertEqual(model.summary.server_disabled_count, 0)
        self.assertEqual(model.summary.server_loadable_count, 1)
        self.assertEqual(model.summary.client_only_count, 0)
        self.assertEqual(model.summary.client_pack_eligible_count, 1)
        self.assertEqual(model.summary.downloadable_count, 1)
        self.assertEqual(model.summary.non_downloadable_count, 0)
        self.assertEqual(model.mods[0].name, "example.jar")
        self.assertEqual(model.mods[0].reference, ModReference.local("example.jar"))
        self.assertIs(model.mods[0].source, ModSourceKind.LOCAL)
        self.assertIn(ModAction.DISABLE, model.mods[0].available_actions)
        self.assertTrue(model.mods[0].artifact_available)
        self.assertIs(model.mods[0].placement, ModPlacement.SERVER_ENABLED)
        self.assertTrue(model.mods[0].server_loadable)
        self.assertTrue(model.mods[0].client_pack_eligible)
        self.assertEqual(model.mods[0].archive_name, "example.jar")
        self.assertEqual(model.mods[0].source_path, str(mod_path))
        self.assertTrue(model.mods[0].downloadable)
        self.assertEqual(model.mods[0].size_bytes, 8)
        self.assertIsNotNone(model.app_stats)
        assert model.app_stats is not None
        self.assertTrue(model.app_stats.running)
        self.assertTrue(model.app_stats.enabled)
        self.assertEqual(model.app_stats.version, "1.2.3")
        self.assertEqual(model.app_stats.player_count, 2)
        self.assertEqual(model.app_stats.player_capacity, 16)
        self.assertEqual(model.app_stats.relay_support.value, "bidirectional")
        self.assertEqual(model.app_stats.storage_percent, 42)
        self.assertEqual(model.app_stats.footprint_bytes, 8)

    def test_gmod_workshop_mutation_invalidates_inventory_before_manifest_failure(self) -> None:
        app = _build_app(Mock())
        app.name = "gmod_alpha"
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )
        gmod = Mock()
        refresh_source = AsyncMock()
        observed_invalidation_counts: list[int] = []

        def update_client_content(_item_ids: tuple[str, ...]) -> None:
            observed_invalidation_counts.append(invalidate_inventory.call_count)
            raise OSError("manifest is read-only")

        gmod.update_client_content_workshop_ids.side_effect = update_client_content
        request = NodeGmodWorkshopClientContentUpdateRequest(item_ids=("200",))

        with (
            patch.object(NodeModService, "_require_gmod_workshop_app", return_value=gmod),
            patch.object(service, "_refresh_source_inventory", new=refresh_source),
            self.assertRaisesRegex(OSError, "manifest is read-only"),
        ):
            asyncio.run(
                service.update_gmod_workshop_client_content(
                    app=app,
                    update=request,
                    actor_user_id=42,
                )
            )

        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        self.assertEqual(observed_invalidation_counts, [1])
        refresh_source.assert_not_awaited()

    def test_successful_gmod_workshop_client_content_mutation_refreshes_only_workshop_source(self) -> None:
        app = _build_app(Mock())
        app.name = "gmod_alpha"
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )
        gmod = Mock()
        refreshed = Mock()
        refresh_source = AsyncMock(return_value=refreshed)
        request = NodeGmodWorkshopClientContentUpdateRequest(item_ids=("200",))

        with (
            patch.object(NodeModService, "_require_gmod_workshop_app", return_value=gmod),
            patch.object(service, "_refresh_source_inventory", new=refresh_source),
        ):
            result = asyncio.run(
                service.update_gmod_workshop_client_content(
                    app=app,
                    update=request,
                    actor_user_id=42,
                )
            )

        self.assertIs(result, refreshed)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        gmod.update_client_content_workshop_ids.assert_called_once_with(("200",))
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        refresh_source.assert_awaited_once_with(app=app, source=ModSourceKind.STEAM_WORKSHOP)

    def test_gmod_workshop_client_content_add_refreshes_only_workshop_source(self) -> None:
        app = _build_app(Mock())
        app.name = "gmod_alpha"
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )
        gmod = Mock()
        refreshed = Mock()
        refresh_source = AsyncMock(return_value=refreshed)
        request = NodeGmodWorkshopClientContentAddRequest(
            item_reference="https://steamcommunity.com/sharedfiles/filedetails/?id=200"
        )

        with (
            patch.object(NodeModService, "_require_gmod_workshop_app", return_value=gmod),
            patch.object(service, "_refresh_source_inventory", new=refresh_source),
        ):
            result = asyncio.run(
                service.add_gmod_workshop_client_content(
                    app=app,
                    add=request,
                    actor_user_id=42,
                )
            )

        self.assertIs(result, refreshed)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        gmod.add_client_content_workshop_item.assert_called_once_with(request.item_reference)
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        refresh_source.assert_awaited_once_with(app=app, source=ModSourceKind.STEAM_WORKSHOP)

    def test_gmod_workshop_client_content_remove_returns_a_delete_mutation(self) -> None:
        app = _build_app(Mock())
        app.name = "gmod_alpha"
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )
        gmod = Mock()
        refresh_source = AsyncMock(return_value=Mock())

        with (
            patch.object(NodeModService, "_require_gmod_workshop_app", return_value=gmod),
            patch.object(service, "_refresh_source_inventory", new=refresh_source),
        ):
            result = asyncio.run(
                service.remove_gmod_workshop_client_content(
                    app=app,
                    item_id=" 200 ",
                    actor_user_id=42,
                )
            )

        self.assertEqual(result.app_name, "gmod_alpha")
        self.assertEqual(result.mod_name, "200")
        self.assertIs(result.action, NodeModMutationAction.DELETE)
        self.assertEqual(result.message, "Removed Workshop client content 200.")
        self.assertIsNone(result.mod)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        gmod.remove_client_content_workshop_item.assert_called_once_with(" 200 ")
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        refresh_source.assert_awaited_once_with(app=app, source=ModSourceKind.STEAM_WORKSHOP)

    def test_gmod_workshop_client_requirement_update_returns_a_source_mutation(self) -> None:
        app = _build_app(Mock())
        app.name = "gmod_alpha"
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )
        gmod = Mock()
        refresh_source = AsyncMock(return_value=Mock())
        request = NodeGmodWorkshopClientRequirementUpdateRequest(client_required=False)

        with (
            patch.object(NodeModService, "_require_gmod_workshop_app", return_value=gmod),
            patch.object(service, "_refresh_source_inventory", new=refresh_source),
        ):
            result = asyncio.run(
                service.update_gmod_workshop_item_client_required(
                    app=app,
                    item_id=" 200 ",
                    update=request,
                    actor_user_id=42,
                )
            )

        self.assertEqual(result.app_name, "gmod_alpha")
        self.assertEqual(result.mod_name, "200")
        self.assertIs(result.action, NodeModMutationAction.UPDATE_CLIENT_REQUIRED)
        self.assertEqual(result.message, "Workshop item 200 is now optional for clients.")
        self.assertIsNone(result.mod)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        gmod.update_workshop_item_client_required.assert_called_once_with(" 200 ", False)
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        refresh_source.assert_awaited_once_with(app=app, source=ModSourceKind.STEAM_WORKSHOP)

    def test_gmod_workshop_auto_update_rebuilds_state_without_refreshing_steam(self) -> None:
        settings = _NodeGmodWorkshopSettings(
            workshop_collection_id=None,
            client_content_workshop_ids=(),
            workshop_auto_update=True,
        )
        workshop = GmodWorkshopSource(settings=lambda: settings)
        workshop._status = ModSourceStatus.unavailable(
            ModSourceKind.STEAM_WORKSHOP,
            label="Steam Workshop",
            warning="Steam Workshop unavailable.",
        )
        gmod = object.__new__(Gmod)
        gmod.name = "gmod_alpha"
        gmod.friendly = "GMod Alpha"
        gmod.mod_catalog = ModCatalog((workshop,))
        gmod._workshop_source = workshop
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        runtime_summary = NodeAppRuntimeSummary(
            running=False,
            enabled=True,
            version=None,
            player_count=None,
            player_capacity=None,
            relay_support=ChatRelaySupport.NONE,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(return_value=runtime_summary),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )

        def update_auto_update(enabled: bool) -> None:
            settings.workshop_auto_update = enabled

        with (
            patch.object(gmod, "update_workshop_auto_update", side_effect=update_auto_update) as update,
            patch.object(workshop, "refresh", new=AsyncMock()) as refresh,
        ):
            result = asyncio.run(
                service.update_gmod_workshop_auto_update(
                    app=gmod,
                    update=NodeGmodWorkshopAutoUpdateRequest(enabled=False),
                    actor_user_id=42,
                )
            )

        state = result.source_statuses[0].gmod_workshop_state
        self.assertIsNotNone(state)
        assert state is not None
        self.assertFalse(state.auto_update)
        self.assertFalse(result.source_statuses[0].healthy)
        self.assertEqual(result.source_statuses[0].warning, "Steam Workshop unavailable.")
        self.assertFalse(result.source_statuses[0].using_cached_entries)
        cached_state = service._inventory_cache["gmod_alpha"].source_statuses[0].gmod_workshop_state
        self.assertIsNotNone(cached_state)
        assert cached_state is not None
        self.assertFalse(cached_state.auto_update)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        invalidate_inventory.assert_called_once_with("gmod_alpha")
        update.assert_called_once_with(False)
        refresh.assert_not_awaited()

    def test_gmod_workshop_source_refresh_does_not_rewrite_the_client_manifest(self) -> None:
        settings = _NodeGmodWorkshopSettings(
            workshop_collection_id=None,
            client_content_workshop_ids=(),
            workshop_auto_update=True,
        )
        workshop = GmodWorkshopSource(settings=lambda: settings)
        gmod = object.__new__(Gmod)
        gmod.name = "gmod_alpha"
        gmod.friendly = "GMod Alpha"
        gmod.mod_catalog = ModCatalog((workshop,))
        gmod._workshop_source = workshop
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=Mock(),
            build_runtime_summary=AsyncMock(
                return_value=NodeAppRuntimeSummary(
                    running=False,
                    enabled=True,
                    version=None,
                    player_count=None,
                    player_capacity=None,
                    relay_support=ChatRelaySupport.NONE,
                    storage_percent=None,
                    storage_free_bytes=None,
                    storage_total_bytes=None,
                )
            ),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=Mock(),
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )

        with patch.object(gmod, "sync_workshop_manifest") as sync_workshop_manifest:
            result = asyncio.run(
                service._refresh_source_inventory(
                    app=gmod,
                    source=ModSourceKind.STEAM_WORKSHOP,
                )
            )

        self.assertEqual(result.mods, ())
        sync_workshop_manifest.assert_not_called()

    def test_unknown_mod_source_refresh_does_not_invalidate_inventory(self) -> None:
        app = _build_app(Mock())
        acl = Mock()
        acl.perm_check = AsyncMock()
        invalidate_inventory = Mock()
        service = NodeModService(
            node_name=lambda: "yuki",
            require_acl=lambda: cast(Any, acl),
            build_runtime_summary=AsyncMock(),
            invalidate_client_pack_content=Mock(),
            invalidate_mod_inventory=invalidate_inventory,
            upload_mod_paths=AsyncMock(),
            operations=cast(Any, Mock()),
        )

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                service.refresh_inventory_source(
                    app=app,
                    source=ModSourceKind.STEAM_WORKSHOP,
                    actor_user_id=42,
                )
            )

        self.assertEqual(raised.exception.status_code, 404)
        acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
        invalidate_inventory.assert_not_called()

    def test_cached_runtime_summary_single_flights_concurrent_requests(self) -> None:
        app = _build_app(Mock())
        summary = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.0.0",
            player_count=1,
            player_capacity=8,
            relay_support=ChatRelaySupport.NONE,
            storage_percent=20,
            storage_free_bytes=80,
            storage_total_bytes=100,
            footprint_bytes=42,
        )
        service = NodeApiService()

        async def exercise() -> tuple[NodeAppRuntimeSummary, NodeAppRuntimeSummary]:
            with patch.object(
                service,
                "build_app_runtime_summary",
                new=AsyncMock(return_value=summary),
            ) as build_summary:
                first, second = await asyncio.gather(
                    service.build_cached_app_runtime_summary(app),
                    service.build_cached_app_runtime_summary(app),
                )
                build_summary.assert_awaited_once_with(app)
                return first, second

        first, second = asyncio.run(exercise())

        self.assertEqual(first, summary)
        self.assertEqual(second, summary)

    def test_app_entry_cache_serves_stale_snapshot_when_refresh_fails(self) -> None:
        service = NodeApiService()

        async def exercise() -> tuple[tuple[NodeAppEntry, ...], tuple[NodeAppEntry, ...]]:
            with (
                patch.object(
                    service,
                    "_build_app_entries",
                    new=AsyncMock(side_effect=((), RuntimeError("temporary failure"))),
                ) as build_entries,
                patch.object(service._app_state_cache, "_app_entry_ttl_seconds", 0),
            ):
                first = await service.list_apps()
                second = await service.list_apps()
                self.assertEqual(build_entries.await_count, 2)
                return first, second

        first, second = asyncio.run(exercise())

        self.assertEqual(first, ())
        self.assertEqual(second, ())

    def test_build_app_runtime_summary_reports_total_app_footprint(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "app"
            mods_dir = app_dir / "mods"
            client_overrides_dir = app_dir / "client-overrides"
            app_dir.mkdir()
            mods_dir.mkdir()
            client_overrides_dir.mkdir()
            (app_dir / "base.bin").write_bytes(b"base")
            (mods_dir / "example.jar").write_bytes(b"module")
            (client_overrides_dir / "options.txt").write_bytes(b"12345")
            settings_pointer = root / "settings.ini"
            settings_pointer.write_bytes(b"cfg")
            server_log_file = root / "server.log"
            server_log_file.write_bytes(b"log!")

            app = _build_app(Mock())
            app.directory = app_dir
            app.cfg = App_Config(
                name=app.name,
                instance_key="alpha",
                friendly_name=app.friendly,
                directory=app_dir,
                apps_dir=root,
                mods_dir=mods_dir,
                client_overrides_dir=client_overrides_dir,
                settings_pointer=settings_pointer,
                server_log_file=server_log_file,
                scope=app.scope,
            )
            app.chat_relay_outbound = False
            app.am_receiver = None
            app.updater = None

            fake_disk = SimpleNamespace(
                percent=55,
                free_bytes=100 * 1024**3,
                total_bytes=200 * 1024**3,
            )
            fake_stats = Mock()
            fake_stats.disk_snapshot_for_path.return_value = fake_disk
            with patch("node_api.service.Stats_System", return_value=fake_stats):
                summary = asyncio.run(NodeApiService().build_app_runtime_summary(app))

        self.assertEqual(summary.footprint_bytes, 22)
        self.assertEqual(summary.storage_percent, 55)

    def test_build_live_app_runtime_summary_skips_storage_and_footprint(self) -> None:
        app = _build_app(Mock())
        app.check_running = Mock(return_value=True)  # type: ignore[method-assign]
        app.player_count = AsyncMock(return_value=(2, 12))  # type: ignore[method-assign]
        app.chat_relay_outbound = True
        app.am_receiver = _DummyReceiver()
        service = NodeApiService()

        with (
            patch("node_api.service.Stats_System") as stats_system,
            patch.object(service, "_app_footprint_size_bytes") as footprint_size,
        ):
            summary = asyncio.run(service.build_live_app_runtime_summary(app))

        stats_system.assert_not_called()
        footprint_size.assert_not_called()
        self.assertEqual(summary.player_count, 2)
        self.assertEqual(summary.player_capacity, 12)
        self.assertIsNone(summary.storage_percent)
        self.assertIsNone(summary.footprint_bytes)

    def test_build_live_app_runtime_summary_preserves_runtime_fault(self) -> None:
        app = _build_app(Mock())
        app.runtime_fault = AppRuntimeFault(
            kind=AppRuntimeFaultKind.CRASH,
            summary="Failed to start the minecraft server",
        )
        service = NodeApiService()

        summary = asyncio.run(service.build_live_app_runtime_summary(app))

        self.assertEqual(summary.runtime_fault, app.runtime_fault)

    def test_build_live_app_runtime_summary_includes_activity_provider_values(
        self,
    ) -> None:
        app = _build_app(Mock(), running=True)
        app.set_activity_providers((_DayCounter(app),))
        service = NodeApiService()

        summary = asyncio.run(service.build_live_app_runtime_summary(app))

        self.assertEqual(
            summary.activity_providers,
            (
                NodeAppActivityProviderEntry(
                    provider_id="day",
                    label="Day Counter",
                    enabled=True,
                    current_value="D2",
                ),
            ),
        )

    def test_subscribe_local_app_runtime_notifies_initial_and_changed_state(
        self,
    ) -> None:
        async def exercise() -> None:
            app = _build_app(Mock())
            service = NodeApiService()
            service.set_manager(
                cast(
                    Any,
                    SimpleNamespace(apps={app.name: app}, get=Mock(return_value=app)),
                )
            )
            first_summary = NodeAppRuntimeSummary(
                running=False,
                enabled=True,
                version=None,
                player_count=None,
                player_capacity=None,
                relay_support=ChatRelaySupport.NONE,
                storage_percent=None,
                storage_free_bytes=None,
                storage_total_bytes=None,
                footprint_bytes=None,
                transition_state=NodeAppTransitionState.NONE,
            )
            second_summary = replace(
                first_summary,
                running=True,
                player_count=1,
                player_capacity=12,
                relay_support=ChatRelaySupport.BIDIRECTIONAL,
            )
            summaries = iter((first_summary, second_summary, second_summary))
            notifications: list[NodeAppStateStreamEvent] = []
            second_notification = asyncio.Event()

            async def build_live_summary(_: App) -> NodeAppRuntimeSummary:
                return next(summaries)

            def on_update(update: NodeAppStateStreamEvent) -> None:
                notifications.append(update)
                if len(notifications) >= 2:
                    second_notification.set()

            with (
                patch.object(
                    service,
                    "build_live_app_runtime_summary",
                    side_effect=build_live_summary,
                ),
                patch.object(
                    service._app_state_subscriptions,
                    "_app_runtime_interval_seconds",
                    0.01,
                ),
            ):
                unsubscribe = service.subscribe_local_app_runtime(app.name, on_update)
                try:
                    await asyncio.wait_for(second_notification.wait(), timeout=0.2)
                finally:
                    unsubscribe()
                    await asyncio.sleep(0)

            self.assertEqual(
                notifications,
                [
                    NodeAppStateStreamEvent.initial(app_name=app.name, app_stats=first_summary),
                    NodeAppStateStreamEvent.runtime(app_name=app.name, app_stats=second_summary),
                ],
            )

        asyncio.run(exercise())

    def test_subscribe_local_app_runtime_can_emit_update_only_changes(self) -> None:
        async def exercise() -> None:
            app = _build_app(Mock())
            service = NodeApiService()
            service.set_manager(
                cast(
                    Any,
                    SimpleNamespace(apps={app.name: app}, get=Mock(return_value=app)),
                )
            )
            runtime_summary = NodeAppRuntimeSummary(
                running=False,
                enabled=True,
                version="1.21.1",
                player_count=None,
                player_capacity=None,
                relay_support=ChatRelaySupport.NONE,
                storage_percent=None,
                storage_free_bytes=None,
                storage_total_bytes=None,
                footprint_bytes=None,
                transition_state=NodeAppTransitionState.NONE,
            )
            update_info = AppUpdateInfo(
                provider_kind=AppUpdateProviderKind.STEAMCMD,
                provider_label="SteamCMD",
                selected_branch_id="public",
                selected_branch_label="Stable",
                branches=(AppUpdateBranchState(branch_id="public", label="Stable", selected=True),),
                supports_verify=True,
            )
            idle_status = AppUpdateStatus(state=AppUpdateState.IDLE, summary="Ready")
            running_status = AppUpdateStatus(
                state=AppUpdateState.RUNNING,
                summary="Downloading",
                operation_kind=AppUpdateOperationKind.UPDATE,
                progress_percent=12.5,
            )
            app.updater = Mock()
            app.updater.info = Mock(return_value=update_info)
            app.updater.status = Mock(side_effect=(idle_status, running_status, running_status))
            notifications: list[NodeAppStateStreamEvent] = []
            second_notification = asyncio.Event()

            async def build_live_summary(_: App) -> NodeAppRuntimeSummary:
                return runtime_summary

            def on_update(update: NodeAppStateStreamEvent) -> None:
                notifications.append(update)
                if len(notifications) >= 2:
                    second_notification.set()

            with (
                patch.object(
                    service,
                    "build_live_app_runtime_summary",
                    side_effect=build_live_summary,
                ),
                patch.object(
                    service._app_state_subscriptions,
                    "_app_runtime_interval_seconds",
                    0.01,
                ),
            ):
                unsubscribe = service.subscribe_local_app_runtime(
                    app.name,
                    on_update,
                    include_update_state=True,
                )
                try:
                    await asyncio.wait_for(second_notification.wait(), timeout=0.2)
                finally:
                    unsubscribe()
                    await asyncio.sleep(0)

            self.assertEqual(
                notifications,
                [
                    NodeAppStateStreamEvent.initial(
                        app_name=app.name,
                        app_stats=runtime_summary,
                        update_info=update_info,
                        update_status=idle_status,
                    ),
                    NodeAppStateStreamEvent.update(
                        app_name=app.name,
                        update_info=update_info,
                        update_status=running_status,
                    ),
                ],
            )

        asyncio.run(exercise())

    def test_subscribe_local_node_state_notifies_initial_and_changed_state(
        self,
    ) -> None:
        async def exercise() -> None:
            node_name = config.MOD_WEB_SERVER.node_name
            app_entry = NodeAppEntry(
                name="minecraft_alpha",
                friendly="Minecraft Alpha",
                node=node_name,
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
                transition_state=NodeAppTransitionState.NONE,
                player_count=1,
                player_capacity=12,
                supports_saves=True,
                supports_save_uploads=True,
                supports_save_rename=True,
                supports_settings=True,
                supports_chat=True,
                color_hex="#336699",
            )
            first_summary = NodeSystemSummary(
                cpu_percent=10,
                ram_percent=20,
                ram_used_bytes=2,
                ram_total_bytes=10,
                storage_percent=30,
                storage_free_bytes=20,
                storage_total_bytes=30,
                running_names=(),
            )
            second_summary = replace(first_summary, cpu_percent=35, running_names=("Minecraft Alpha",))
            service = NodeApiService()
            app_entries = iter(((app_entry,), (app_entry,), (app_entry,)))
            summaries = iter((first_summary, second_summary, second_summary))
            notifications: list[NodeStateStreamEvent] = []
            second_notification = asyncio.Event()

            async def list_apps() -> tuple[NodeAppEntry, ...]:
                return next(app_entries)

            def build_system_summary() -> NodeSystemSummary:
                return next(summaries)

            def on_update(update: NodeStateStreamEvent) -> None:
                notifications.append(update)
                if len(notifications) >= 2:
                    second_notification.set()

            service.list_apps = list_apps  # type: ignore[method-assign]

            with (
                patch.object(
                    service._app_state_subscriptions,
                    "_node_state_interval_seconds",
                    0.01,
                ),
                patch.object(
                    service.system_monitoring,
                    "build_summary",
                    side_effect=build_system_summary,
                ),
            ):
                unsubscribe = service.subscribe_local_node_state(on_update)
                try:
                    await asyncio.wait_for(second_notification.wait(), timeout=0.2)
                finally:
                    unsubscribe()
                    await asyncio.sleep(0)

            self.assertEqual(
                notifications,
                [
                    NodeStateStreamEvent.initial(
                        node_name=node_name,
                        app_entries=(app_entry,),
                        system_summary=first_summary,
                    ),
                    NodeStateStreamEvent.system(
                        node_name=node_name,
                        system_summary=second_summary,
                    ),
                ],
            )

        asyncio.run(exercise())

    def test_local_node_system_subscription_does_not_build_app_entries(self) -> None:
        async def exercise() -> None:
            summary = NodeSystemSummary(
                cpu_percent=10,
                ram_percent=20,
                ram_used_bytes=2,
                ram_total_bytes=10,
                storage_percent=30,
                storage_free_bytes=20,
                storage_total_bytes=30,
            )
            service = NodeApiService()
            received = asyncio.Event()

            def on_update(_event: NodeStateStreamEvent) -> None:
                received.set()

            with (
                patch.object(
                    service,
                    "list_apps",
                    new=AsyncMock(side_effect=AssertionError("App entries should not be built")),
                ) as list_apps,
                patch.object(service.system_monitoring, "build_summary", return_value=summary),
            ):
                unsubscribe = service.subscribe_local_node_state(
                    on_update,
                    topics=frozenset({NodeStateTopic.SYSTEM}),
                )
                try:
                    await asyncio.wait_for(received.wait(), timeout=0.2)
                finally:
                    unsubscribe()
                    await asyncio.sleep(0)

                list_apps.assert_not_awaited()

        asyncio.run(exercise())

    def test_local_node_health_subscription_notifies_when_health_is_cleared(self) -> None:
        async def exercise() -> None:
            health = DiscordHealthSnapshot(
                service_state=DiscordServiceState.READY,
                command_state=DiscordHealthComponentState.READY,
                gateway_state=DiscordHealthComponentState.READY,
                rest_state=DiscordHealthComponentState.READY,
                state_changed_at=datetime(2026, 9, 3, 0, 0, tzinfo=timezone.utc),
                last_rest_success_at=None,
                last_rest_failure_at=None,
                next_retry_at=None,
                last_error=None,
                gateway_latency_ms=42,
                reconnecting_shard_ids=(),
            )
            service = NodeApiService()
            service.set_discord_health(health)
            notifications: list[NodeStateStreamEvent] = []
            initial_notification = asyncio.Event()
            cleared_notification = asyncio.Event()

            def on_update(update: NodeStateStreamEvent) -> None:
                notifications.append(update)
                if update.is_initial:
                    initial_notification.set()
                elif update.health_changed and update.discord_health is None:
                    cleared_notification.set()

            with patch.object(
                service._app_state_subscriptions,
                "_node_state_interval_seconds",
                0.01,
            ):
                unsubscribe = service.subscribe_local_node_state(
                    on_update,
                    topics=frozenset({NodeStateTopic.HEALTH}),
                )
                try:
                    await asyncio.wait_for(initial_notification.wait(), timeout=0.2)
                    service.set_discord_service_state(DiscordServiceState.READY)
                    await asyncio.wait_for(cleared_notification.wait(), timeout=0.2)
                finally:
                    unsubscribe()
                    await asyncio.sleep(0)

            self.assertEqual(
                notifications,
                [
                    NodeStateStreamEvent.initial(
                        node_name=service.node_name,
                        discord_health=health,
                    ),
                    NodeStateStreamEvent.health(
                        node_name=service.node_name,
                        discord_health=None,
                    ),
                ],
            )

        asyncio.run(exercise())

    def test_app_footprint_size_bytes_uses_cache_for_stable_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _build_app(Mock())
            app.directory = root
            app.cfg = App_Config(
                name=app.name,
                instance_key="alpha",
                friendly_name=app.friendly,
                directory=root,
                apps_dir=root,
                scope=app.scope,
            )

            service = NodeApiService()
            with (
                patch.object(
                    service,
                    "_calculate_app_footprint_size_bytes",
                    side_effect=[123, 456],
                ) as calculate_size,
                patch("node_api.service.time.time", side_effect=[100.0, 120.0]),
            ):
                first = service._app_footprint_size_bytes(app)
                second = service._app_footprint_size_bytes(app)

        self.assertEqual(first, 123)
        self.assertEqual(second, 123)
        calculate_size.assert_called_once()

    def test_build_mod_list_marks_blocked_downloads(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "builtin"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name=mod_path.name,
                    directory=mod_path.parent,
                    download_block_reason=ModDownloadBlockReason.BUILTIN,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = [mod]
            app = _build_app(mod_manager)

            service = NodeApiService()
            model = asyncio.run(service.build_mod_list(app))

        self.assertEqual(model.summary.downloadable_count, 0)
        self.assertEqual(model.summary.non_downloadable_count, 1)
        self.assertFalse(model.mods[0].downloadable)
        self.assertEqual(model.mods[0].mod_type, ModType.BUILTIN)
        self.assertEqual(model.mods[0].download_block_reason, "builtin")
        self.assertEqual(model.mods[0].download_block_label, "Built-in")

    def test_build_mod_list_counts_builtin_mods_as_coremods(self) -> None:
        with TemporaryDirectory() as temp_dir:
            builtin_path = Path(temp_dir) / "builtin"
            builtin_path.write_bytes(b"builtin")
            regular_path = Path(temp_dir) / "regular"
            regular_path.write_bytes(b"regular")
            builtin_mod = _TestMod(
                Mod_Config(
                    name=builtin_path.name,
                    directory=builtin_path.parent,
                    download_block_reason=ModDownloadBlockReason.BUILTIN,
                )
            )
            regular_mod = _TestMod(Mod_Config(name=regular_path.name, directory=regular_path.parent))
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = [builtin_mod, regular_mod]
            app = _build_app(mod_manager)

            service = NodeApiService()
            model = asyncio.run(service.build_mod_list(app))

        self.assertEqual(model.summary.coremod_count, 1)

    def test_build_system_summary_uses_primary_disk(self) -> None:
        fake_primary_disk = SimpleNamespace(
            mountpoint_text="/",
            display_name="System",
            percent=55,
            free_bytes=100 * 1024**3,
            total_bytes=200 * 1024**3,
        )
        fake_stats = Mock()
        fake_stats.system_snapshot.return_value = SimpleNamespace(
            cpu_percent=22,
            cpu_per_core_percent=(11, 33),
            ram_percent=44,
            ram_used_bytes=8 * 1024**3,
            ram_total_bytes=16 * 1024**3,
            primary_disk=fake_primary_disk,
            disks=(fake_primary_disk,),
        )

        with (
            patch("node_api.system_service.Stats_System", return_value=fake_stats),
            patch("node_api.system_service.time.time", return_value=10_000),
            patch("node_api.system_service.psutil.Process") as process_cls,
            patch("node_api.system_service.psutil.boot_time", return_value=6_400),
            patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", None),
            patch.object(config, "MOD_WEB_BUILD_SHA", None),
            patch.object(config, "INDEV", False),
        ):
            process_cls.return_value.create_time.return_value = 9_100
            summary = NodeApiService().system_monitoring.build_summary()

        self.assertEqual(
            summary,
            NodeSystemSummary(
                cpu_percent=22,
                ram_percent=44,
                ram_used_bytes=8 * 1024**3,
                ram_total_bytes=16 * 1024**3,
                storage_percent=55,
                storage_free_bytes=100 * 1024**3,
                storage_total_bytes=200 * 1024**3,
                cpu_per_core_percent=(11, 33),
                disks=(
                    NodeSystemDiskSummary(
                        mountpoint="/",
                        label="System",
                        percent=55,
                        free_bytes=100 * 1024**3,
                        total_bytes=200 * 1024**3,
                    ),
                ),
                bot_uptime_seconds=900,
                uptime_seconds=3_600,
                running_names=(),
                captured_at_epoch_seconds=10_000,
            ),
        )

    def test_system_summary_exposes_current_node_deployment_metadata(self) -> None:
        deployment = DeploymentMetadata(
            revision="abcdef1234567890",
            deployed_at=datetime(2026, 8, 1, 4, 30, tzinfo=timezone.utc),
            target_name="erin",
            version="v2026.08.01.1",
        )
        with (
            patch("node_api.system_service.Stats_System", side_effect=RuntimeError("stats unavailable")),
            patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", deployment),
            patch.object(config, "MOD_WEB_BUILD_SHA", deployment.revision),
        ):
            summary = NodeApiService().system_monitoring.build_summary()

        self.assertEqual(summary.deployment_version, "v2026.08.01.1")
        self.assertEqual(summary.deployment_revision, "abcdef1234567890")
        self.assertEqual(summary.deployed_at_epoch_seconds, 1_785_558_600)
        self.assertEqual(NodeSystemSummary.from_mapping(summary.to_mapping()), summary)

    def test_system_summary_identifies_indev_nodes_without_deployment_metadata(self) -> None:
        with (
            patch("node_api.system_service.Stats_System", side_effect=RuntimeError("stats unavailable")),
            patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", None),
            patch.object(config, "MOD_WEB_BUILD_SHA", None),
            patch.object(config, "INDEV", True),
        ):
            summary = NodeApiService().system_monitoring.build_summary()

        self.assertEqual(summary.deployment_version, "indev")
        self.assertIsNone(summary.deployment_revision)
        self.assertIsNone(summary.deployed_at_epoch_seconds)

    def test_system_log_catalog_and_tail_include_managed_files_only(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            log_directory = root / "logs"
            log_directory.mkdir()
            system_log = log_directory / "System.log"
            system_log.write_text("first\nsecond\nthird", encoding="utf-8")
            app_log = log_directory / "minecraft_alpha" / "stdout.log"
            app_log.parent.mkdir()
            app_log.write_text("starting\nready\n", encoding="utf-8")
            outside_log = root / "outside.log"
            outside_log.write_text("private\n", encoding="utf-8")
            (log_directory / "outside-link.log").symlink_to(outside_log)

            with patch.object(config, "DIR_LOG", log_directory):
                service = NodeApiService()
                catalog = service.system_monitoring.build_log_catalog()
                tail = service.system_monitoring.build_log_tail(log_path="System.log", max_lines=2)

        self.assertEqual(catalog.node, service.node_name)
        self.assertEqual(
            [entry.relative_path for entry in catalog.entries],
            ["minecraft_alpha/stdout.log", "System.log"],
        )
        self.assertEqual(type(catalog).from_mapping(catalog.to_mapping()), catalog)
        self.assertEqual(tail.lines, ("second", "third"))
        self.assertTrue(tail.truncated)
        self.assertEqual(type(tail).from_mapping(tail.to_mapping()), tail)

    def test_system_history_round_trip_preserves_typed_samples(self) -> None:
        history = NodeSystemHistory(
            retention_seconds=3600,
            sample_interval_seconds=10,
            samples=(
                NodeSystemSample(
                    captured_at_epoch_seconds=100,
                    cpu_percent=20,
                    ram_percent=30,
                    storage_percent=40,
                ),
            ),
        )

        self.assertEqual(NodeSystemHistory.from_mapping(history.to_mapping()), history)

    def test_portal_node_has_an_empty_app_inventory_without_an_app_manager(
        self,
    ) -> None:
        async def exercise() -> None:
            portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
            with patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile):
                self.assertEqual(await NodeApiService().list_apps(), ())

        asyncio.run(exercise())

    def test_schedule_system_action_requires_sudo_and_dispatches_once(self) -> None:
        async def exercise() -> None:
            service = NodeApiService()
            acl = AsyncMock()
            handler = Mock()
            service.set_acl(cast(Access_Control, acl))
            service.node_management.set_system_action_handler(handler)
            loop = asyncio.get_running_loop()
            with patch.object(loop, "call_later") as call_later:
                result = await service.node_management.schedule_system_action(
                    action=NodeSystemAction.RESTART_PROCESS,
                    auto_restart_running_apps=False,
                    silent=True,
                    actor_user_id=42,
                )

            acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
            self.assertEqual(result.action, NodeSystemAction.RESTART_PROCESS)
            dispatch = call_later.call_args.args[1]
            dispatch()
            handler.assert_called_once_with(NodeSystemAction.RESTART_PROCESS, False, True)

            with self.assertRaises(HTTPException) as raised:
                await service.node_management.schedule_system_action(
                    action=NodeSystemAction.REBOOT_HOST,
                    auto_restart_running_apps=True,
                    silent=False,
                    actor_user_id=42,
                )
            self.assertEqual(raised.exception.status_code, 409)

        asyncio.run(exercise())

    def test_portal_system_capabilities_only_allow_process_restart(self) -> None:
        async def exercise() -> None:
            service = NodeApiService()
            acl = AsyncMock()
            handler = Mock()
            service.set_acl(cast(Access_Control, acl))
            service.node_management.set_system_action_handler(handler)
            portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
            with patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile):
                capabilities = service.node_management.system_capabilities()
                self.assertEqual(
                    capabilities,
                    NodeSystemCapabilities(
                        actions=(NodeSystemAction.RESTART_PROCESS,),
                        supports_node_disk_settings=True,
                    ),
                )
                self.assertFalse(capabilities.supports_app_auto_restart)
                self.assertFalse(capabilities.supports_silent_restart)
                self.assertFalse(capabilities.supports_node_capacity)
                self.assertFalse(capabilities.supports_node_font_sources)
                self.assertTrue(capabilities.supports_node_disk_settings)
                self.assertFalse(capabilities.supports_discord_settings)
                self.assertFalse(capabilities.supports_app_installer_settings)
                with self.assertRaises(HTTPException) as raised:
                    await service.node_management.schedule_system_action(
                        action=NodeSystemAction.REBOOT_HOST,
                        auto_restart_running_apps=True,
                        silent=False,
                        actor_user_id=42,
                    )

            self.assertEqual(raised.exception.status_code, 400)
            handler.assert_not_called()

        asyncio.run(exercise())

    def test_portal_rejects_app_installer_settings(self) -> None:
        service = NodeApiService()
        service.set_manager(cast(Any, SimpleNamespace(bot=None)))
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]

        with patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile):
            self.assertFalse(service.node_management.system_capabilities().supports_app_installer_settings)
            with self.assertRaises(HTTPException) as raised:
                service.node_management.read_app_installer_settings()

        self.assertEqual(raised.exception.status_code, 400)

    def test_portal_rejects_app_installation_operations(self) -> None:
        service = NodeApiService()
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]

        with patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(service.app_installer.build_catalog())

        self.assertEqual(raised.exception.status_code, 400)

    def test_discord_settings_capability_requires_an_attached_discord_bot(self) -> None:
        service = NodeApiService()
        manager = SimpleNamespace(bot=None)
        service.set_manager(cast(Any, manager))

        without_bot = service.node_management.system_capabilities()
        manager.bot = object()
        with_bot = service.node_management.system_capabilities()

        self.assertFalse(without_bot.supports_discord_settings)
        self.assertTrue(with_bot.supports_discord_settings)

    def test_restart_schedule_state_round_trip_and_sudo_update(self) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temp_dir:
                config_path = Path(temp_dir) / "configuration.json"
                with patch.object(MaintenanceService, "_BOT_CONFIGURATION_PATH", config_path):
                    maintenance = MaintenanceService()
                    maintenance.update_restart_intervals(
                        {RestartTarget.BOT: 90},
                        anchor_timestamp=int(datetime.fromisoformat("2026-07-01T10:00:00+10:00").timestamp()),
                        saved_at_timestamp=int(datetime.fromisoformat("2026-07-01T08:00:00+10:00").timestamp()),
                    )
                    triggered_at = datetime.fromisoformat("2026-07-01T10:30:00+10:00")
                    maintenance.mark_triggered((RestartTarget.BOT,), triggered_at=triggered_at)
                    service = NodeApiService()
                    acl = AsyncMock()
                    service.set_acl(cast(Access_Control, acl))
                    service.node_management.set_maintenance_service(
                        maintenance,
                        (RestartTarget.BOT, RestartTarget.SYSTEM),
                    )

                    state = service.node_management.read_restart_schedules()
                    self.assertEqual(NodeRestartScheduleState.from_mapping(state.to_mapping()), state)
                    self.assertEqual(
                        [entry.target for entry in state.schedules],
                        [RestartTarget.BOT, RestartTarget.SYSTEM],
                    )
                    self.assertTrue(state.schedules[0].enabled)
                    self.assertEqual(state.schedules[0].interval_minutes, 90)
                    self.assertEqual(
                        state.schedules[0].last_triggered_timestamp,
                        int(triggered_at.timestamp()),
                    )

                    self.assertEqual(
                        state.schedules[0].next_restart_timestamp,
                        int(datetime.fromisoformat("2026-07-01T11:30:00+10:00").timestamp()),
                    )

                    updated = await service.node_management.update_restart_schedule(
                        target=RestartTarget.SYSTEM,
                        interval_minutes=7 * 24 * 60,
                        anchor_timestamp=int(datetime.fromisoformat("2026-07-02T10:00:00+10:00").timestamp()),
                        actor_user_id=42,
                    )

                    acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
                    system_schedule = next(entry for entry in updated.schedules if entry.target is RestartTarget.SYSTEM)
                    self.assertTrue(system_schedule.enabled)
                    self.assertEqual(system_schedule.interval_minutes, 7 * 24 * 60)

        asyncio.run(exercise())

    def test_restart_schedule_read_rejects_stale_configuration(self) -> None:
        service = NodeApiService()
        maintenance = Mock(spec=MaintenanceService)
        maintenance.reload.return_value = False
        service.node_management.set_maintenance_service(
            cast(MaintenanceService, maintenance),
            (RestartTarget.BOT,),
        )

        with self.assertRaises(HTTPException) as raised:
            service.node_management.read_restart_schedules()

        self.assertEqual(raised.exception.status_code, 503)
        maintenance.reload.assert_called_once_with()

    def test_restart_state_uses_process_sentinel_and_optional_voice_record(
        self,
    ) -> None:
        service = NodeApiService()
        with (
            patch("node_api.node_service.psutil.Process") as process_cls,
            patch(
                "node_api.node_service.read_process_restart_record",
                return_value=RestartRecord(timestamp=1_782_909_000, kind=RestartKind.MANUAL_SYS),
            ) as read_process,
            patch(
                "node_api.node_service.read_voice_restart_record",
                return_value=RestartRecord(timestamp=1_782_912_600, kind=RestartKind.MANUAL_VOICE),
            ),
        ):
            process_cls.return_value.create_time.return_value = 1_782_800_000
            state = service.node_management.read_restart_state()

        read_process.assert_called_once_with(default_timestamp=1_782_800_000)
        self.assertEqual(
            state,
            NodeRestartState(
                node=service.node_name,
                process=NodeRestartRecord(timestamp=1_782_909_000, kind=RestartKind.MANUAL_SYS),
                voice=NodeRestartRecord(timestamp=1_782_912_600, kind=RestartKind.MANUAL_VOICE),
            ),
        )
        self.assertEqual(NodeRestartState.from_mapping(state.to_mapping()), state)

    def test_skip_restart_schedule_requires_sudo_and_advances_next_restart(
        self,
    ) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temp_dir:
                config_path = Path(temp_dir) / "configuration.json"
                with patch.object(MaintenanceService, "_BOT_CONFIGURATION_PATH", config_path):
                    maintenance = MaintenanceService()
                    anchor_timestamp = int(datetime.fromisoformat("2026-07-01T10:00:00+10:00").timestamp())
                    maintenance.update_restart_intervals(
                        {RestartTarget.BOT: 90},
                        anchor_timestamp=anchor_timestamp,
                        saved_at_timestamp=int(datetime.fromisoformat("2026-07-01T08:00:00+10:00").timestamp()),
                    )
                    service = NodeApiService()
                    acl = AsyncMock()
                    service.set_acl(cast(Access_Control, acl))
                    service.node_management.set_maintenance_service(maintenance, (RestartTarget.BOT,))

                    updated = await service.node_management.skip_restart_schedule(
                        target=RestartTarget.BOT,
                        actor_user_id=42,
                    )

                    acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
                    entry = updated.schedules[0]
                    self.assertEqual(entry.skipped_through_timestamp, anchor_timestamp)
                    self.assertEqual(entry.next_restart_timestamp, anchor_timestamp + 90 * 60)
                    self.assertEqual(
                        NodeRestartScheduleState.from_mapping(updated.to_mapping()),
                        updated,
                    )

        asyncio.run(exercise())

    def test_build_system_summary_lists_running_app_names(self) -> None:
        fake_stats = Mock()
        fake_stats.system_snapshot.return_value = SimpleNamespace(
            cpu_percent=12,
            cpu_per_core_percent=(10, 14),
            ram_percent=30,
            ram_used_bytes=2 * 1024**3,
            ram_total_bytes=8 * 1024**3,
            primary_disk=None,
            disks=(),
        )
        service = NodeApiService()
        manager = object.__new__(App_Manager)
        minecraft = _build_app(Mock(), running=True)
        factorio = _build_app(Mock(), running=True)
        factorio.name, factorio.friendly, factorio.scope = "factorio_lab", "Factorio Lab", "factorio"
        beammp = _build_app(Mock())
        beammp.name, beammp.friendly, beammp.scope = "beammp_test", "BeamMP Test", "beammp"
        beammp.cfg.resource_points.startup = config.ResourcePointSet(cpu_points=50)
        spare = _build_app(Mock())
        spare.name, spare.friendly, spare.scope = "test_spare", "Test Spare", "spare"
        manager.apps = {app.name: app for app in (minecraft, factorio, beammp, spare)}
        capacity = Mock(return_value=config.NodeCapacityProfile(cpu_points_total=25, ram_points_total=50))
        service.set_manager(manager)

        with (
            patch.object(manager, "node_capacity", capacity),
            patch("node_api.system_service.Stats_System", return_value=fake_stats),
            patch("node_api.system_service.time.time", return_value=12_000),
            patch("node_api.system_service.psutil.Process") as process_cls,
            patch("node_api.system_service.psutil.boot_time", return_value=10_200),
        ):
            process_cls.return_value.create_time.return_value = 11_700
            summary = service.system_monitoring.build_summary()

        capacity.assert_called_once_with()
        for app in manager.apps.values():
            self.assertEqual(cast(Mock, app.check_running).call_count, 1)
        self.assertEqual(summary.running_names, ("Factorio Lab", "Minecraft Alpha"))
        self.assertEqual(summary.running_app_ids, ("factorio_lab", "minecraft_alpha"))
        self.assertEqual(summary.running_app_scopes, ("factorio", "minecraft"))
        self.assertEqual(summary.start_blocked_app_ids, ("beammp_test",))
        self.assertEqual(summary.bot_uptime_seconds, 300)
        self.assertEqual(summary.uptime_seconds, 1_800)

    def test_build_config_list_uses_app_config_files(self) -> None:
        app = _build_app(Mock())
        config_file = AppConfigFile(
            id="server/server.properties",
            label="server.properties",
            relative_path="server.properties",
            root_id="server",
            root_label="Server Properties",
            kind=AppConfigFileKind.GAME,
            read_power_level=Power_Level.user,
            write_power_level=Power_Level.sudo,
            size_bytes=14,
            modified_at=datetime(2026, 5, 26, 12, 0, 0),
            write_notice="Restart the game to apply this config file.",
        )
        app.list_config_files = Mock(return_value=(config_file,))  # type: ignore[method-assign]

        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        with patch.object(config, "MOD_WEB_SERVER", server):
            service = NodeApiService()
            model = service.storage.build_config_list(app=app)

        self.assertIsInstance(model, NodeConfigList)
        self.assertEqual(model.node, "erin")
        self.assertEqual(model.configs[0].id, "server/server.properties")
        self.assertEqual(model.configs[0].kind, "game")
        self.assertEqual(model.configs[0].read_power_level, Power_Level.user)
        self.assertEqual(model.configs[0].write_power_level, Power_Level.sudo)
        self.assertEqual(model.configs[0].write_notice, "Restart the game to apply this config file.")
        self.assertIn("B", model.configs[0].size_text)

    def test_build_config_list_filters_entries_above_actor_level(self) -> None:
        app = _build_app(Mock())
        public_config = AppConfigFile(
            id="public/visitor.toml",
            label="visitor.toml",
            relative_path="visitor.toml",
            root_id="public",
            root_label="Public Configs",
            kind=AppConfigFileKind.MOD,
            read_power_level=Power_Level.visitor,
            write_power_level=Power_Level.sudo,
            size_bytes=12,
            modified_at=datetime(2026, 5, 26, 12, 0, 0),
        )
        private_config = AppConfigFile(
            id="private/admin.toml",
            label="admin.toml",
            relative_path="admin.toml",
            root_id="private",
            root_label="Private Configs",
            kind=AppConfigFileKind.GAME,
            read_power_level=Power_Level.user,
            write_power_level=Power_Level.root,
            size_bytes=13,
            modified_at=datetime(2026, 5, 26, 12, 1, 0),
        )
        app.list_config_files = Mock(return_value=(public_config, private_config))  # type: ignore[method-assign]

        service = NodeApiService()
        acl = Access_Control(pointer=Path("missing-users.json"))
        acl._roles = {42: Power_Level.visitor}  # type: ignore[attr-defined]
        service.set_acl(acl)

        model = service.storage.build_config_list(app=app, actor_user_id=42)

        self.assertEqual([entry.id for entry in model.configs], ["public/visitor.toml"])

    def test_read_config_file_wraps_app_content(self) -> None:
        app = _build_app(Mock())
        config_file = AppConfigFile(
            id="server/server.properties",
            label="server.properties",
            relative_path="server.properties",
            root_id="server",
            root_label="Server Properties",
            kind=AppConfigFileKind.GAME,
            read_power_level=Power_Level.user,
            write_power_level=Power_Level.sudo,
            size_bytes=11,
            modified_at=datetime(2026, 5, 26, 12, 0, 0),
        )
        app.read_config_file = Mock(  # type: ignore[method-assign]
            return_value=AppConfigFileContent(
                file=config_file,
                content="motd=hello\n",
                warning="This config needs attention.",
            )
        )

        service = NodeApiService()
        content = service.storage.read_config_file(
            app=app,
            config_id="server/server.properties",
        )

        self.assertEqual(content.app_name, "minecraft_alpha")
        self.assertEqual(content.content, "motd=hello\n")
        self.assertEqual(content.config.relative_path, "server.properties")
        self.assertEqual(content.warning, "This config needs attention.")
        self.assertEqual(NodeConfigContent.from_mapping(content.to_mapping()), content)
        legacy_payload = content.to_mapping()
        legacy_payload.pop("warning")
        self.assertIsNone(NodeConfigContent.from_mapping(legacy_payload).warning)

    def test_config_root_download_creates_archive_from_visible_root_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            root_path = temp_path / "config"
            root_path.mkdir()
            first_path = root_path / "alpha.toml"
            first_path.write_text("enabled=true\n", encoding="utf-8")
            nested_path = root_path / "nested"
            nested_path.mkdir()
            second_path = nested_path / "beta.json"
            second_path.write_text("{}", encoding="utf-8")
            archive_path = temp_path / "Minecraft_Alpha_mod-configs_configs.zip"

            class _ConfigDownloadApp(_DummyApp):
                @property
                def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
                    return (
                        AppConfigFileRoot(
                            id="mod-configs",
                            label="Mod Configs",
                            path=root_path,
                            kind=AppConfigFileKind.MOD,
                            read_power_level_override=Power_Level.visitor,
                        ),
                    )

            app = _build_app(Mock(), app_type=_ConfigDownloadApp)

            with patch("node_api.storage_service.File_Utils.compress", new=AsyncMock(return_value=archive_path)) as compress:
                service = NodeApiService()
                response = asyncio.run(
                    service.storage.build_config_root_download_response(
                        app=app,
                        root_id="mod-configs",
                        actor_user_id=None,
                    )
                )

        assert isinstance(response, FileResponse)
        self.assertEqual(Path(response.path), archive_path)
        compress.assert_awaited_once_with(
            (first_path, second_path),
            "Minecraft_Alpha_mod-configs_configs.zip",
            arc_base=root_path,
            unique_output=True,
        )

    def test_factorio_mod_settings_state_reports_missing_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            state = NodeApiService().factorio_mod_settings_state(app=_build_factorio_app(Path(temp_dir)))

        self.assertIsInstance(state, NodeFactorioModSettings)
        self.assertFalse(state.file_exists)
        self.assertIsNone(state.size_bytes)

    def test_sync_factorio_generation_from_running_world_uses_bridge_map_exchange_string(
        self,
    ) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_lab"
        app.friendly = "Factorio Lab"
        app.running_map_exchange_string = AsyncMock(return_value=">>>eA==<<<")
        expected_state = object()
        service = NodeApiService()

        with (
            patch(
                "apps.factorio.node_api.import_factorio_map_exchange_string",
                new=AsyncMock(),
            ) as import_map_exchange_string,
            patch.object(service, "_invalidate_state_caches") as invalidate_state_caches,
            patch.object(service._factorio, "generation_state", return_value=expected_state),
        ):
            result = asyncio.run(service.sync_factorio_generation_from_running_world(app=app))

        self.assertIs(result, expected_state)
        app.running_map_exchange_string.assert_awaited_once_with()
        import_map_exchange_string.assert_awaited_once_with(app=app, map_exchange_string=">>>eA==<<<")
        invalidate_state_caches.assert_called_once_with(app_name="factorio_lab")

    def test_factorio_mod_settings_state_reports_existing_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            settings_path = app_dir / "mods" / "mod-settings.dat"
            settings_path.parent.mkdir()
            settings_path.write_bytes(b"factorio-settings")
            state = NodeApiService().factorio_mod_settings_state(app=_build_factorio_app(app_dir))

        self.assertTrue(state.file_exists)
        self.assertEqual(state.size_bytes, len(b"factorio-settings"))
        self.assertIsNotNone(state.size_text)
        self.assertIsNotNone(state.modified_at)

    def test_delete_factorio_mod_settings_removes_file_and_reports_missing(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            settings_path = app_dir / "mods" / "mod-settings.dat"
            settings_path.parent.mkdir()
            settings_path.write_bytes(b"factorio-settings")
            state = NodeApiService().delete_factorio_mod_settings(app=_build_factorio_app(app_dir))

            self.assertFalse(settings_path.exists())

        self.assertFalse(state.file_exists)

    def test_list_apps_uses_lowest_config_root_read_level(self) -> None:
        class _ConfigRootsApp(_DummyApp):
            @property
            def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
                return (
                    AppConfigFileRoot(
                        id="public",
                        label="Public Configs",
                        path=Path("/tmp/public"),
                        kind=AppConfigFileKind.MOD,
                        read_power_level_override=Power_Level.visitor,
                    ),
                    AppConfigFileRoot(
                        id="private",
                        label="Private Configs",
                        path=Path("/tmp/private"),
                        kind=AppConfigFileKind.GAME,
                    ),
                )

        app = _build_app(Mock(), app_type=_ConfigRootsApp)
        app.manage_embed_color = 0x22C55E
        app.config_file_read_level_override = Power_Level.user
        app.config_file_write_level_override = Power_Level.sudo
        app.save_file_write_level_override = Power_Level.user
        manager = cast(Any, SimpleNamespace(apps={app.name: app}))

        service = NodeApiService()
        service.set_manager(manager)

        entries = asyncio.run(service.list_apps())

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].config_read_level, Power_Level.visitor)

    def test_single_mod_directory_download_is_zipped(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            mod_path = temp_path / "DirectoryMod"
            mod_path.mkdir()
            (mod_path / "mod.txt").write_text("mod-data", encoding="utf-8")
            archive_path = temp_path / "zips" / "Minecraft_Alpha_DirectoryMod.zip"
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=mod_path.parent))
            app = _build_app(Mock(get=Mock(return_value=mod), reload_mods=AsyncMock()))

            with patch(
                "node_api.client_pack.compress_mod_archive_entries",
                new=AsyncMock(return_value=archive_path),
            ) as compress:
                download = asyncio.run(
                    NodeClientPackService(
                        node_name=lambda: "yuki",
                        require_acl=lambda: cast(Access_Control, Mock()),
                        http_exception=node_api._http_exception,
                        invalidate_app_state=lambda _app_name: None,
                        invalidate_mod_inventory=lambda _app_name: None,
                    ).single_mod_download_file(app=app, mod=mod, http_exception=node_api._http_exception)
                )

        self.assertTrue(download.is_archive)
        self.assertEqual(download.filename, "Minecraft_Alpha_DirectoryMod.zip")
        self.assertEqual(download.path, archive_path)
        (compression,) = compress.await_args_list
        archive_entries, archive_name = compression.args
        self.assertEqual(tuple(entry.source_path for entry in archive_entries), (mod_path,))
        self.assertEqual(
            tuple(entry.archive_path.as_posix() for entry in archive_entries),
            ("DirectoryMod",),
        )
        self.assertEqual(archive_name, "Minecraft_Alpha_DirectoryMod.zip")
        self.assertTrue(compression.kwargs["unique_output"])

    def test_single_disabled_file_mod_download_uses_logical_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            disabled_path = temp_path / "disabled.jar.disabled"
            disabled_path.write_bytes(b"disabled")
            mod = _TestMod(
                Mod_Config(
                    name="disabled.jar",
                    directory=temp_path,
                    placement=ModPlacement.SERVER_DISABLED,
                )
            )
            app = _build_app(Mock(get=Mock(return_value=mod), reload_mods=AsyncMock()))

            download = asyncio.run(
                NodeClientPackService(
                    node_name=lambda: "yuki",
                    require_acl=lambda: cast(Access_Control, Mock()),
                    http_exception=node_api._http_exception,
                    invalidate_app_state=lambda _app_name: None,
                    invalidate_mod_inventory=lambda _app_name: None,
                ).single_mod_download_file(app=app, mod=mod, http_exception=node_api._http_exception)
            )

        self.assertFalse(download.is_archive)
        self.assertEqual(download.path, disabled_path)
        self.assertEqual(download.filename, "disabled.jar")

    def test_selected_mod_download_creates_archive_from_selected_mods(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            first_path = temp_path / "first.jar"
            second_path = temp_path / "second.jar"
            first_path.write_bytes(b"first")
            second_path.write_bytes(b"second")
            archive_path = temp_path / "Minecraft_Alpha_selected_mods.zip"
            first = _TestMod(Mod_Config(name=first_path.name, directory=first_path.parent))
            second = _TestMod(Mod_Config(name=second_path.name, directory=second_path.parent))
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = {
                "first.jar": first,
                "second.jar": second,
            }.__getitem__
            app = _build_app(mod_manager)

            with patch(
                "node_api.client_pack.compress_mod_archive_entries",
                new=AsyncMock(return_value=archive_path),
            ) as compress:
                service = NodeApiService()
                response = asyncio.run(
                    service.build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(mod_names=("first.jar", "second.jar")),
                    )
                )

        self.assertEqual(Path(response.path), archive_path)
        (compression,) = compress.await_args_list
        archive_entries, archive_name = compression.args
        self.assertEqual(
            tuple(entry.source_path for entry in archive_entries),
            (first_path, second_path),
        )
        self.assertEqual(
            tuple(entry.archive_path.as_posix() for entry in archive_entries),
            ("first.jar", "second.jar"),
        )
        self.assertEqual(archive_name, "Minecraft_Alpha_selected_mods.zip")

    def test_excluded_mod_selection_archives_the_complement(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            mods = tuple(
                _TestMod(Mod_Config(name=f"{name}.jar", directory=temp_path))
                for name in ("first", "second", "third")
            )
            for mod in mods:
                mod.storage_path.write_bytes(mod.name.encode())
            archive_path = temp_path / "Minecraft_Alpha_selected_mods.zip"
            mods_by_name = {mod.name: mod for mod in mods}
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = mods_by_name.__getitem__
            mod_manager.list_mods.return_value = mods
            app = _build_app(mod_manager)

            with patch(
                "node_api.client_pack.compress_mod_archive_entries",
                new=AsyncMock(return_value=archive_path),
            ) as compress:
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            mod_names=("second.jar",),
                            selected_only=True,
                            excluded_only=True,
                        ),
                    )
                )

        self.assertEqual(Path(response.path), archive_path)
        (compression,) = compress.await_args_list
        archive_entries, _archive_name = compression.args
        self.assertEqual(
            tuple(entry.archive_path.as_posix() for entry in archive_entries),
            ("first.jar", "third.jar"),
        )

    def test_single_directory_mod_archive_keeps_mod_folder_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            zips_path.mkdir()
            mod_path = temp_path / "DirectoryMod"
            mod_path.mkdir()
            (mod_path / "mod.txt").write_text("mod-data", encoding="utf-8")
            mod = _TestMod(Mod_Config(name=mod_path.name, directory=mod_path.parent))
            app = _build_app(Mock(get=Mock(return_value=mod), reload_mods=AsyncMock()))

            with patch.object(config, "DIR_ZIPS", zips_path):
                download = asyncio.run(
                    NodeClientPackService(
                        node_name=lambda: "yuki",
                        require_acl=lambda: cast(Access_Control, Mock()),
                        http_exception=node_api._http_exception,
                        invalidate_app_state=lambda _app_name: None,
                        invalidate_mod_inventory=lambda _app_name: None,
                    ).single_mod_download_file(app=app, mod=mod, http_exception=node_api._http_exception)
                )
                with zipfile.ZipFile(download.path) as archive:
                    self.assertEqual(sorted(archive.namelist()), ["DirectoryMod/mod.txt"])

    def test_selected_directory_mod_download_preserves_each_folder_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            zips_path.mkdir()
            first_path = temp_path / "mod_folder_A"
            second_path = temp_path / "mod_folder_B"
            first_path.mkdir()
            second_path.mkdir()
            (first_path / "config.json").write_text("{}", encoding="utf-8")
            nested_path = second_path / "Resources"
            nested_path.mkdir()
            (nested_path / "payload.xml").write_text("<xml />", encoding="utf-8")
            first = _TestMod(Mod_Config(name=first_path.name, directory=first_path.parent))
            second = _TestMod(Mod_Config(name=second_path.name, directory=second_path.parent))
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = {
                first.name: first,
                second.name: second,
            }.__getitem__
            app = _build_app(mod_manager)

            with patch.object(config, "DIR_ZIPS", zips_path):
                service = NodeApiService()
                response = asyncio.run(
                    service.build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(mod_names=(first.name, second.name)),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        sorted(archive.namelist()),
                        [
                            "mod_folder_A/config.json",
                            "mod_folder_B/Resources/",
                            "mod_folder_B/Resources/payload.xml",
                        ],
                    )

    def test_selected_mixed_mod_download_preserves_file_and_folder_layout(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            zips_path.mkdir()
            file_path = temp_path / "alpha.jar"
            file_path.write_bytes(b"jar")
            folder_path = temp_path / "mod_folder_B"
            folder_path.mkdir()
            (folder_path / "ModInfo.xml").write_text("<mod />", encoding="utf-8")
            file_mod = _TestMod(Mod_Config(name=file_path.name, directory=file_path.parent))
            folder_mod = _TestMod(Mod_Config(name=folder_path.name, directory=folder_path.parent))
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = {
                file_mod.name: file_mod,
                folder_mod.name: folder_mod,
            }.__getitem__
            app = _build_app(mod_manager)

            with patch.object(config, "DIR_ZIPS", zips_path):
                service = NodeApiService()
                response = asyncio.run(
                    service.build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(mod_names=(file_mod.name, folder_mod.name)),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        sorted(archive.namelist()),
                        ["alpha.jar", "mod_folder_B/ModInfo.xml"],
                    )

    def test_marker_backed_mods_archive_with_logical_names(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            disabled_path = temp_path / "disabled.jar.disabled"
            client_path = temp_path / "client.jar.client"
            disabled_path.write_bytes(b"disabled")
            client_path.write_bytes(b"client")
            disabled = _TestMod(
                Mod_Config(
                    name="disabled.jar",
                    directory=temp_path,
                    placement=ModPlacement.SERVER_DISABLED,
                )
            )
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = {
                disabled.name: disabled,
                client.name: client,
            }.__getitem__
            app = _build_app(mod_manager)

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(mod_names=(disabled.name, client.name)),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(sorted(archive.namelist()), ["client.jar", "disabled.jar"])

    def test_client_pack_archive_includes_downloadable_server_only_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            regular_path = temp_path / "regular.jar"
            client_path = temp_path / "client.jar.client"
            server_path = temp_path / "server.jar"
            for pointer in (regular_path, client_path, server_path):
                pointer.write_bytes(pointer.name.encode())
            regular = _TestMod(Mod_Config(name="regular.jar", directory=temp_path))
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            server = _TestMod(
                Mod_Config(
                    name="server.jar",
                    directory=temp_path,
                    classification_override=ModClassificationOverride(
                        mod_type=ModType.SERVER,
                        download_block_reason=None,
                    ),
                )
            )
            mods = {mod.name: mod for mod in (regular, client, server)}
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = mods.__getitem__
            mod_manager.list_mods.return_value = tuple(mods.values())
            app = _build_app(mod_manager)

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            publish_client_pack=True,
                            publish_changelog="Initial client pack.",
                        ),
                    )
                )
                assert response.filename is not None
                self.assertNotEqual(Path(response.path).name, response.filename)
                self.assertTrue(
                    Path(response.path).stem.startswith(f"{Path(response.filename).stem}-")
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        sorted(archive.namelist()),
                        ["client.jar", "regular.jar", "server.jar"],
                    )

                selected_response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            mod_names=(server.name,),
                            selected_only=True,
                            client_pack=True,
                        ),
                    )
                )
                with zipfile.ZipFile(Path(selected_response.path)) as archive:
                    self.assertIn("server.jar", archive.namelist())
                self.assertNotEqual(Path(response.path), Path(selected_response.path))

    def test_client_pack_archive_includes_client_overrides(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            overrides_path = temp_path / "client-overrides"
            overrides_path.mkdir()
            (overrides_path / "options.txt").write_text("client settings", encoding="utf-8")
            (temp_path / "required.jar").write_bytes(b"required")
            (temp_path / "client.jar.client").write_bytes(b"client")
            required = _TestMod(Mod_Config(name="required.jar", directory=temp_path))
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mods = {mod.name: mod for mod in (required, client)}
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.get.side_effect = mods.__getitem__
            mod_manager.list_mods.return_value = tuple(mods.values())
            app = _build_app(mod_manager)
            app.cfg.client_overrides_dir = overrides_path

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            publish_client_pack=True,
                            publish_changelog="Include client overrides.",
                        ),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        set(archive.namelist()),
                        {"required.jar", "client.jar", "overrides/options.txt"},
                    )

    def test_client_pack_archive_supports_modrinth_format(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            (temp_path / "client.jar.client").write_bytes(b"client")
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (client,)
            app = _build_app(mod_manager)
            app.cfg.version = AppVersion(
                main="1.21.1",
                loader="fabric",
                framework="0.16.10",
            )

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            pack_format=PackFormat.MODRINTH,
                            publish_client_pack=True,
                            publish_changelog="Publish Modrinth pack.",
                        ),
                    )
                )
                self.assertTrue(str(response.path).endswith(".mrpack"))
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        set(archive.namelist()),
                        {"modrinth.index.json", "overrides/mods/client.jar"},
                    )
                    index = json.loads(archive.read("modrinth.index.json"))
                    self.assertRegex(index["versionId"], r"^\d{4}-\d{2}-\d{2}(?:\.\d+)?$")

    def test_client_pack_archive_supports_curseforge_launcher_import(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            (temp_path / "client.jar.client").write_bytes(b"client")
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (client,)
            app = _build_app(mod_manager)
            app.cfg.version = AppVersion(main="1.21.1", loader="vanilla")

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            pack_format=PackFormat.CURSEFORGE,
                            publish_client_pack=True,
                            publish_changelog="Publish CurseForge Launcher pack.",
                        ),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(
                        set(archive.namelist()),
                        {"manifest.json", "overrides/mods/client.jar"},
                    )
                    manifest = json.loads(archive.read("manifest.json"))

            self.assertEqual(manifest["minecraft"]["modLoaders"], [])
            self.assertEqual(manifest["files"], [])
            self.assertIsNotNone(app.cfg.client_pack_published_hash)

    def test_failed_curseforge_export_does_not_publish_client_pack(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            (temp_path / "client.jar.client").write_bytes(b"client")
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (client,)
            app = _build_app(mod_manager)
            app.cfg.version = AppVersion(main="1.21.1", loader="unsupported", framework="1.0.0")

            with self.assertRaisesRegex(HTTPException, "Unsupported CurseForge loader") as raised:
                asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            pack_format=PackFormat.CURSEFORGE,
                            publish_client_pack=True,
                            publish_changelog="This must not publish.",
                        ),
                    )
                )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIsNone(app.cfg.client_pack_published_hash)
        self.assertIsNone(app.cfg.client_pack_published_version)
        self.assertEqual(app.cfg.client_pack_releases, ())

    def test_client_pack_download_blocks_after_published_content_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            mod_path = temp_path / "client.jar.client"
            mod_path.write_bytes(b"published")
            client = _TestMod(
                Mod_Config(
                    name="client.jar",
                    directory=temp_path,
                    placement=ModPlacement.CLIENT_ONLY,
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (client,)
            app = _build_app(mod_manager)
            service = NodeApiService()

            with patch.object(config, "DIR_ZIPS", zips_path):
                asyncio.run(
                    service.build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(
                            client_pack=True,
                            publish_client_pack=True,
                            publish_changelog="Publish client pack.",
                        ),
                    )
                )
                mod_path.write_bytes(b"changed")
                with self.assertRaisesRegex(HTTPException, "publish or regenerate") as raised:
                    asyncio.run(
                        service.build_mod_download_response(
                            app=app,
                            request=NodeDownloadRequest(client_pack=True),
                        )
                    )

            self.assertEqual(raised.exception.status_code, 409)

    def test_client_pack_download_blocks_while_configuration_is_dirty_even_when_hash_matches(
        self,
    ) -> None:
        manager = Mock()
        manager.reload_mods = AsyncMock()
        app = _build_app(manager)
        app.cfg.client_pack_current_hash = "a" * 64
        app.cfg.client_pack_published_hash = "a" * 64
        app.cfg.client_pack_published_version = "2026-07-04"
        app.cfg.client_pack_content_dirty = True

        with self.assertRaisesRegex(HTTPException, "unpublished changes") as raised:
            asyncio.run(
                NodeApiService().build_mod_download_response(
                    app=app,
                    request=NodeDownloadRequest(client_pack=True),
                )
            )

        self.assertEqual(raised.exception.status_code, 409)

    def test_factorio_rejects_client_pack_generation(self) -> None:
        mod_manager = Mock()
        mod_manager.reload_mods = AsyncMock()
        app = _build_app(mod_manager)
        app.scope = "factorio"
        app.cfg.scope = "factorio"

        with self.assertRaisesRegex(HTTPException, "does not support client pack"):
            asyncio.run(
                NodeApiService().build_mod_download_response(
                    app=app,
                    request=NodeDownloadRequest(client_pack=True),
                )
            )

    def test_server_pack_includes_enabled_non_downloadable_server_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zips_path = temp_path / "zips"
            (temp_path / "server.jar").write_bytes(b"server")
            server = _TestMod(
                Mod_Config(
                    name="server.jar",
                    directory=temp_path,
                    classification_override=ModClassificationOverride(
                        mod_type=ModType.SERVER,
                        download_block_reason=ModDownloadBlockReason.SERVER_ONLY,
                    ),
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (server,)
            app = _build_app(mod_manager)

            with patch.object(config, "DIR_ZIPS", zips_path):
                response = asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(pack_purpose=PackPurpose.SERVER),
                    )
                )
                with zipfile.ZipFile(Path(response.path)) as archive:
                    self.assertEqual(archive.namelist(), ["server.jar"])

    def test_client_pack_archive_rejects_non_downloadable_required_mod(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            (temp_path / "blocked.jar").write_bytes(b"blocked")
            blocked = _TestMod(
                Mod_Config(
                    name="blocked.jar",
                    directory=temp_path,
                    classification_override=ModClassificationOverride(
                        mod_type=ModType.CLIENT,
                        download_block_reason=ModDownloadBlockReason.ARTIFACT,
                    ),
                )
            )
            mod_manager = Mock()
            mod_manager.reload_mods = AsyncMock()
            mod_manager.list_mods.return_value = (blocked,)
            app = _build_app(mod_manager)

            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    NodeApiService().build_mod_download_response(
                        app=app,
                        request=NodeDownloadRequest(client_pack=True),
                    )
                )

            self.assertEqual(raised.exception.status_code, 400)
            self.assertIn("must be downloadable", str(raised.exception.detail))

    def test_empty_selected_mod_download_returns_404(self) -> None:
        mod_manager = Mock()
        mod_manager.reload_mods = AsyncMock()
        app = _build_app(mod_manager)

        service = NodeApiService()
        with self.assertRaises(Exception) as raised:
            asyncio.run(
                service.build_mod_download_response(
                    app=app,
                    request=NodeDownloadRequest(selected_only=True),
                )
            )

        self.assertEqual(getattr(raised.exception, "status_code"), 404)
        self.assertEqual(getattr(raised.exception, "detail"), "No selected downloadable mods found.")
        mod_manager.get.assert_not_called()

    def test_blocked_single_mod_download_returns_403(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mod_path = Path(temp_dir) / "builtin"
            mod_path.write_bytes(b"mod-data")
            mod = _TestMod(
                Mod_Config(
                    name=mod_path.name,
                    directory=mod_path.parent,
                    download_block_reason=ModDownloadBlockReason.BUILTIN,
                )
            )
            app = _build_app(Mock(get=Mock(return_value=mod), reload_mods=AsyncMock()))

            service = NodeApiService()
        with self.assertRaises(Exception) as raised:
            asyncio.run(service.build_mod_download_response(app=app, request=NodeDownloadRequest(mod_name=mod.name)))

        self.assertEqual(getattr(raised.exception, "status_code"), 403)

    def test_queue_relay_tts_returns_skipped_reason_for_runtime_error(self) -> None:
        service = NodeApiService()
        relay_tts = Mock()
        relay_tts.queue_relay_message = AsyncMock(side_effect=RuntimeError("Relay author is not listening to TTS."))
        service.relay_tts.set_queue(cast(Any, relay_tts))

        result = asyncio.run(
            service.relay_tts.queue_request(
                NodeRelayTTSRequest(
                    guild_id=123,
                    channel_id=456,
                    message_id=789,
                    text="Stone Age",
                    user_id=42,
                    source_app="minecraft_survival",
                    player_name="Alice",
                )
            )
        )

        self.assertFalse(result.queued)
        self.assertEqual(result.reason, "Relay author is not listening to TTS.")

    def test_remote_relay_tts_forwarder_posts_signed_request_for_yuki(self) -> None:
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="123456789012345678",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="https://yuki.example",
                    node_api_base_url="https://yuki.example/api/node",
                )
            ),
        )
        bot_config = config.BotConfiguration(KnownBots={yuki_snapshot.profile.id: yuki_snapshot})
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            token_secret="secret",
        )

        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "configuration.json"
            config.save_bot_configuration(config_path, bot_config)
            forwarder = RemoteRelayTTSForwarder()
            forwarder._bot_configuration_path = config_path

            response = {"queued": True, "spoken": "Stone Age", "queue_size": 3}
            requests_response = Mock(status_code=200)
            requests_response.json.return_value = response

            with (
                patch.object(config, "MOD_WEB_SERVER", server),
                patch("node_api.service.requests.post", return_value=requests_response) as post_mock,
            ):
                spoken, queue_size = asyncio.run(
                    forwarder.queue_discord_relay_message(
                        123,
                        456,
                        789,
                        "Stone Age",
                        user_id=42,
                        source_app="minecraft_survival",
                        player_name="Alice",
                    )
                )

        self.assertEqual(spoken, "Stone Age")
        self.assertEqual(queue_size, 3)
        post_kwargs = post_mock.call_args.kwargs
        self.assertEqual(post_mock.call_args.args[0], "https://yuki.example/api/node/relay/tts")
        self.assertEqual(
            post_kwargs["json"],
            {
                "guild_id": 123,
                "channel_id": 456,
                "message_id": 789,
                "text": "Stone Age",
                "user_id": 42,
                "source_app": "minecraft_survival",
                "player_name": "Alice",
            },
        )
        token = post_kwargs["headers"]["Authorization"].split(" ", 1)[1]
        grant = verify_node_token(
            secret="secret",
            token=token,
            node="yuki",
            app=None,
            required_scopes=(NodeApiScope.RELAY_TTS,),
        )
        self.assertEqual(grant.subject, "relay-tts:erin")


if __name__ == "__main__":
    unittest.main()
