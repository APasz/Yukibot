from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from node_api.chat_service import WebChatRelayPublisher

    from .backend import ModWebDashboardBackend
    from .service import ModWebService
    from .service_base import ModWebServiceSupport

_SERVICE_MODULES = {
    "ModWebDashboardBackend": ".backend",
    "ModWebService": ".service",
    "ModWebServiceSupport": ".service_base",
    "WebChatRelayPublisher": "node_api.chat_service",
}


def __getattr__(name: str) -> type[object]:
    """Load services lazily so individual dashboard helpers can be imported independently."""
    if name not in _SERVICE_MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = cast(type[object], getattr(import_module(_SERVICE_MODULES[name], __name__), name))
    globals()[name] = value
    return value


__all__ = ("ModWebDashboardBackend", "ModWebService", "ModWebServiceSupport", "WebChatRelayPublisher")
