"""Present shared node snapshots and Portal latency readings to the dashboard."""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import HTTPException, Request

from _async_utils import run_blocking
from _security import Power_Level
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry, NodeAppTransitionState
from node_api.route_contracts import high_node_latency
from node_api.service import NodeApiService, PortalNodeLatencyProbe
from web_api.workspace_shell import WorkspaceSection
from web_api.home_models import (
    HOME_HEARTBEAT_SECONDS,
    HomeApp,
    HomeAppState,
    HomeAvailability,
    HomeCapability,
    HomeConfiguration,
    HomeMetrics,
    HomeNode,
    HomePoints,
    HomeSnapshot,
    HomeUsage,
)

from .constants import (
    _APP_SECTION_QUERY_PARAM,
    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    _HOME_NODE_LATENCY_TIMEOUT_SECONDS,
    _PORTAL_HEALTH_PATH,
    _SAME_ORIGIN_NODE_PROXY_BASE,
    log,
)
from .home import ModWebHomeMixin
from .remote_node_monitor import RemoteNodeMonitorSnapshot
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .utils import _app_display_name, _format_uptime_seconds
from .workspace import workspace_tabs

HOME_UPDATE_INTERVAL_SECONDS = 0.25
_FEATURE_ORDER = {WorkspaceSection.CHAT: 0}
_API_SECTIONS = (WorkspaceSection.MODS, WorkspaceSection.CONFIGS, WorkspaceSection.SAVES, WorkspaceSection.SETTINGS)


@dataclass(frozen=True, slots=True)
class _NodeHeader:
    """Refresh registry and Discord metadata together, independently of system samples."""

    link: ModWebNodeLink
    avatar_href: str | None
    color_hex: str | None


@dataclass(frozen=True, slots=True)
class _AppViews:
    """One viewer's latest cards for a node, reusable across system-only updates."""

    entries: tuple[NodeAppEntry, ...]
    level: Power_Level
    apps: tuple[HomeApp, ...]


def _current_latencies(
    probes: Mapping[str, PortalNodeLatencyProbe], online: Mapping[str, int | None]
) -> dict[str, PortalNodeLatencyProbe]:
    """Discard shared probe results captured before the node's last disconnect."""
    current: dict[str, PortalNodeLatencyProbe] = {}
    for name, offline_at in online.items():
        probe = probes.get(name)
        if probe is None or probe.latency_ms is None:
            continue
        captured = probe.captured_at_epoch_ms
        if offline_at is None or (captured is not None and captured > offline_at):
            current[name] = probe
    return current


def _same_latencies(
    previous: Mapping[str, PortalNodeLatencyProbe],
    current: Mapping[str, PortalNodeLatencyProbe],
) -> bool:
    """Only publish changes to displayed fields."""
    return previous.keys() == current.keys() and all(
        reading.latency_ms == previous[name].latency_ms
        and reading.discord_latency_ms == previous[name].discord_latency_ms
        and reading.discord_service_state == previous[name].discord_service_state
        and reading.high_latency_since_epoch_ms
        == previous[name].high_latency_since_epoch_ms
        for name, reading in current.items()
    )


class DashboardProbes:
    """Watch the shared Portal probe batch without delaying the first render or telemetry."""

    def __init__(self, api: NodeApiService, changed: asyncio.Event) -> None:
        self._api = api
        self._changed = changed
        self._task: asyncio.Task[None] | None = None
        self._online: dict[str, int | None] = {}
        self.readings: dict[str, PortalNodeLatencyProbe] = {}

    async def _poll(self) -> None:
        while True:
            try:
                batch = await self._api.portal_node_latency_probes_async()
            except OSError, RuntimeError, ValueError:
                log.exception("Dashboard latency readings unavailable")
                batch = {}
            readings = _current_latencies(batch, self._online)
            if not _same_latencies(self.readings, readings):
                self._changed.set()
            self.readings = readings
            await asyncio.sleep(_HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS)

    async def watch(self, online: dict[str, int | None]) -> None:
        if self._task is not None and self._task.done():
            self._task.result()
        if self._online == online:
            return
        # A disconnect and recovery can be coalesced into one update.
        retained = _current_latencies(self.readings, online)
        await self.close()
        self._online = online
        self.readings = retained
        if online:
            self._task = asyncio.create_task(self._poll())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        self._online = {}
        self.readings = {}


