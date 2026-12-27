from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

import config
from _http_server import ThreadedHttpServer
from _manager import App_Manager
from _security import Access_Control
from maintenance import MaintenanceService
from restart_targets import RestartTarget

from .chat_service import WebChatRelayPublisher
from .relay import RelayTTSQueue
from .route_contracts import DiscordHealthSnapshot, DiscordServiceState
from .service import NodeApiService
from .system import NodeSystemActionHandler

log = logging.getLogger(__name__)
_NODE_API_STARTUP_TIMEOUT_SECONDS = 15.0


class NodeApiHttpService:
    def __init__(self) -> None:
        self._node_api = NodeApiService()
        self._server = ThreadedHttpServer(
            "node-api", self.create_app, startup_timeout=_NODE_API_STARTUP_TIMEOUT_SECONDS,
        )

    @property
    def enabled(self) -> bool:
        return config.NODE_API_SERVER is not None

    def set_relay_tts_service(self, relay_tts_service: RelayTTSQueue | None) -> None:
        self._node_api.relay_tts.set_queue(relay_tts_service)

    def set_discord_service_state(self, state: DiscordServiceState | None) -> None:
        self._node_api.set_discord_service_state(state)

    def set_discord_health(self, health: DiscordHealthSnapshot) -> None:
        self._node_api.set_discord_health(health)

    def set_chat_relay_service(self, chat_relay: WebChatRelayPublisher | None) -> None:
        self._node_api.chat.set_relay(chat_relay)

    def set_system_action_handler(self, handler: NodeSystemActionHandler) -> None:
        self._node_api.node_management.set_system_action_handler(handler)

    def set_maintenance_service(
        self,
        maintenance_service: MaintenanceService,
        available_targets: tuple[RestartTarget, ...],
    ) -> None:
        self._node_api.node_management.set_maintenance_service(
            maintenance_service,
            available_targets,
        )

    async def start(self, manager: App_Manager, *, acl: Access_Control | None = None) -> None:
        server = config.NODE_API_SERVER
        if server is None:
            return
        self._node_api.set_manager(manager)
        if acl is not None:
            self._node_api.set_acl(acl)
        await self._server.start(host=server.host, port=server.port)
        log.info("Node API server started: bind=%s:%s public=%s", server.host, server.port, server.node_api_base_url)

    async def stop(self) -> None:
        await self._server.stop()

    def create_app(self) -> FastAPI:
        @asynccontextmanager
        async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
            try:
                self._node_api.start_background_tasks()
                yield
            finally:
                self._node_api.begin_shutdown()

        app = FastAPI(lifespan=lifespan)
        self._node_api.register_routes(app)
        return app
