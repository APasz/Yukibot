from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from fastapi import Request
from fastapi.responses import RedirectResponse

import authority_service
import config
from _authority import AuthorityResource, read_json_object
from _json_data import decode_json
from _manager import app_scope_from_name
from apps._blueprint_models import BLUEPRINTS_ROUTE, BlueprintSelection, NodeBlueprintList, NodeBlueprintMutationResult
from apps._config_models import ConfigCatalogue
from apps._scs_truck_simulator import SCS_TRUCK_SIMULATOR_PROFILES_BY_SCOPE
from apps.gmod import GMOD_MANAGE_EMBED_COLOR
from apps.minecraft.pack_export import PackFormat, PackPurpose
from config import AuthorityEndpoint, BotMetadataModWeb, BotMetadataSnapshot
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry, NodeAppRuntimeSummary
from node_api.console import NodeConsoleActionExecutionResult, NodeConsoleActionList, NodeConsoleStdoutSnapshot
from node_api.files import NodeSaveList
from node_api.mod import NodeModList
from node_api.route_contracts import node_ping_url
from node_api.settings import NodeSettingList, NodeSettingMutationResult, NodeSettingsActionResult
from node_api.system import NodeSystemHistory, NodeSystemLogCatalog, NodeSystemLogTail, NodeSystemSummary
from node_auth import NodeApiScope
from web_api.browser import SIGN_IN_PATH, safe_next_path
from web_api.home_routes import LEGACY_UTILITIES_PATH

from .constants import (
    _KNOWN_BOT_SNAPSHOT_CACHE_TTL_SECONDS,
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    log,
)
from .links import mod_web_node_path, mod_web_node_system_path, node_proxy_apps_path
from .node_access import (
    HttpNodeAppAccess,
    NodeAppAccess,
    node_app_entries,
)
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .utils import _http_exception


@dataclass(frozen=True, slots=True)
class _PathCacheSignature:
    exists: bool
    mtime_ns: int | None
    size: int | None

    @classmethod
    def from_path(cls, path: Path) -> _PathCacheSignature:
        try:
            stat = path.stat()
        except OSError:
            return cls(exists=False, mtime_ns=None, size=None)
        return cls(exists=True, mtime_ns=stat.st_mtime_ns, size=stat.st_size)


@dataclass(frozen=True, slots=True)
class _KnownBotSnapshotCache:
    captured_at_seconds: float
    local_signature: _PathCacheSignature
    authority_signature: _PathCacheSignature
    loader_id: int
    authority_path_resolver_id: int
    snapshots: tuple[config.BotMetadataSnapshot, ...]