def _same_view(previous: HomeSnapshot, current: HomeSnapshot) -> bool:
    """Usage has its own event. Live timestamps alone never require resending cards."""
    if len(previous.nodes) != len(current.nodes):
        return False
    for old, new in zip(previous.nodes, current.nodes, strict=True):
        if (
            new.availability is HomeAvailability.ONLINE
            and old.updated_at != new.updated_at
        ):
            new = new.model_copy(update={"updated_at": old.updated_at})
        if old != new:
            return False
    return True


def _app_state(entry: NodeAppEntry) -> HomeAppState:
    if entry.transition_state is NodeAppTransitionState.STARTING:
        return "starting"
    if entry.transition_state is NodeAppTransitionState.STOPPING:
        return "stopping"
    if entry.running:
        return "running"
    if not entry.enabled:
        return "disabled"
    return "crashed" if entry.runtime_fault is not None else "stopped"


def _points(available: int | None, capacity: int | None) -> HomePoints | None:
    if available is None or capacity is None or capacity <= 0:
        return None
    return HomePoints(available=available, capacity=capacity)


def _uptime(seconds: int | None) -> str | None:
    return _format_uptime_seconds(seconds) if seconds is not None else None


class ModWebHomeFrontendMixin(ModWebServiceSupport):
    def authorize_home(self, request: Request) -> ModWebUser:
        return self._require_http_user(
            request=request, required_level=Power_Level.visitor
        )

    def _home_app_view(
        self, entry: NodeAppEntry, *, level: Power_Level, node_name: str, api: bool
    ) -> HomeApp:
        href = self._app_list_view_url(
            self.node_app_path(node_name, entry.name), show_api_actions=api
        )
        tabs = workspace_tabs(entry, level)
        api_links: tuple[HomeCapability, ...] = ()
        if api:
            root = f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{quote(node_name, safe='')}/apps/{quote(entry.name, safe='')}"
            labels = {tab.id: tab.label for tab in tabs}
            api_links = tuple(
                HomeCapability(id=labels[section], label=labels[section], href=f"{root}/{section}")
                for section in _API_SECTIONS
                if section in labels
            )

        def popout(section: WorkspaceSection) -> str | None:
            if section is WorkspaceSection.CHAT:
                return self._app_list_view_url(self.node_app_chat_path(node_name, entry.name), show_api_actions=api)
            if section is WorkspaceSection.MAP:
                return self._request_url_with_query_values(href, param_name="popout", values=(section,))
            return None

        capabilities = tuple(
            HomeCapability(
                id=tab.id,
                label=tab.label,
                href=self._request_url_with_query_values(
                    href, param_name=_APP_SECTION_QUERY_PARAM, values=(tab.id,)
                ),
                popout_href=popout(tab.id),
                feature_order=_FEATURE_ORDER.get(tab.id),
            )
            for tab in tabs
        )
        state = _app_state(entry)
        fault = entry.runtime_fault
        player_label = ModWebHomeMixin._player_count_snapshot_text(
            player_count=entry.player_count, player_capacity=entry.player_capacity
        )
        if player_label is None and entry.player_count is not None:
            player_label = str(entry.player_count)
        return HomeApp(
            update=entry.update_progress,
            name=entry.name,
            title=entry.friendly,
            href=href,
            color=self._resolved_app_color_hex(
                app_name=entry.name, scope=entry.scope, color_hex=entry.color_hex
            ),
            state=state,
            state_label=fault.status_label
            if state == "crashed" and fault is not None
            else state.title(),
            fault=None
            if fault is None
            else "\n".join(part for part in (fault.summary, fault.remediation) if part),
            scope=entry.scope,
            scope_label=_app_display_name(entry.scope, entry.install_profile)
            if entry.scope
            else None,
            install_profile=entry.install_profile,
            player_count=entry.player_count,
            player_capacity=entry.player_capacity,
            player_label=player_label,
            players=entry.connected_player_names,
            capabilities=capabilities,
            api_links=api_links,
        )

    def _home_nodes(self) -> tuple[tuple[_NodeHeader, ...], HomeNode | None]:
        headers: list[_NodeHeader] = []
        portal = None
        for link in self._node_links():
            if self._node_is_portal(link):
                # The browser can probe its own origin without a self-subscription.
                portal = HomeNode(
                    name=link.node_name,
                    label=link.label,
                    href=link.url,
                    probe_url=_PORTAL_HEALTH_PATH,
                    is_portal=True,
                    availability=HomeAvailability.ONLINE,
                    apps=(),
                )
            else:
                headers.append(
                    _NodeHeader(
                        link,
                        self._node_bot_avatar_uri(node_name=link.node_name),
                        self._node_role_color_hex(node_name=link.node_name),
                    )
                )
        return tuple(headers), portal

    def _home_snapshot(
        self,
        user: ModWebUser,
        *,
        api: bool,
        states: tuple[tuple[_NodeHeader, RemoteNodeMonitorSnapshot], ...],
        portal: HomeNode | None,
        latencies: Mapping[str, PortalNodeLatencyProbe],
        cards: dict[str, _AppViews],
    ) -> HomeSnapshot:
        nodes: list[HomeNode] = []
        usage: dict[str, HomeMetrics] = {}
        level = self._user_level(user)
        for header, snapshot in states:
            node = header.link
            summary = snapshot.system_summary
            if summary is not None:
                usage[node.node_name] = HomeMetrics(
                    cpu_percent=summary.cpu_percent,
                    ram_percent=summary.ram_percent,
                    storage_percent=summary.storage_percent,
                )
            online = snapshot.availability is HomeAvailability.ONLINE
            probe = latencies.get(node.node_name) if online else None
            latency = probe.latency_ms if probe else None
            since = probe.high_latency_since_epoch_ms if probe else None
            live_summary = summary if online else None
            entries = snapshot.app_entries or ()
            views = cards.get(node.node_name)
            if views is None or views.entries is not entries or views.level != level:
                views = _AppViews(
                    entries,
                    level,
                    tuple(
                        self._home_app_view(
                            entry, level=level, node_name=node.node_name, api=api
                        )
                        for entry in entries
                    ),
                )
                cards[node.node_name] = views
            nodes.append(
                HomeNode(
                    name=node.node_name,
                    label=node.label,
                    href=node.url,
                    avatar_href=header.avatar_href,
                    color_hex=header.color_hex,
                    availability=snapshot.availability,
                    updated_at=snapshot.updated_at,
                    probe_url=node.latency_probe_url,
                    latency_ms=latency,
                    discord_latency_ms=probe.discord_latency_ms if probe else None,
                    high_latency=high_node_latency(latency),
                    degraded_since=datetime.fromtimestamp(since / 1000, UTC)
                    if since is not None
                    else None,
                    system_uptime=_uptime(live_summary.uptime_seconds)
                    if live_summary
                    else None,
                    bot_uptime=_uptime(live_summary.bot_uptime_seconds)
                    if live_summary
                    else None,
                    cpu_points=None
                    if summary is None
                    else _points(
                        summary.cpu_points_available, summary.cpu_points_capacity
                    ),
                    ram_points=None
                    if summary is None
                    else _points(
                        summary.ram_points_available, summary.ram_points_capacity
                    ),
                    apps=views.apps,
                )
            )
        if portal is not None:
            nodes.append(portal)
        return HomeSnapshot(nodes=tuple(nodes), usage=HomeUsage(usage))

    def _home_states(
        self, headers: tuple[_NodeHeader, ...]
    ) -> tuple[tuple[_NodeHeader, RemoteNodeMonitorSnapshot], ...]:
        # Monitors must start on the server loop. Registry and presentation work can block.
        return tuple(
            (header, self._remote_node_monitor_snapshot(node=header.link))
            for header in headers
        )

    async def home_configuration(self, request: Request) -> HomeConfiguration:
        user = await run_blocking(self.authorize_home, request)
        headers, portal = await run_blocking(self._home_nodes)
        states = self._home_states(headers)
        identity, snapshot = await asyncio.gather(
            run_blocking(self.browser_identity_for, user),
            run_blocking(
                self._home_snapshot,
                user,
                api=self._app_list_api_actions_enabled(request),
                states=states,
                portal=portal,
                latencies={},
                cards={},
            ),
        )
        return HomeConfiguration(
            identity=identity,
            snapshot=snapshot,
            probe_interval_ms=round(_HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS * 1000),
            probe_timeout_ms=round(_HOME_NODE_LATENCY_TIMEOUT_SECONDS * 1000),
        )

    async def home_events(self, request: Request) -> AsyncGenerator[str]:
        """Coalesce monitor changes and recheck access before publishing each update."""
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        api = self._app_list_api_actions_enabled(request)
        nodes: tuple[ModWebNodeLink, ...] = ()
        headers: tuple[_NodeHeader, ...] = ()
        portal: HomeNode | None = None
        cards: dict[str, _AppViews] = {}
        probes = DashboardProbes(self._node_api, changed)
        next_refresh = 0.0
        previous: HomeSnapshot | None = None
        subscriptions = ExitStack()

        def updated(_: RemoteNodeMonitorSnapshot) -> None:
            loop.call_soon_threadsafe(changed.set)

        try:
            while True:
                if previous is not None:
                    try:
                        async with asyncio.timeout_at(next_refresh):
                            await changed.wait()
                        await asyncio.sleep(HOME_UPDATE_INTERVAL_SECONDS)
                    except TimeoutError:
                        pass
                try:
                    user = await run_blocking(self.authorize_home, request)
                except HTTPException as error:
                    if error.status_code not in {401, 403}:
                        raise
                    yield f"event: {'signed-out' if error.status_code == 401 else 'forbidden'}\ndata: {{}}\n\n"
                    return

                now = loop.time()
                heartbeat = now >= next_refresh
                if heartbeat:
                    next_refresh = now + HOME_HEARTBEAT_SECONDS
                    headers, portal = await run_blocking(self._home_nodes)
                    links = tuple(header.link for header in headers)
                    if links != nodes:
                        subscriptions.close()
                        cards.clear()
                        await probes.close()
                        nodes = links
                        for node in nodes:
                            subscriptions.callback(
                                self._subscribe_remote_node_monitor(
                                    node=node, on_update=updated, replay=False
                                )
                            )
                    retired = self._take_remote_node_monitors(active_nodes=nodes)
                    if retired:
                        await asyncio.gather(*(monitor.close() for monitor in retired))

                changed.clear()
                states = self._home_states(headers)
                active = {
                    header.link.node_name: state.last_offline_epoch_ms
                    for header, state in states
                    if state.availability is HomeAvailability.ONLINE
                }
                await probes.watch(active)
                snapshot = await run_blocking(
                    self._home_snapshot,
                    user,
                    api=api,
                    states=states,
                    portal=portal,
                    latencies=probes.readings,
                    cards=cards,
                )
                if previous is None or not _same_view(previous, snapshot):
                    previous = snapshot
                    yield f"event: snapshot\ndata: {snapshot.model_dump_json()}\n\n"
                elif previous.usage != snapshot.usage:
                    previous = snapshot
                    yield f"event: usage\ndata: {snapshot.usage.model_dump_json()}\n\n"
                elif heartbeat:
                    yield "event: heartbeat\ndata: {}\n\n"
        finally:
            subscriptions.close()
            await probes.close()
