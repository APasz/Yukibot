from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import logging
import mimetypes
import re
import tempfile
import threading
import time
import uuid
from asyncio.events import AbstractEventLoop
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Mapping,
    MutableMapping,
)
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from functools import lru_cache
from html import escape
from logging import Logger
from pathlib import Path, PurePosixPath
from re import Pattern
from typing import (
    TYPE_CHECKING,
    Any,
    LiteralString,
    ParamSpec,
    Protocol,
    TypeAlias,
    TypeVar,
    assert_never,
    cast,
)
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import aiohttp
import hikari
import requests
from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse
from hikari.impl.gateway_bot import GatewayBot
from hikari.users import OwnUser
from requests.models import Response
from starlette.responses import Response as StarletteResponse
from starlette.responses import StreamingResponse

import config
from _authority import AuthorityResource, read_json_object
from _discord import cached_member_role_color, color_int_to_hex
from _manager import App_Manager, ManagedApp, app_scope_from_name
from _security import Access_Control, Power_Level
from _utils import Utilities
from apps._app import App, AppRuntimeFault, AppVersionSource
from apps._config import (
    AppTitleFont,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    ClientPackPolicy,
    ClientPackRelease,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModPlacement,
    ModType,
)
from apps._node_api import NodeModUploadSource
from apps.minecraft.pack_export import PackFormat, PackPurpose
from apps._blueprint_models import (
    NodeBlueprintEntry,
    NodeBlueprintFileEntry,
    NodeBlueprintList,
    NodeBlueprintMutationResult,
)
from chat_hub import (
    DEFAULT_CHAT_AUTHOR_COLOR_HEX,
    ChatAttachment,
    ChatAuthorKind,
    ChatEndpointKind,
    ChatEvent,
    ChatLink,
    ChatMessageReference,
    ChatReferenceKind,
)
from config import AuthorityEndpoint, BotMetadataModWeb, BotMetadataSnapshot
from maintenance import MaintenanceService
from mod_web_auth import (
    ModWebAuthError,
    ModWebAuthService,
    ModWebSessionPersistence,
    ModWebUser,
)
from web_api.theme import BadgeTone
from node_api.service import NodeApiService
from node_api.node import (
    NodeCapacityMutationResult,
    NodeDiskEntry,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
)
from node_api.app_installer import (
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
)
from node_api.app_state import (
    ClientPackFilePreview,
    NodeAppActivityProviderEntry,
    NodeAppEntry,
    NodeAppMutationAction,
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
    NodeChatRoomSnapshot,
    NodeChatStreamEvent,
    NodeChatStreamEventKind,
)
from node_api.console import (
    NodeConsoleActionEntry,
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleActionParameter,
    NodeConsoleStdoutSnapshot,
    NodeConsoleStdoutStreamEvent,
)
from apps._config_models import (
    ConfigDocument,
    ConfigEntry,
    ConfigCatalogue,
    ConfigDeleted,
    NodeFactorioModSettings,
)
from node_api.files import (
    NodeSaveEntry,
    NodeSaveList,
)
from node_api.mod import (
    NodeModEntry,
    NodeModList,
    NodeModMutationAction,
    NodeModMutationResult,
    NodeModSummary,
    NodeModUploadBatchResult,
    NodeModUploadResult,
    required_mod_mutation_level,
)
from node_api.relay import RelayTTSQueue
from node_api.settings import (
    NodeSettingChoice,
    NodeSettingEntry,
    NodeSettingList,
    NodeSettingMutationResult,
    NodeSettingsActionResult,
)
from node_api.system import (
    NodeRestartRecord,
    NodeRestartScheduleEntry,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemActionHandler,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    NodeSystemDiskSummary,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogEntry,
    NodeSystemLogTail,
    NodeSystemSample,
    NodeSystemSummary,
)
from node_auth import NodeAccessGrant, NodeApiScope, issue_node_token
from restart_targets import RestartTarget

