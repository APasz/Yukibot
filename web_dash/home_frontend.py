"""Present shared node snapshots and Portal latency readings to the dashboard."""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass

from fastapi import HTTPException, Request

from _async_utils import run_blocking
from _security import Power_Level
from config import AppScopes
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry, NodeAppTransitionState
from web_api.home_models import (
    HOME_HEARTBEAT_SECONDS,
    HomeApp,
    HomeAppState,
    HomeAvailability,
    HomeCapability,
    HomeConfiguration,
    HomeNode,
    HomePoints,
    HomeSnapshot,
)

from .constants import (
    _APP_SECTION_QUERY_PARAM,
    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    log,
)
from .home import ModWebHomeMixin
from .remote_node_monitor import RemoteNodeMonitorSnapshot
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink

HOME_UPDATE_INTERVAL_SECONDS = 0.25
_FEATURE_ORDER = {name: index for index, name in enumerate(("mods", "chat", "map"))}


@dataclass(frozen=True, slots=True)
class _AppViews:
    """One viewer's latest cards for a node, reusable across system-only updates."""

    entries: tuple[NodeAppEntry, ...]
    level: Power_Level
    apps: tuple[HomeApp, ...]


def _same_view(previous: HomeSnapshot, current: HomeSnapshot) -> bool:
    """Live timestamps advance on system samples even when no visible data changed."""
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


