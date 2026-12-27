"""FastAPI application and lifecycle for Portal."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

import config
import identity
from _http_server import ThreadedHttpServer
from _manager import App_Manager
from _security import Access_Control
from apps._app import App
from maintenance import MaintenanceService
from mirror_service import MirrorService
from mod_web_auth import ModWebUser
from node_api.chat_service import WebChatRelayPublisher
from node_api.relay import RelayTTSQueue
from node_api.system import NodeSystemActionHandler
from restart_targets import RestartTarget

from .actions import ModWebActionsMixin
from .avatars import _discord_avatar_uri, _user_avatar_data_uri
from .backend import ModWebDashboardBackend
from .constants import _MOD_WEB_STARTUP_TIMEOUT_SECONDS, log
from .home import ModWebHomeMixin
from .links import mod_web_node_app_path, mod_web_node_chat_path
from .models import ModWebModelsMixin
from .routes import ModWebRoutesMixin
from .streams import ModWebStreamsMixin


class ModWebService(
    ModWebRoutesMixin,
    ModWebStreamsMixin,
    ModWebModelsMixin,
    ModWebHomeMixin,
    ModWebActionsMixin,
):
    def __init__(self, *, backend: ModWebDashboardBackend | None = None) -> None:
        super().__init__(backend=backend)
        self._server = ThreadedHttpServer(
            "mod-web", self.create_app, startup_timeout=_MOD_WEB_STARTUP_TIMEOUT_SECONDS,
        )

    def set_manager(self, manager: App_Manager) -> None:
        self._backend.set_manager(manager)
        app_count = len(manager.apps) if isinstance(getattr(manager, "apps", None), dict) else "unknown"
        log.info("Mod web manager attached: apps=%s", app_count)

    def set_acl(self, acl: Access_Control) -> None:
        self._backend.set_acl(acl)

    def set_relay_tts_service(self, relay_tts_service: RelayTTSQueue | None) -> None:
        self._backend.set_relay_tts_service(relay_tts_service)

    def set_chat_relay_service(self, chat_relay: WebChatRelayPublisher | None) -> None:
        self._backend.set_chat_relay_service(chat_relay)

    def set_system_action_handler(self, handler: NodeSystemActionHandler) -> None:
        self._backend.set_system_action_handler(handler)

    def set_maintenance_service(
        self,
        maintenance_service: MaintenanceService,
        available_targets: tuple[RestartTarget, ...],
    ) -> None:
        self._backend.set_maintenance_service(maintenance_service, available_targets)

    @staticmethod
    def _web_display_name(user: ModWebUser) -> str:
        return identity.Name_Cache().web_display_name(
            user.discord_id,
            user.display_name,
        )

    @staticmethod
    def _web_chat_author_display_name(
        user: ModWebUser,
        *,
        scope: str | None,
        platforms: tuple[str, ...] = (),
        preferred_platform: str | None = None,
    ) -> str:
        return identity.Name_Cache().web_display_name(
            user.discord_id,
            user.display_name,
            scope=scope,
            platforms=platforms,
            preferred_platform=preferred_platform,
        )

    @staticmethod
    def _discord_avatar_uri(user: ModWebUser) -> str | None:
        return _discord_avatar_uri(
            user_id=user.discord_id,
            avatar_hash=user.avatar_hash,
        )

    def _user_avatar_uri(self, user: ModWebUser) -> str:
        discord_avatar_uri = self._discord_avatar_uri(user)
        if discord_avatar_uri is not None:
            return discord_avatar_uri
        level = self._user_level(user)
        return _user_avatar_data_uri(level)

    def app_url(self, app_name: str) -> str:
        return f"{config.MOD_WEB_SERVER.public_base_url}{self.app_path(app_name)}"

    def app_path(self, app_name: str) -> str:
        return self.node_app_path(self._default_mod_web_node_name(), app_name)

    def app_chat_url(self, app_name: str) -> str:
        return f"{config.MOD_WEB_SERVER.public_base_url}{self.app_chat_path(app_name)}"

    def app_chat_path(self, app_name: str) -> str:
        return self.node_app_chat_path(self._default_mod_web_node_name(), app_name)

    def node_app_path(self, node_name: str, app_name: str) -> str:
        return mod_web_node_app_path(node_name, app_name)

    def node_app_chat_path(self, node_name: str, app_name: str) -> str:
        return mod_web_node_chat_path(node_name, app_name)

    def index_url(self) -> str:
        return config.MOD_WEB_SERVER.public_base_url

    def index_path(self) -> str:
        return "/"

    @property
    def mirror_service(self) -> MirrorService | None:
        """Return the Portal-owned mirror service, if this process hosts it."""

        return self._mirrors

    def create_app(self) -> FastAPI:
        @asynccontextmanager
        async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
            if self._shutting_down:
                self._remote_app_state_broker.reopen()
                self._remote_chat_broker.reopen()
                self._console_stdout_broker.reopen()
                self._shutting_down = False
            try:
                self._backend.start_background_tasks()
                yield
            finally:
                await self._on_shutdown()

        app = FastAPI(title="Yukibot Dashboard", openapi_url=None, lifespan=lifespan)
        self.register_routes(app)
        return app

    async def start(self, manager: App_Manager | None = None, acl: Access_Control | None = None) -> None:
        if manager is not None:
            self.set_manager(manager)
        if acl is not None:
            self.set_acl(acl)
        server = config.MOD_WEB_SERVER
        await self._server.start(host=server.host, port=server.port)
        log.info(
            "Mod web server started: bind=%s:%s public=%s node_api=%s",
            server.host, server.port, server.public_base_url, server.node_api_base_url,
        )
        log.info(
            "Mod web auth config: enabled=%s bypass=%s redirect=%s",
            self._auth.enabled, self._auth.bypass_enabled, self._auth.redirect_url,
        )

    async def open_mod_page(self, app: App) -> str:
        await self.start()
        return self.app_url(app.name)

    async def stop(self) -> None:
        self._shutting_down = True
        await self._server.stop()

    def begin_shutdown(self) -> None:
        self._shutting_down = True
        try:
            self._backend.begin_shutdown()
        finally:
            self.close_network_reports()

    async def _on_shutdown(self) -> None:
        try:
            self.begin_shutdown()
        finally:
            monitors = self._take_remote_node_monitors()
            try:
                results = await asyncio.gather(
                    *(monitor.close() for monitor in monitors),
                    self._remote_app_state_broker.close(),
                    self._remote_chat_broker.close(),
                    self._console_stdout_broker.close(),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
            finally:
                await self._close_remote_http_client()