__all__: tuple[str, ...] = (
    "AbstractEventLoop",
    "Access_Control",
    "Any",
    "App",
    "App_Manager",
    "AppRuntimeFault",
    "AsyncIterator",
    "AppTitleFont",
    "AppVersionSource",
    "AuthorityEndpoint",
    "AuthorityResource",
    "Awaitable",
    "BadgeTone",
    "BotMetadataModWeb",
    "BotMetadataSnapshot",
    "Callable",
    "ChatAttachment",
    "ChatAuthorKind",
    "ChatEndpointKind",
    "ChatEvent",
    "ChatLink",
    "ChatMessageReference",
    "ChatReferenceKind",
    "ClientPackConfig",
    "ClientPackFilePreview",
    "ClientPackKubeJsScript",
    "ClientPackMetadataConfig",
    "ClientPackPolicy",
    "ClientPackRelease",
    "Coroutine",
    "DEFAULT_CHAT_AUTHOR_COLOR_HEX",
    "Enum",
    "FileResponse",
    "GatewayBot",
    "Iterable",
    "LiteralString",
    "Logger",
    "ManagedApp",
    "Mapping",
    "ModType",
    "ModDownloadBlockReason",
    "ModMetadataOverrides",
    "ModPageLink",
    "ModPlacement",
    "ModWebAuthError",
    "ModWebAuthService",
    "ModWebSessionPersistence",
    "ModWebUser",
    "MaintenanceService",
    "MutableMapping",
    "NodeAccessGrant",
    "NodeApiScope",
    "NodeApiService",
    "NodeAppActivityProviderEntry",
    "NodeAppEntry",
    "NodeAppInstallerSettingsMutationResult",
    "NodeAppInstallerSettingsState",
    "NodeAppResourcePointSummary",
    "NodeAppMutationAction",
    "NodeAppMutationResult",
    "NodeAppRuntimeSummary",
    "NodeAppStateStreamEvent",
    "NodeAppTransitionState",
    "NodeBlueprintEntry",
    "NodeBlueprintFileEntry",
    "NodeBlueprintList",
    "NodeBlueprintMutationResult",
    "NodeChatRoomSnapshot",
    "NodeChatStreamEvent",
    "NodeChatStreamEventKind",
    "ConfigDocument",
    "ConfigEntry",
    "ConfigCatalogue",
    "ConfigDeleted",
    "NodeCapacityMutationResult",
    "NodeDiskEntry",
    "NodeDiskManagementState",
    "NodeDiskSettingsMutationResult",
    "NodeDiscordSettingsMutationResult",
    "NodeConsoleActionEntry",
    "NodeConsoleActionExecutionResult",
    "NodeConsoleActionList",
    "NodeConsoleActionParameter",
    "NodeConsoleStdoutSnapshot",
    "NodeConsoleStdoutStreamEvent",
    "NodeFontSourceSettingsMutationResult",
    "NodeFactorioModSettings",
    "NodeModEntry",
    "NodeModList",
    "NodeModMutationAction",
    "NodeModMutationResult",
    "NodeModSummary",
    "NodeModUploadBatchResult",
    "NodeModUploadResult",
    "NodeModUploadSource",
    "NodeSaveEntry",
    "NodeSaveList",
    "NodeSettingChoice",
    "NodeSettingEntry",
    "NodeSettingList",
    "NodeSettingMutationResult",
    "NodeSettingsActionResult",
    "NodeStateStreamEvent",
    "NodeSystemHistory",
    "NodeSystemAction",
    "NodeSystemActionHandler",
    "NodeSystemCapabilities",
    "NodeSystemActionResult",
    "NodeRestartRecord",
    "NodeRestartScheduleEntry",
    "NodeRestartScheduleState",
    "NodeRestartState",
    "NodeSystemDiskSummary",
    "NodeSystemSample",
    "NodeSystemLogCatalog",
    "NodeSystemLogEntry",
    "NodeSystemLogTail",
    "NodeStateTopic",
    "NodeSystemSummary",
    "OwnUser",
    "ParamSpec",
    "Path",
    "PackFormat",
    "PackPurpose",
    "Pattern",
    "Power_Level",
    "Protocol",
    "PurePosixPath",
    "RedirectResponse",
    "RelayTTSQueue",
    "Request",
    "RestartTarget",
    "Response",
    "StarletteResponse",
    "StreamingResponse",
    "TYPE_CHECKING",
    "TypeAlias",
    "TypeVar",
    "Utilities",
    "aiohttp",
    "app_scope_from_name",
    "assert_never",
    "asyncio",
    "base64",
    "cached_member_role_color",
    "cast",
    "color_int_to_hex",
    "config",
    "dataclass",
    "datetime",
    "escape",
    "field",
    "hashlib",
    "hikari",
    "inspect",
    "issue_node_token",
    "json",
    "logging",
    "lru_cache",
    "mimetypes",
    "parse_qsl",
    "quote",
    "re",
    "read_json_object",
    "replace",
    "requests",
    "required_app_mutation_level",
    "required_app_mutation_scope",
    "required_mod_mutation_level",
    "tempfile",
    "threading",
    "time",
    "urlencode",
    "urlsplit",
    "urlunsplit",
    "uuid",
)
