from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path

from fastapi import FastAPI

import config
from _manager import App_Manager, ManagedApp
from _security import Access_Control, Power_Level
from maintenance import MaintenanceService
from mod_web_auth import ModWebAuthService
from node_api.chat_service import WebChatRelayPublisher
from node_api.relay import RelayTTSQueue
from node_api.service import NodeApiService
from node_api.system import NodeSystemActionHandler
from restart_targets import RestartTarget
from user_preferences import ModWebUserSettings
from user_settings_store import ModWebUserSettingsStore
from web_api.transfers import TransferRegistry

from .client_pack_drafts import ClientPackDraftStore
from .constants import log
from .utils import _http_exception


class ModWebDashboardBackend:
    def __init__(
        self,
        *,
        auth: ModWebAuthService | None = None,
        node_api: NodeApiService | None = None,
        client_pack_drafts: ClientPackDraftStore | None = None,
        user_settings: ModWebUserSettingsStore | None = None,
    ) -> None:
        self._manager: App_Manager | None = None
        self._acl: Access_Control | None = None
        self._auth: ModWebAuthService = auth or ModWebAuthService()
        self._node_api: NodeApiService = node_api or NodeApiService()
        session_cache_directory: Path | None = config.MOD_WEB_AUTH.session_cache_directory
        draft_cache_directory = (
            None
            if session_cache_directory is None
            else session_cache_directory / "client_pack_drafts"
        )
        self.client_pack_drafts = client_pack_drafts or ClientPackDraftStore(
            draft_cache_directory
        )
        self._user_settings = user_settings or ModWebUserSettingsStore()
        self._chat_relay: WebChatRelayPublisher | None = None
        self.transfers = TransferRegistry()
        self._node_api.set_web_auth(self._auth)

    @property
    def manager(self) -> App_Manager | None:
        return self._manager

    @property
    def acl(self) -> Access_Control | None:
        return self._acl

    @property
    def auth(self) -> ModWebAuthService:
        return self._auth

    @property
    def node_api(self) -> NodeApiService:
        return self._node_api

    @property
    def chat_relay(self) -> WebChatRelayPublisher | None:
        return self._chat_relay

    def user_settings_for(self, *, user_id: int, refresh: bool = False) -> ModWebUserSettings:
        return self._user_settings.get(user_id=user_id, refresh=refresh)

    def invalidate_user_settings(self) -> None:
        self._user_settings.invalidate()

    def save_user_settings(
        self, *, user_id: int, settings: ModWebUserSettings, expected_revision: str | None = None,
    ) -> bool:
        return self._user_settings.set(user_id=user_id, settings=settings, expected_revision=expected_revision)

    def set_manager(self, manager: App_Manager) -> None:
        self._manager = manager
        self._node_api.set_manager(manager)

    def replace_manager(self, manager: App_Manager | None) -> None:
        self._manager = manager
        if manager is not None:
            self._node_api.set_manager(manager)

    def set_acl(self, acl: Access_Control) -> None:
        self._acl = acl
        self._node_api.set_acl(acl)

    def replace_acl(self, acl: Access_Control | None) -> None:
        self._acl = acl
        if acl is not None:
            self._node_api.set_acl(acl)

    def set_relay_tts_service(self, relay_tts_service: RelayTTSQueue | None) -> None:
        self._node_api.relay_tts.set_queue(relay_tts_service)

    def set_chat_relay_service(self, chat_relay: WebChatRelayPublisher | None) -> None:
        self._chat_relay = chat_relay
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

    def replace_chat_relay_service(self, chat_relay: WebChatRelayPublisher | None) -> None:
        self.set_chat_relay_service(chat_relay)

    def register_node_api_routes(self, app: FastAPI) -> None:
        self._node_api.register_routes(app)

    def start_background_tasks(self) -> None:
        self._node_api.start_background_tasks()

    def begin_shutdown(self) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self.client_pack_drafts.close)
            cleanup.callback(self._auth.close)
            self._node_api.begin_shutdown()

    def resolve_app(self, app_name: str) -> ManagedApp:
        if self._manager is None:
            log.warning("Mod web app resolve failed because manager is missing: app=%s", app_name)
            raise _http_exception(503, "App manager is not available yet.")
        try:
            log.debug("Mod web resolving app: app=%s", app_name)
            return self._manager.get(app_name)
        except Exception as xcp:
            log.warning("Mod web app not found: app=%s", app_name)
            raise _http_exception(404, f"Unknown app: {app_name}") from xcp

    def managed_apps(self) -> tuple[ManagedApp, ...]:
        if self._manager is None:
            return ()
        return tuple(sorted(self._manager.apps.values(), key=lambda item: item.friendly.casefold()))

    def user_has_level(self, *, user_id: int, required_level: Power_Level) -> bool:
        if self._acl is None:
            return False
        return self._acl.can(user_id, required_level)

    def user_level(self, *, user_id: int) -> Power_Level:
        if self._acl is None:
            return Power_Level.guest
        return self._acl.level_of(user_id)


__all__: tuple[str, ...] = ("ModWebDashboardBackend",)