class ModWebHomeFrontendMixin(ModWebServiceSupport):
    def authorize_home(self, request: Request) -> ModWebUser:
        return self._require_http_user(
            request=request, required_level=Power_Level.visitor
        )

    def _home_app_view(
        self, entry: NodeAppEntry, user: ModWebUser, *, node_name: str, api: bool
    ) -> HomeApp:
        link = self._app_link_from_entry(entry=entry, user=user, node_name=node_name)
        href = self._app_list_view_url(link.url, show_api_actions=api)
        capabilities = tuple(
            HomeCapability(
                id=badge.tab_id,
                label=badge.text,
                href=self._request_url_with_query_values(
                    href, param_name=_APP_SECTION_QUERY_PARAM, values=(badge.tab_id,)
                ),
                popout_href=(
                    self._app_list_view_url(link.chat_url, show_api_actions=api)
                    if badge.tab_id == "chat" and link.chat_url is not None
                    else None
                ),
                feature_order=_FEATURE_ORDER.get(badge.tab_id),
            )
            for badge in self._app_card_badges(link)
            if badge.tab_id is not None
        )
        state = _app_state(entry)
        fault = entry.runtime_fault
        player_label = ModWebHomeMixin._player_count_snapshot_text(
            player_count=entry.player_count, player_capacity=entry.player_capacity
        )
        if player_label is None and entry.player_count is not None:
            player_label = str(entry.player_count)
        scope_label = (
            AppScopes(entry.scope).display_name
            if entry.scope is not None and entry.scope in AppScopes
            else entry.scope
        )
        return HomeApp(
            name=entry.name,
            title=entry.friendly,
            href=href,
            color=link.color_hex,
            state=state,
            state_label=fault.status_label
            if state == "crashed" and fault is not None
            else state.title(),
            fault=None
            if fault is None
            else "\n".join(part for part in (fault.summary, fault.remediation) if part),
            scope=entry.scope,
            scope_label=scope_label,
            player_count=entry.player_count,
            player_capacity=entry.player_capacity,
            player_label=player_label,
            players=entry.connected_player_names,
            join_address=entry.join_address,
            capabilities=capabilities,
            api_links=tuple(
                HomeCapability(id=action.label, label=action.label, href=action.url)
                for action in ModWebHomeMixin._app_card_api_actions(link)
            )
            if api
            else (),
        )

    def _home_snapshot(
        self,
        user: ModWebUser,
        *,
        api: bool,
        states: tuple[tuple[ModWebNodeLink, RemoteNodeMonitorSnapshot], ...],
        latencies: Mapping[str, int | None],
        cards: dict[str, _AppViews],
    ) -> HomeSnapshot:
        nodes: list[HomeNode] = []
        level = self._user_level(user)
        for node, snapshot in states:
            summary = snapshot.system_summary
            entries = snapshot.app_entries or ()
            views = cards.get(node.node_name)
            if views is None or views.entries is not entries or views.level != level:
                views = _AppViews(
                    entries,
                    level,
                    tuple(
                        self._home_app_view(
                            entry, user, node_name=node.node_name, api=api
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
                    avatar_href=self._node_bot_avatar_uri(node_name=node.node_name),
                    is_portal=self._node_is_portal(node),
                    availability=snapshot.availability,
                    updated_at=snapshot.updated_at,
                    latency_ms=latencies.get(node.node_name)
                    if snapshot.availability is HomeAvailability.ONLINE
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
        return HomeSnapshot(nodes=tuple(nodes))

    def _home_states(
        self, nodes: tuple[ModWebNodeLink, ...]
    ) -> tuple[tuple[ModWebNodeLink, RemoteNodeMonitorSnapshot], ...]:
        # Monitors must start on the server loop. Registry and presentation work can block.
        return tuple(
            (node, self._remote_node_monitor_snapshot(node=node)) for node in nodes
        )

    async def home_configuration(self, request: Request) -> HomeConfiguration:
        user = await run_blocking(self.authorize_home, request)
        nodes = await run_blocking(self._node_links)
        states = self._home_states(nodes)
        identity, snapshot = await asyncio.gather(
            run_blocking(self.browser_identity_for, user),
            run_blocking(
                self._home_snapshot,
                user,
                api=self._app_list_api_actions_enabled(request),
                states=states,
                latencies={},
                cards={},
            ),
        )
        return HomeConfiguration(identity=identity, snapshot=snapshot)

    async def home_events(self, request: Request) -> AsyncGenerator[str]:
        """Coalesce monitor changes and recheck access before publishing each update."""
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        api = self._app_list_api_actions_enabled(request)
        nodes: tuple[ModWebNodeLink, ...] = ()
        cards: dict[str, _AppViews] = {}
        latencies: dict[str, int | None] = {}
        probe: asyncio.Task[None] | None = None
        next_probe = next_refresh = 0.0
        previous: HomeSnapshot | None = None
        subscriptions = ExitStack()

        def updated(_: RemoteNodeMonitorSnapshot) -> None:
            loop.call_soon_threadsafe(changed.set)

        async def refresh_latencies() -> None:
            nonlocal latencies
            try:
                readings = await self._node_api.portal_node_latencies_async()
            except OSError, RuntimeError, ValueError:
                log.exception("Dashboard latency readings unavailable")
                readings = {}
            if latencies != readings:
                latencies = readings
                changed.set()

        async def stop_probe() -> None:
            nonlocal probe
            if probe is not None:
                probe.cancel()
                await asyncio.gather(probe, return_exceptions=True)
                probe = None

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
                    links = await run_blocking(self._node_links)
                    if links != nodes:
                        subscriptions.close()
                        cards.clear()
                        await stop_probe()
                        latencies = {}
                        next_probe = 0.0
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
                states = self._home_states(nodes)
                if probe is not None and probe.done():
                    probe.result()
                    probe = None
                if (
                    probe is None
                    and now >= next_probe
                    and any(
                        state.availability is HomeAvailability.ONLINE
                        for _, state in states
                    )
                ):
                    next_probe = now + _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS
                    probe = asyncio.create_task(refresh_latencies())

                snapshot = await run_blocking(
                    self._home_snapshot,
                    user,
                    api=api,
                    states=states,
                    latencies=latencies,
                    cards=cards,
                )
                if previous is None or not _same_view(previous, snapshot):
                    previous = snapshot
                    yield f"event: snapshot\ndata: {snapshot.model_dump_json()}\n\n"
                elif heartbeat:
                    yield "event: heartbeat\ndata: {}\n\n"
        finally:
            subscriptions.close()
            await stop_probe()
