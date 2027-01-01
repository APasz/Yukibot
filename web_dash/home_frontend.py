"""Present shared node snapshots and Portal latency readings to the dashboard."""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from hashlib import sha256
from urllib.parse import quote

from fastapi import HTTPException, Request
from pydantic import TypeAdapter

from _async_utils import run_blocking
from _security import Power_Level
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.route_contracts import high_node_latency
from node_api.service import NodeApiService, PortalNodeLatencyProbe
from web_api.browser_contracts import BrowserIdentity
from web_api.home_models import (
    HOME_HEARTBEAT_SECONDS,
    DashboardConfiguration,
    HomeApp,
    HomeAvailability,
    HomeCapability,
    HomeConfiguration,
    HomeMetrics,
    HomeNode,
    HomePoints,
    HomeRevision,
    HomeSnapshot,
    HomeUsage,
)
from web_api.workspace_shell import WorkspaceSection, WorkspaceTab

from .constants import (
    _APP_SECTION_QUERY_PARAM,
    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    log,
)
from .links import mod_web_node_app_path, mod_web_node_chat_path, node_proxy_apps_path
from .remote_node_monitor import RemoteNodeMonitorSnapshot
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .utils import _app_display_name, _format_uptime_seconds
from .workspace import START_LEVEL, workspace_tabs
from .workspace_activity import player_count_text, runtime_status, start_stop_control

HOME_UPDATE_INTERVAL_SECONDS = 0.25
_HOME_LINK_CACHE_SIZE = 512
_HOME_NODES = TypeAdapter(tuple[HomeNode, ...])
_API_SECTIONS = (WorkspaceSection.MODS, WorkspaceSection.CONFIGS, WorkspaceSection.SAVES, WorkspaceSection.SETTINGS)


@dataclass(frozen=True, slots=True)
class _NodeHeader:
    """Refresh registry and Discord metadata together, independently of system samples."""

    link: ModWebNodeLink
    avatar_href: str | None
    color_hex: str | None


type _NodeStates = tuple[tuple[_NodeHeader, RemoteNodeMonitorSnapshot], ...]


@dataclass(frozen=True, slots=True)
class _AppViews:
    """One viewer's latest cards for a node, reusable across system-only updates."""

    entries: tuple[NodeAppEntry, ...]
    level: Power_Level
    blocked: tuple[str, ...]
    apps: tuple[HomeApp, ...]


def _current_latencies(
    probes: Mapping[str, PortalNodeLatencyProbe], online: Mapping[str, int | None]
) -> dict[str, PortalNodeLatencyProbe]:
    """Discard shared probe results captured before the node's last disconnect."""
    current: dict[str, PortalNodeLatencyProbe] = {}
    for name, offline_at in online.items():
        probe = probes.get(name)
        if probe and (reading := probe.current(offline_at)):
            current[name] = reading
    return current


def _same_latencies(
    previous: Mapping[str, PortalNodeLatencyProbe],
    current: Mapping[str, PortalNodeLatencyProbe],
) -> bool:
    """Wake Home and Monitoring when a reading used by either page changes."""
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
                delay = self._api.portal_latency_refresh_delay()
            except OSError, RuntimeError, ValueError:
                log.exception("Dashboard latency readings unavailable")
                batch = {}
                delay = _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS
            readings = _current_latencies(batch, self._online)
            if not _same_latencies(self.readings, readings):
                self._changed.set()
            self.readings = readings
            await asyncio.sleep(delay)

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


def _comparable_node(node: HomeNode, previous: HomeNode | None = None) -> HomeNode:
    """Ignore the sample time while online, but retain last-seen times during outages."""
    timestamp = previous.updated_at if previous else None
    if node.availability is HomeAvailability.ONLINE and node.updated_at != timestamp:
        return node.model_copy(update={"updated_at": timestamp})
    return node


def _configuration_revision(identity: BrowserIdentity) -> HomeRevision:
    """Match the current viewer and dashboard settings independently of node changes."""
    return sha256(DashboardConfiguration(identity=identity).model_dump_json().encode()).hexdigest()


def _snapshot_revision(snapshot: HomeSnapshot) -> HomeRevision:
    """The opening event always refreshes usage, so only compare the authorised node list."""
    nodes = tuple(_comparable_node(node) for node in snapshot.nodes)
    return sha256(_HOME_NODES.dump_json(nodes)).hexdigest()


def _node_changes(previous: HomeSnapshot, current: HomeSnapshot) -> tuple[HomeNode, ...] | None:
    """Return replacement headings and changed cards, or require a fresh list."""
    if len(previous.nodes) != len(current.nodes):
        return None
    changes: list[HomeNode] = []
    for old, new in zip(previous.nodes, current.nodes, strict=True):
        if old == _comparable_node(new, old):
            continue
        if (
            old.name != new.name or old.is_portal != new.is_portal
            or old.avatar_href != new.avatar_href or len(old.apps) != len(new.apps)
        ):
            return None
        apps: list[HomeApp] = []
        for before, after in zip(old.apps, new.apps, strict=True):
            if before is after:
                continue
            if before.name != after.name:
                return None
            if before != after:
                apps.append(after)
        changes.append(new.model_copy(update={"apps": tuple(apps)}))
    return tuple(changes)


