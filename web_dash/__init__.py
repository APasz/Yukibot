from __future__ import annotations

import importlib
from typing import cast

from node_api.chat_service import WebChatRelayPublisher

from . import nicegui_protocols, types
from .nicegui_protocols import (
    ModWebFastApiApp,
    ModWebNavigate,
    ModWebRefreshable,
    ModWebRouteUi,
    ModWebRunnerUi,
    ModWebUi,
)

ModWebDashboardBackend: object
ModWebService: object
ModWebServiceSupport: object


def __getattr__(name: str) -> object:
    if name == "ModWebDashboardBackend":
        backend_module = importlib.import_module(".backend", __name__)
        return cast(object, backend_module.ModWebDashboardBackend)
    if name == "ModWebService":
        service_module = importlib.import_module(".service", __name__)
        return cast(object, service_module.ModWebService)
    if name == "ModWebServiceSupport":
        service_base_module = importlib.import_module(".service_base", __name__)
        return cast(object, service_base_module.ModWebServiceSupport)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)


__all__: tuple[str, ...] = (
    "ModWebDashboardBackend",
    "ModWebFastApiApp",
    "ModWebNavigate",
    "ModWebRefreshable",
    "ModWebRouteUi",
    "ModWebRunnerUi",
    "ModWebService",
    "ModWebServiceSupport",
    "ModWebUi",
    "WebChatRelayPublisher",
    "nicegui_protocols",
    "types",
)
