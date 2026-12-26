"""Shared dependencies, constants, and models for split status UI mixins."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from fastapi.exceptions import RequestValidationError

from web_api.status_content import status_svg_markup as _status_svg_markup

from _async_utils import run_blocking
from _utils import Utilities
from . import avatars as mod_web_avatars
from .constants import (
    _MOD_WEB_REPOSITORY_URL,
    log,
)
from .nicegui_protocols import (
    ModWebUi,
    ModWebValueContainer,
    _value_as_object,
    _value_as_text,
)
from .runtime_imports import (
    MOD_WEB_ACTION_BASE_CLASSES,
    Awaitable,
    Button,
    Callable,
    Iterable,
    Label,
    LiteralString,
    Mapping,
    ModWebSessionPersistence,
    ModWebUser,
    Path,
    Power_Level,
    Request,
    StarletteResponse,
    aiohttp,
    asyncio,
    cast,
    config,
    inspect,
    json,
    lru_cache,
    requests,
    urlencode,
)
from .service_base import ModWebServiceSupport
from .status_appearance import ModWebUserAppearanceMixin
from .types import (
    ModWebNodeStatus,
    ModWebNotificationTrayItemKind,
    ModWebNotificationTrayItemState,
    RemoteNodeCircuitOpenError,
    _ModWebLinkSpec,
    _ModWebLoginAdministrator,
    _ModWebNodePresenceBadgeSpec,
    _ModWebNotificationTrayItem,
    _ModWebStatusPageConfig,
)
from .ui_helpers import ModWebUiHelpersMixin

if TYPE_CHECKING:
    from nicegui.elements.button import Button

_TRANSFER_OVERLAY_TRACK_HEIGHT_REM = 0.38
_USER_HEADER_SURFACE_MIN_HEIGHT_REM = 4.9
_USER_HEADER_ICON_BUTTON_CLASSES = (
    "mod-list-button secondary mod-user-header-icon-button px-3 py-2"
)
_LOGIN_ADMINISTRATOR_LEVELS: tuple[Power_Level, ...] = (
    Power_Level.root,
    Power_Level.sudo,
    Power_Level.admin,
)
# Historical ACL members who cannot serve as active support contacts.
_LOGIN_CONTACT_EXCLUDED_USER_IDS: frozenset[int] = frozenset({792_857_784_508_219_404})


class ModWebStatusFeatureSupport(ModWebServiceSupport):
    """Typed base for independent status features composed by the service."""


# Explicitly shared implementation contract for feature mixins.
__all__ = (
    "Any",
    "Awaitable",
    "Button",
    "Callable",
    "Decimal",
    "Iterable",
    "Label",
    "Literal",
    "LiteralString",
    "MOD_WEB_ACTION_BASE_CLASSES",
    "Mapping",
    "ModWebNodeStatus",
    "ModWebNotificationTrayItemKind",
    "ModWebNotificationTrayItemState",
    "ModWebServiceSupport",
    "ModWebSessionPersistence",
    "ModWebStatusFeatureSupport",
    "ModWebUi",
    "ModWebUiHelpersMixin",
    "ModWebUser",
    "ModWebUserAppearanceMixin",
    "ModWebValueContainer",
    "Path",
    "Power_Level",
    "RemoteNodeCircuitOpenError",
    "Request",
    "RequestValidationError",
    "StarletteResponse",
    "TYPE_CHECKING",
    "Utilities",
    "_LOGIN_ADMINISTRATOR_LEVELS",
    "_LOGIN_CONTACT_EXCLUDED_USER_IDS",
    "_MOD_WEB_REPOSITORY_URL",
    "_ModWebLinkSpec",
    "_ModWebLoginAdministrator",
    "_ModWebNodePresenceBadgeSpec",
    "_ModWebNotificationTrayItem",
    "_ModWebStatusPageConfig",
    "_TRANSFER_OVERLAY_TRACK_HEIGHT_REM",
    "_USER_HEADER_ICON_BUTTON_CLASSES",
    "_USER_HEADER_SURFACE_MIN_HEIGHT_REM",
    "_status_svg_markup",
    "_value_as_object",
    "_value_as_text",
    "aiohttp",
    "asyncio",
    "cast",
    "config",
    "dataclass",
    "date",
    "datetime",
    "field",
    "inspect",
    "json",
    "log",
    "lru_cache",
    "mod_web_avatars",
    "requests",
    "run_blocking",
    "timedelta",
    "timezone",
    "urlencode",
)