def _home_event(
    previous: HomeSnapshot | None, current: HomeSnapshot, revision: HomeRevision | None,
    *, resuming: bool = False,
) -> str | None:
    """Only revision-aware clients can apply patches and resume from a full list."""
    current_revision = None
    if previous is None:
        if revision is not None:
            current_revision = _snapshot_revision(current)
        changes = () if current_revision is not None and revision == current_revision else None
    else:
        changes = _node_changes(previous, current)
    if changes is None or (changes and revision is None and not resuming):
        event_id = f"id: {current_revision or _snapshot_revision(current)}\n" if resuming else ""
        return f"{event_id}event: snapshot\ndata: {current.model_dump_json()}\n\n"
    same_usage = previous is not None and previous.usage == current.usage
    if changes:
        patch = HomeSnapshot(nodes=changes, usage=current.usage)
        # A changed avatar already forces a full snapshot.
        exclude: dict[str, bool | dict[str, set[str]]] = {"nodes": {"__all__": {"avatar_href"}}}
        if same_usage:
            exclude["usage"] = True
        payload = patch.model_dump_json(exclude=exclude)
        return f"event: patch\ndata: {payload}\n\n"
    if same_usage:
        return None
    # Even an unchanged bootstrap needs an initial event to establish liveness.
    return f"event: usage\ndata: {current.usage.model_dump_json()}\n\n"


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

    @classmethod
    @lru_cache(maxsize=_HOME_LINK_CACHE_SIZE)
    def _home_links(
        cls, node_name: str, app_name: str, api: bool, tabs: tuple[WorkspaceTab, ...]
    ) -> tuple[str, tuple[HomeCapability, ...], tuple[HomeCapability, ...]]:
        """Share immutable URLs only after resolving the viewer's permitted tabs."""
        href = cls._app_list_view_url(
            mod_web_node_app_path(node_name, app_name), show_api_actions=api
        )
        api_links: tuple[HomeCapability, ...] = ()
        if api:
            root = f"{node_proxy_apps_path(node_name)}/{quote(app_name, safe='')}"
            labels = {tab.id: tab.label for tab in tabs}
            api_links = tuple(
                HomeCapability(id=section, label=labels[section], href=f"{root}/{section}")
                for section in _API_SECTIONS
                if section in labels
            )

        def popout(section: WorkspaceSection) -> str | None:
            if section is WorkspaceSection.CHAT:
                return cls._app_list_view_url(mod_web_node_chat_path(node_name, app_name), show_api_actions=api)
            if section is WorkspaceSection.MAP:
                return cls._request_url_with_query_values(href, param_name="popout", values=(section,))
            return None

        capabilities = tuple(
            HomeCapability(
                id=tab.id,
                label=tab.label,
                href=cls._request_url_with_query_values(
                    href, param_name=_APP_SECTION_QUERY_PARAM, values=(tab.id,)
                ),
                popout_href=popout(tab.id),
                featured=tab.featured,
            )
            for tab in tabs
        )
        return href, capabilities, api_links

    def _home_app_view(
        self, entry: NodeAppEntry, *, level: Power_Level, node_name: str, api: bool, start_blocked: bool = False,
    ) -> HomeApp:
        href, capabilities, api_links = self._home_links(
            node_name, entry.name, api, workspace_tabs(entry, level)
        )
        status = runtime_status(entry)
        fault = entry.runtime_fault
        return HomeApp(
            icon=entry.icon,
            update=entry.update_progress,
            name=entry.name,
            title=entry.friendly,
            href=href,
            color=self._resolved_app_color_hex(
                app_name=entry.name, scope=entry.scope, color_hex=entry.color_hex
            ),
            state=status.state,
            state_label=status.label,
            start_stop=start_stop_control(status, start_blocked=start_blocked) if level >= START_LEVEL else None,
            fault=None
            if fault is None
            else "\n".join(part for part in (fault.summary, fault.remediation) if part),
            scope=entry.scope,
            scope_label=_app_display_name(entry.scope, entry.install_profile)
            if entry.scope
            else None,
            install_profile=entry.install_profile,
            minecraft_loader=entry.minecraft_loader,
            player_count=entry.player_count,
            player_capacity=entry.player_capacity,
            player_label=player_count_text(entry),
            players=entry.connected_player_names,
            capabilities=capabilities,
            api_links=api_links,
        )

    def _home_cards(
        self, entries: tuple[NodeAppEntry, ...], previous: _AppViews | None,
        *, level: Power_Level, node_name: str, api: bool, blocked: tuple[str, ...],
    ) -> _AppViews:
        """A node publishes its entire app list even when only one player count changes."""
        if previous is not None and previous.level != level:
            previous = None
        if previous is not None and previous.entries is entries and previous.blocked == blocked:
            return previous
        blocked_ids = set(blocked)
        admission_changes = (
            blocked_ids.symmetric_difference(previous.blocked)
            if previous is not None and previous.blocked != blocked else ()
        )
        reusable = {
            entry.name: (entry, app)
            for entry, app in zip(previous.entries, previous.apps, strict=True)
        } if previous is not None else {}
        apps: list[HomeApp] = []
        for entry in entries:
            cached = reusable.get(entry.name)
            if cached is None or (cached[0] is not entry and cached[0] != entry):
                app = self._home_app_view(
                    entry, level=level, node_name=node_name, api=api, start_blocked=entry.name in blocked_ids,
                )
            else:
                app = cached[1]
                if app.start_stop is not None and entry.name in admission_changes:
                    control = start_stop_control(runtime_status(entry), start_blocked=entry.name in blocked_ids)
                    if control != app.start_stop:
                        app = app.model_copy(update={"start_stop": control})
            apps.append(app)
        return _AppViews(entries, level, blocked, tuple(apps))

    def _home_nodes(self) -> tuple[tuple[_NodeHeader, ...], HomeNode | None]:
        headers: list[_NodeHeader] = []
        portal = None
        for link in self._node_links():
            if self._node_is_portal(link):
                monitoring = self._node_api.system_monitoring if link.is_current else None
                portal = HomeNode(
                    name=link.node_name,
                    label=link.label,
                    href=link.url,
                    probe_url=link.browser_probe_url(is_portal=True),
                    system_uptime=_uptime(monitoring.system_uptime_seconds()) if monitoring else None,
                    bot_uptime=_uptime(monitoring.process_uptime_seconds()) if monitoring else None,
                    is_portal=True,
                    availability=HomeAvailability.ONLINE,
                    apps=(),
                )
            else:
                headers.append(
                    _NodeHeader(
                        link,
                        self._node_bot_avatar_uri(node_name=link.node_name, allow_local_icon=True),
                        self._node_role_color_hex(node_name=link.node_name),
                    )
                )
        return tuple(headers), portal

    def _home_snapshot(
        self,
        user: ModWebUser,
        *,
        api: bool,
        states: _NodeStates,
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
            views = self._home_cards(
                snapshot.app_entries or (), cards.get(node.node_name),
                level=level, node_name=node.node_name, api=api,
                blocked=summary.start_blocked_app_ids if summary and level >= START_LEVEL else (),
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

    def _home_states(self, headers: tuple[_NodeHeader, ...]) -> _NodeStates:
        # Monitors must start on the server loop. Registry and presentation work can block.
        return tuple(
            (header, self._remote_node_monitor_snapshot(node=header.link))
            for header in headers
        )

    async def _initial_home_view(self, user: ModWebUser, *, api: bool) -> tuple[HomeSnapshot, HomeRevision]:
        headers, portal = await run_blocking(self._home_nodes)
        states = self._home_states(headers)

        def render() -> tuple[HomeSnapshot, HomeRevision]:
            snapshot = self._home_snapshot(
                user, api=api, states=states, portal=portal, latencies={}, cards={}
            )
            return snapshot, _snapshot_revision(snapshot)

        return await run_blocking(render)

    async def home_configuration(self, request: Request) -> HomeConfiguration:
        user = await run_blocking(self.authorize_home, request)
        identity, (snapshot, revision) = await asyncio.gather(
            run_blocking(self.browser_identity_for, user),
            self._initial_home_view(user, api=self._app_list_api_actions_enabled(request)),
        )
        return HomeConfiguration(
            identity=identity,
            snapshot=snapshot,
            snapshot_revision=revision,
            configuration_revision=_configuration_revision(identity),
        )

    async def home_events(
        self, request: Request, *, revision: HomeRevision | None = None, resume: HomeRevision | None = None
    ) -> AsyncGenerator[str]:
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

        def viewer() -> ModWebUser | None:
            user = self.authorize_home(request)
            if previous is None and resume is not None:
                if resume != _configuration_revision(self.browser_identity_for(user)):
                    return None
            return user

        def render(
            user: ModWebUser, states: _NodeStates,
            latencies: Mapping[str, PortalNodeLatencyProbe],
        ) -> tuple[HomeSnapshot, str | None]:
            snapshot = self._home_snapshot(
                user, api=api, states=states, portal=portal, latencies=latencies, cards=cards
            )
            return snapshot, _home_event(previous, snapshot, revision, resuming=resume is not None)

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
                    user = await run_blocking(viewer)
                    if user is None:
                        yield "event: reconfigure\ndata: {}\n\n"
                        return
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
                previous, event = await run_blocking(render, user, states, probes.readings)
                if event is not None:
                    yield event
                elif heartbeat:
                    yield "event: heartbeat\ndata: {}\n\n"
        finally:
            subscriptions.close()
            await probes.close()