class ModWebModelsMixin(ModWebServiceSupport):
    _known_bot_snapshot_cache: _KnownBotSnapshotCache | None = None
    _CHAT_ALIASES = ("/chat/", "/mod-web/chat/")
    _APP_ALIASES = ("/apps/", "/app/", "/mods/", "/mod-web/apps/", "/mod-web/mods/")
    _LOCAL_ALIASES = _CHAT_ALIASES + _APP_ALIASES

    _PORTAL_OWNED_PATH_PREFIXES: tuple[str, ...] = (
        LEGACY_UTILITIES_PATH,
        "/api/home/",
        "/api/chat/",
        "/api/workspace/",
        "/api/monitor/",
        "/auth/",
        "/mod-web/assets/",
        "/mod-web/dev/",
        "/mod-web/mirrors",
        "/mod-web/network",
        "/users",
        "/mod-web/users",
        "/profile",
        "/mod-web/profile",
        "/aliases",
        "/mod-web/aliases",
        "/mod-web/frontend/",
        "/api/about/",
        "/api/signin/",
    )
    _SIGN_IN_RETURN_PATHS: frozenset[str] = frozenset({
        SIGN_IN_PATH, "/auth/login", "/auth/dev-login", "/auth/error", "/api/signin/config",
    })
    _NODE_SCOPED_PATH_PREFIX: str = "/mod-web/nodes/"
    _DEFAULT_APP_COLOR_HEX: str = "#96212B"
    _SCS_APP_COLOR_HEX_BY_SCOPE: dict[str, str] = {
        scope: f"#{profile.manage_embed_color:06X}"
        for scope, profile in SCS_TRUCK_SIMULATOR_PROFILES_BY_SCOPE.items()
    }
    _APP_COLOR_HEX_BY_SCOPE: dict[str, str] = {
        "base": "#6B7280",
        "beammp": "#F97316",
        "factorio": "#DC6B0F",
        "gmod": f"#{GMOD_MANAGE_EMBED_COLOR:06X}",
        "minecraft": "#22C55E",
        "satisfactory": "#F59E0B",
        "sevendays": "#B91C1C",
        **_SCS_APP_COLOR_HEX_BY_SCOPE,
    }

    @staticmethod
    def _dev_cluster_node_links() -> tuple[ModWebNodeLink, ...]:
        raw_payload = config.env_opt("DEV_CLUSTER_NODE_LINKS_JSON")
        if raw_payload is None:
            return ()
        try:
            payload = decode_json(raw_payload)
        except ValueError as xcp:
            log.warning("Mod web failed to parse DEV_CLUSTER_NODE_LINKS_JSON: %s", xcp)
            return ()
        if not isinstance(payload, list):
            log.warning("Mod web ignored DEV_CLUSTER_NODE_LINKS_JSON because the payload is not a JSON array.")
            return ()

        links: list[ModWebNodeLink] = []
        for item in payload:
            if not isinstance(item, dict):
                log.warning("Mod web ignored a DEV_CLUSTER_NODE_LINKS_JSON entry because it is not a JSON object.")
                continue
            try:
                node_name = str(item["node_name"]).strip()
                label = str(item.get("label", node_name)).strip()
                node_api_public_base_url = str(item["node_api_public_base_url"]).strip()
                if not node_name or not label or not node_api_public_base_url:
                    raise ValueError("fields must not be blank")
                resolved_public_base_url = config.resolve_node_api_public_base_url(
                    node_api_public_base_url,
                    mod_web_public_base_url=config.MOD_WEB_SERVER.public_base_url,
                )
                node_api_base_url = config.resolve_node_api_base_url(
                    resolved_public_base_url,
                    source_name="DEV_CLUSTER_NODE_LINKS_JSON",
                )
            except (KeyError, TypeError, ValueError) as xcp:
                log.warning("Mod web ignored invalid DEV_CLUSTER_NODE_LINKS_JSON entry: %s", xcp)
                continue
            links.append(
                ModWebNodeLink(
                    node_name=node_name,
                    label=label,
                    url=mod_web_node_system_path(node_name),
                    api_base_url=node_api_base_url,
                    api_url=node_proxy_apps_path(node_name),
                    is_current=False,
                    latency_probe_url=node_ping_url(node_api_base_url),
                )
            )
        return tuple(links)

    @staticmethod
    def _dashboard_node_snapshot_allowed(snapshot: config.BotMetadataSnapshot) -> bool:
        return snapshot.profile.bot_profile is not None

    @classmethod
    def _portal_default_node_snapshot(cls) -> config.BotMetadataSnapshot | None:
        """Prefer Yuki, then sister profiles in declaration order."""
        snapshots = cls._known_bot_snapshots()
        for profile in config.BotProfileName:
            if not profile.has_discord_bot:
                continue
            for snapshot in snapshots:
                if snapshot.profile.bot_profile is profile and snapshot.features.mod_web is not None:
                    return snapshot
        return None

    @classmethod
    def _portal_default_node_name(cls) -> str | None:
        dev_cluster_links = cls._dev_cluster_node_links()
        for link in dev_cluster_links:
            if link.node_name.casefold() == config.BotProfileName.YUKI.value.casefold():
                return link.node_name
        if dev_cluster_links:
            return dev_cluster_links[0].node_name
        snapshot = cls._portal_default_node_snapshot()
        mod_web = None if snapshot is None else snapshot.features.mod_web
        if mod_web is None:
            return None
        return mod_web.node_name

    @classmethod
    def _default_mod_web_node_name(cls) -> str:
        return cls._portal_default_node_name() or config.MOD_WEB_SERVER.node_name

    @classmethod
    def _resolved_app_color_hex(
        cls,
        *,
        app_name: str,
        scope: str | None,
        color_hex: str | None,
    ) -> str | None:
        normalised_color_hex: str | None = None if color_hex is None else color_hex.strip() or None
        if normalised_color_hex is not None and normalised_color_hex.casefold() != cls._DEFAULT_APP_COLOR_HEX.casefold():
            return normalised_color_hex
        resolved_scope: str | None = None
        if isinstance(scope, str) and scope.strip():
            resolved_scope = scope.strip().casefold()
        else:
            resolved_scope = app_scope_from_name(app_name)
            if resolved_scope is not None:
                resolved_scope = resolved_scope.casefold()
        if resolved_scope is None:
            return normalised_color_hex
        return cls._APP_COLOR_HEX_BY_SCOPE.get(resolved_scope, normalised_color_hex)

    @classmethod
    def _resolved_remote_app_entry(cls, entry: NodeAppEntry) -> NodeAppEntry:
        resolved_color_hex = cls._resolved_app_color_hex(
            app_name=entry.name,
            scope=entry.scope,
            color_hex=entry.color_hex,
        )
        if resolved_color_hex == entry.color_hex:
            return entry
        return replace(entry, color_hex=resolved_color_hex)

    def _current_node_link(self) -> ModWebNodeLink:
        node_name = config.MOD_WEB_SERVER.node_name
        is_portal = config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL
        api_base_url = (
            config.LOCAL_NODE_API_BASE_URL
            if is_portal
            else self._absolute_node_api_base_url(config.MOD_WEB_SERVER.node_api_base_url)
        )
        return ModWebNodeLink(
            node_name=node_name,
            label=self._current_node_label(),
            url=mod_web_node_system_path(node_name),
            api_base_url=api_base_url,
            api_url=node_proxy_apps_path(node_name),
            is_current=True,
            latency_probe_url=self._node_api.ping_url(base_url=api_base_url),
        )

    def _node_links(self) -> tuple[ModWebNodeLink, ...]:
        links: dict[str, ModWebNodeLink] = {}
        current = self._current_node_link()
        links[current.node_name.casefold()] = current

        for node in self._dev_cluster_node_links():
            key = node.node_name.casefold()
            if key in links:
                continue
            links[key] = node

        for snapshot in self._known_bot_snapshots():
            mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if mod_web is None:
                continue
            if not self._dashboard_node_snapshot_allowed(snapshot):
                log.warning(
                    "Mod web ignored registry node outside dashboard split: bot_id=%s profile=%s node=%s",
                    snapshot.profile.id,
                    None if snapshot.profile.bot_profile is None else snapshot.profile.bot_profile.value,
                    mod_web.node_name,
                )
                continue
            node_name: str = mod_web.node_name
            key: str = node_name.casefold()
            if key in links:
                continue
            links[key] = ModWebNodeLink(
                node_name=node_name,
                label=snapshot.profile.label or node_name,
                url=mod_web_node_system_path(node_name),
                api_base_url=mod_web.node_api_base_url.rstrip("/"),
                api_url=node_proxy_apps_path(node_name),
                is_current=False,
                latency_probe_url=self._node_api.ping_url(base_url=mod_web.node_api_base_url),
            )

        portal_node = self._portal_node_link()
        if portal_node is not None:
            links.setdefault(portal_node.node_name.casefold(), portal_node)
        return tuple(links.values())

    def _current_node_label(self) -> str:
        node_name: str = config.MOD_WEB_SERVER.node_name
        key: str = node_name.casefold()
        for snapshot in self._known_bot_snapshots():
            mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if mod_web is None or mod_web.node_name.casefold() != key:
                continue
            if snapshot.profile.label:
                return snapshot.profile.label
        if config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL:
            return "Portal"
        if key == config.ACTIVE_BOT_PROFILE.name.value.casefold():
            return config.ACTIVE_BOT_PROFILE.name.value.title()
        return node_name

    def _known_bot_snapshot_for_node(self, *, node_name: str) -> config.BotMetadataSnapshot | None:
        key: str = node_name.casefold()
        for snapshot in self._known_bot_snapshots():
            mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if mod_web is None or mod_web.node_name.casefold() != key:
                continue
            if not self._dashboard_node_snapshot_allowed(snapshot):
                continue
            return snapshot
        return None

    def _node_is_portal(self, node: ModWebNodeLink) -> bool:
        if node.is_current and config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL:
            return True
        snapshot = self._known_bot_snapshot_for_node(node_name=node.node_name)
        return snapshot is not None and snapshot.profile.bot_profile is config.BotProfileName.PORTAL

    def _portal_node_link(self) -> ModWebNodeLink | None:
        for snapshot in self._known_bot_snapshots():
            if snapshot.profile.bot_profile is not config.BotProfileName.PORTAL:
                continue
            mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if mod_web is None:
                return None
            return ModWebNodeLink(
                node_name=mod_web.node_name,
                label=snapshot.profile.label or "Portal",
                url=mod_web_node_system_path(mod_web.node_name),
                api_base_url=mod_web.node_api_base_url.rstrip("/"),
                api_url=node_proxy_apps_path(mod_web.node_name),
                is_current=False,
                latency_probe_url=self._node_api.ping_url(base_url=mod_web.node_api_base_url),
            )
        if config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL:
            return self._current_node_link()
        return None

    def _remote_node_link(self, node_name: str) -> ModWebNodeLink:
        key: str = node_name.casefold()
        for node in self._node_links():
            if node.node_name.casefold() == key:
                return node
        raise _http_exception(404, f"Unknown node: {node_name}")

    def _http_app_access(self, node: ModWebNodeLink, app_name: str, user: ModWebUser) -> NodeAppAccess:
        return HttpNodeAppAccess(reader=self, node=node, app_name=app_name, user=user)

    async def _remote_apps_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser | None,
        *,
        timeout: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> tuple[NodeAppEntry, ...]:
        payload: dict[str, object] = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/apps",
            scopes=(NodeApiScope.APPS_READ,),
            user=user,
            timeout=timeout,
        )
        return self._remote_apps_from_payload(payload)

    @staticmethod
    def _remote_apps_from_payload(payload: Mapping[str, object]) -> tuple[NodeAppEntry, ...]:
        return tuple(ModWebModelsMixin._resolved_remote_app_entry(entry) for entry in node_app_entries(payload))

    async def _remote_app_entry_async(
        self, node: ModWebNodeLink, app_name: str, user: ModWebUser, *, properties_only: bool = False
    ) -> NodeAppEntry:
        entry = await self._http_app_access(node, app_name, user).entry(properties_only=properties_only)
        return entry if properties_only else self._resolved_remote_app_entry(entry)

    async def _remote_mod_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeModList:
        return await self._http_app_access(node, app_name, user).mods()

    async def _remote_config_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> ConfigCatalogue:
        return await self._http_app_access(node, app_name, user).configs()

    async def _remote_save_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeSaveList:
        return await self._http_app_access(node, app_name, user).saves()

    async def _remote_blueprint_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeBlueprintList:
        return await self._http_app_access(node, app_name, user).blueprints()

    async def _remote_blueprint_delete_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        selection: BlueprintSelection,
        user: ModWebUser,
    ) -> NodeBlueprintMutationResult:
        path = f"/apps/{quote(app_name, safe='')}{BLUEPRINTS_ROUTE}/{quote(selection.id, safe='/')}"
        if selection.revision is not None:
            path += "?" + urlencode({"revision": selection.revision})
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=path,
            scopes=(NodeApiScope.BLUEPRINTS_WRITE,),
            user=user,
            method="DELETE", passthrough_errors=True,
        )
        return NodeBlueprintMutationResult.model_validate(payload)

    async def _remote_app_runtime_summary_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeAppRuntimeSummary:
        return await self._http_app_access(node, app_name, user).runtime()

    async def _remote_node_system_summary_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser | None,
    ) -> NodeSystemSummary:
        payload: dict[str, object] = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system",
            scopes=(NodeApiScope.APPS_READ,),
            user=user,
        )
        return NodeSystemSummary.from_mapping(payload)

    async def _remote_node_system_history_async(self, node: ModWebNodeLink, user: ModWebUser) -> NodeSystemHistory:
        payload: dict[str, object] = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/history",
            scopes=(NodeApiScope.APPS_READ,),
            user=user,
        )
        return NodeSystemHistory.from_mapping(payload)

    async def _remote_node_system_log_catalog_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeSystemLogCatalog:
        payload: dict[str, object] = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/system/logs",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return NodeSystemLogCatalog.from_mapping(payload)

    async def _remote_node_system_log_tail_async(
        self,
        node: ModWebNodeLink,
        log_path: str,
        *,
        max_lines: int,
        user: ModWebUser,
    ) -> NodeSystemLogTail:
        payload: dict[str, object] = await self._remote_json_async(
            node=node,
            app_name=None,
            path=f"/system/logs/{quote(log_path, safe='/')}?max_lines={max_lines}",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
        )
        return NodeSystemLogTail.from_mapping(payload)

    async def _remote_node_system_summary_or_none_async(
        self,
        node: ModWebNodeLink,
        user: ModWebUser | None,
        *,
        error_context: str,
    ) -> NodeSystemSummary | None:
        try:
            return await self._remote_node_system_summary_async(node, user)
        except Exception as xcp:
            if not (self._shutting_down or config.IS_SHUTTINGDOWN):
                log.warning("%s: node=%s error=%s", error_context, node.node_name, xcp)
            return None

    async def _remote_node_monitor_snapshot_async(
        self,
        *,
        node: ModWebNodeLink,
    ) -> tuple[tuple[NodeAppEntry, ...], NodeSystemSummary]:
        """Load the read-only state used by the Portal-owned node monitor."""

        app_entries, system_summary = await asyncio.gather(
            self._remote_apps_async(node, None),
            self._remote_node_system_summary_async(node, None),
        )
        return app_entries, system_summary

    async def _remote_setting_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeSettingList:
        return await self._http_app_access(node, app_name, user).settings()

    async def _remote_setting_write_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        setting_key: str,
        value: str,
        user: ModWebUser,
    ) -> NodeSettingMutationResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/settings/{quote(setting_key, safe='')}",
            scopes=(NodeApiScope.SETTINGS_WRITE,),
            user=user,
            method="PUT",
            json_payload={"value": value},
        )
        return NodeSettingMutationResult.from_mapping(payload)

    async def _remote_settings_save_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeSettingsActionResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/settings/save",
            scopes=(NodeApiScope.SETTINGS_WRITE,),
            user=user,
            method="POST",
        )
        return NodeSettingsActionResult.from_mapping(payload)

    async def _remote_settings_reload_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeSettingsActionResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/settings/reload",
            scopes=(NodeApiScope.SETTINGS_WRITE,),
            user=user,
            method="POST",
        )
        return NodeSettingsActionResult.from_mapping(payload)

    async def _remote_console_action_list_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeConsoleActionList:
        return await self._http_app_access(node, app_name, user).console_actions()

    async def _remote_console_stdout_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        *,
        max_lines: int,
        user: ModWebUser,
    ) -> NodeConsoleStdoutSnapshot:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/console/stdout?max_lines={max_lines}",
            scopes=(NodeApiScope.APP_CONTROL,),
            user=user,
            timeout=_REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        )
        return NodeConsoleStdoutSnapshot.from_mapping(payload)

    async def _remote_execute_console_action_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        action_key: str,
        raw_value: str | None,
        user: ModWebUser,
    ) -> NodeConsoleActionExecutionResult:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/console-actions/{quote(action_key, safe='')}",
            scopes=(NodeApiScope.APP_CONTROL,),
            user=user,
            method="POST",
            json_payload={"value": raw_value},
            timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
        )
        return NodeConsoleActionExecutionResult.from_mapping(payload)

    @staticmethod
    def _download_query(
        *,
        enabled_only: bool,
        selected_only: bool,
        excluded_only: bool = False,
        mod_names: tuple[str, ...],
        client_pack: bool = False,
        pack_purpose: PackPurpose | None = None,
        pack_format: PackFormat = PackFormat.GENERIC_ZIP,
        include_kubejs_scripts: bool = True,
        include_servers_dat: bool = True,
        include_options_txt: bool = True,
    ) -> dict[str, object]:
        query: dict[str, object] = {
            "enabled_only": str(enabled_only).lower(),
            "selected_only": str(selected_only).lower(),
        }
        if excluded_only:
            query["excluded_only"] = "true"
        if client_pack:
            query["client_pack"] = "true"
        if pack_format is not PackFormat.GENERIC_ZIP:
            query["pack_format"] = pack_format.value
        if pack_purpose is not None:
            query["pack_purpose"] = pack_purpose.value
        if PackPurpose.resolve(pack_purpose, client_pack=client_pack, pack_format=pack_format) is PackPurpose.CLIENT:
            query["include_kubejs_scripts"] = str(include_kubejs_scripts).lower()
            query["include_servers_dat"] = str(include_servers_dat).lower()
            query["include_options_txt"] = str(include_options_txt).lower()
        if mod_names:
            query["mod_name"] = list[str](mod_names)
        return query

    def _remote_portal_redirect(self, request: Request) -> RedirectResponse | None:
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
            return None
        if request.method not in {"GET", "HEAD"}:
            return None

        is_portal = config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL
        if is_portal and not request.url.path.startswith(self._LOCAL_ALIASES):
            return None
        target_node_name = self._portal_default_node_name() if is_portal else config.MOD_WEB_SERVER.node_name
        if target_node_name is None:
            return None
        target_path = self._remote_portal_path(request.url.path, target_node_name=target_node_name)
        if target_path is None:
            return None
        base_url = ""
        if not is_portal:
            portal_url = self._portal_base_url()
            if portal_url is None:
                log.warning("Remote mod web redirect skipped because the portal URL is unknown.")
                return None
            base_url = portal_url.rstrip("/")
        query = request.url.query
        if query and not is_portal and request.url.path.rstrip("/") in self._SIGN_IN_RETURN_PATHS:
            query = self._remote_sign_in_query(query, target_node_name=target_node_name)
        suffix = ("&" if "?" in target_path else "?") + query if query else ""
        return RedirectResponse(f"{base_url}{target_path}{suffix}", status_code=302)

    def _remote_sign_in_query(self, query: str, *, target_node_name: str) -> str:
        """Map decoded local aliases while preserving escapes in unchanged paths."""
        parameters: list[tuple[str, str]] = []
        for key, value in parse_qsl(query, keep_blank_values=True):
            if key == "next_path":
                destination = urlsplit(safe_next_path(value))
                decoded_path = unquote(destination.path)
                target = self._remote_portal_path(decoded_path, target_node_name=target_node_name)
                if target is not None and target != decoded_path:
                    destination = destination._replace(path=target)
                value = urlunsplit(destination)
            parameters.append((key, value))
        return urlencode(parameters)

    def _remote_portal_path(self, path: str, *, target_node_name: str) -> str | None:
        if path.startswith("/api/node"):
            return None
        is_portal_profile: bool = config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL
        if path.startswith(self._NODE_SCOPED_PATH_PREFIX):
            if is_portal_profile:
                return None
            return path
        if path.startswith(self._PORTAL_OWNED_PATH_PREFIXES):
            if is_portal_profile:
                return None
            return path

        node_path: str = mod_web_node_path(target_node_name)
        if path in {"", "/", "/mod-web", "/mod-web/"}:
            if is_portal_profile:
                return None
            return "/"

        chat_app_name: str | None = self._app_name_from_alias(path, self._CHAT_ALIASES)
        if chat_app_name is not None:
            return f"{node_path}/chat/{quote(chat_app_name, safe='')}"

        app_name: str | None = self._app_name_from_alias(path, self._APP_ALIASES)
        if app_name is not None:
            return f"{node_path}/mods/{quote(app_name, safe='')}"

        if is_portal_profile and path.startswith("/mod-web"):
            return None
        if (
            path.startswith("/mod-web")
            or path.startswith("/apps/")
            or path.startswith("/app/")
            or path.startswith("/mods/")
        ):
            return node_path
        return None

    @staticmethod
    def _app_name_from_alias(path: str, prefixes: tuple[str, ...]) -> str | None:
        for prefix in prefixes:
            if path.startswith(prefix):
                return path[len(prefix):].strip("/") or None
        return None

    def _portal_base_url(self) -> str | None:
        for snapshot in self._known_bot_snapshots():
            if snapshot.profile.bot_profile is not config.BotProfileName.PORTAL:
                continue
            portal_mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if portal_mod_web is not None:
                return portal_mod_web.public_base_url

        for snapshot in self._known_bot_snapshots():
            if snapshot.profile.bot_profile is not config.BotProfileName.YUKI:
                continue
            yuki_mod_web: BotMetadataModWeb | None = snapshot.features.mod_web
            if yuki_mod_web is not None:
                return yuki_mod_web.public_base_url

        endpoint: AuthorityEndpoint | None = config.DATA_AUTHORITY_ENDPOINT
        if endpoint is not None:
            return urlunsplit((endpoint.scheme, f"{endpoint.host}:{endpoint.port}", "", "", ""))
        return None

    @staticmethod
    def _snapshot_cache_fresh(cache: _KnownBotSnapshotCache, *, local_path: Path, authority_path: Path) -> bool:
        if time.monotonic() - cache.captured_at_seconds >= _KNOWN_BOT_SNAPSHOT_CACHE_TTL_SECONDS:
            return False
        if cache.loader_id != id(config.load_bot_configuration):
            return False
        if cache.authority_path_resolver_id != id(authority_service.authority_cache_path):
            return False
        if cache.local_signature != _PathCacheSignature.from_path(local_path):
            return False
        return cache.authority_signature == _PathCacheSignature.from_path(authority_path)

    @classmethod
    def _known_bot_snapshots(cls) -> tuple[config.BotMetadataSnapshot, ...]:
        local_path = Path("configuration.json")
        authority_path: Path = authority_service.authority_cache_path(AuthorityResource.BOTS)
        cached = cls._known_bot_snapshot_cache
        if cached is not None and cls._snapshot_cache_fresh(
            cached,
            local_path=local_path,
            authority_path=authority_path,
        ):
            return cached.snapshots

        snapshots: list[config.BotMetadataSnapshot] = []
        try:
            snapshots.extend(config.load_bot_configuration(local_path).known_bots.values())
        except Exception as xcp:
            log.warning("Mod web failed to load local bot registry: %s", xcp)

        if authority_path.exists():
            try:
                raw_cache: dict[str, object] = read_json_object(authority_path)
                snapshots.extend(
                    config.BotMetadataSnapshot.model_validate(snapshot)
                    for snapshot in raw_cache.values()
                    if isinstance(snapshot, dict)
                )
            except Exception as xcp:
                log.warning("Mod web failed to load cached bot registry: %s", xcp)

        unique: dict[str, config.BotMetadataSnapshot] = {}
        for snapshot in snapshots:
            unique[snapshot.profile.id] = snapshot
        resolved = tuple[BotMetadataSnapshot, ...](unique.values())
        cls._known_bot_snapshot_cache = _KnownBotSnapshotCache(
            captured_at_seconds=time.monotonic(),
            local_signature=_PathCacheSignature.from_path(local_path),
            authority_signature=_PathCacheSignature.from_path(authority_path),
            loader_id=id(config.load_bot_configuration),
            authority_path_resolver_id=id(authority_service.authority_cache_path),
            snapshots=resolved,
        )
        return resolved
