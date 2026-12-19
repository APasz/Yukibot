"""Portal projections of node state and authenticated operator controls."""

from __future__ import annotations

import asyncio
from calendar import Day
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import cached_property

from fastapi import HTTPException, Request
from pydantic import ValidationError

import config
from _async_utils import run_blocking
from _security import Power_Level
from discord_activity import ACTIVITY_TEXT_LIMIT
from mod_web_auth import ModWebUser
from node_api.app_state import NodeStateStreamEvent, NodeStateTopic
from node_api.route_contracts import high_node_latency
from node_api.service import PortalNodeLatencyProbe
from node_api.system import (
    NodeRestartScheduleState,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    NodeSystemHistory,
    NodeSystemLogTail,
    NodeSystemSample,
    NodeThresholds,
)
from node_auth import NodeApiScope
from restart_targets import MAX_RESTART_INTERVAL_MINUTES, MIN_RESTART_INTERVAL_MINUTES
from web_api.home_models import HOME_HEARTBEAT_SECONDS, HomeAvailability
from web_api.monitor_models import (
    CapacityEdit,
    DiscordEdit,
    DiskChoice,
    DiskEdit,
    FontEdit,
    InstallEdit,
    MonitorAction,
    MonitorConfig,
    MonitorEdit,
    MonitorEditor,
    MonitorHardware,
    MonitorLog,
    MonitorOperation,
    MonitorOperations,
    MonitorRestarts,
    MonitorSection,
    MonitorSnapshot,
    OperationDetail,
    OperationSource,
    ScheduleChange,
    ThresholdEdit,
)

from .constants import (
    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    _HOME_NODE_LATENCY_TIMEOUT_SECONDS,
    _PORTAL_HEALTH_PATH,
    log,
)
from .home_frontend import (
    HOME_UPDATE_INTERVAL_SECONDS,
    DashboardProbes,
    _points,
    _uptime,
)
from .monitor_controls import (
    _NODE_SYSTEM_LOG_TAIL_LINES,
    _RESTART_TIMEZONES,
    MonitorFieldError,
    build_app_installer_settings,
    build_node_disk_preferences,
    deployment_commit_url,
    machine_logs,
    restart_anchor_timestamp,
    scope_states,
)
from .node_transport import NodeHttpError
from .operation_stream import ModWebNodeOperationSnapshot
from .operations_ui import ModWebOperationRow, ModWebOperationsMixin
from .remote_node_monitor import RemoteNodeMonitorSnapshot
from .types import ModWebNodeLink


@dataclass(frozen=True, slots=True)
class MonitorAccess:
    user: ModWebUser
    node: ModWebNodeLink
    level: Power_Level
    portal: bool

    @property
    def operator(self) -> bool:
        return self.level >= Power_Level.sudo

    @property
    def root(self) -> bool:
        return self.level >= Power_Level.root


def _project(
    access: MonitorAccess,
    state: RemoteNodeMonitorSnapshot,
    probe: PortalNodeLatencyProbe | None = None,
) -> MonitorSnapshot:
    summary = state.system_summary
    sample = None
    hardware = None
    if summary is not None and summary.captured_at_epoch_seconds is not None:
        sample = NodeSystemSample.from_summary(summary)
    if access.operator and summary is not None:
        if state.availability is not HomeAvailability.ONLINE:
            probe = None
        hardware = MonitorHardware(
            cores=summary.cpu_per_core_percent,
            disks=summary.disks,
            ram_used_bytes=summary.ram_used_bytes,
            ram_total_bytes=summary.ram_total_bytes,
            storage_free_bytes=summary.storage_free_bytes,
            storage_total_bytes=summary.storage_total_bytes,
            system_uptime=_uptime(summary.uptime_seconds),
            bot_uptime=_uptime(summary.bot_uptime_seconds),
            cpu_points=None
            if access.portal
            else _points(summary.cpu_points_available, summary.cpu_points_capacity),
            ram_points=None
            if access.portal
            else _points(summary.ram_points_available, summary.ram_points_capacity),
            blocked=() if access.portal else summary.start_blocked_app_ids,
            scopes=scope_states(state.app_entries or ()),
            portal_latency_ms=probe.latency_ms if probe else None,
            discord_latency_ms=probe.discord_latency_ms if probe else None,
            discord_state=probe.discord_service_state if probe else None,
            high_latency=high_node_latency(probe.latency_ms if probe else None),
            thresholds=summary.thresholds,
        )
    return MonitorSnapshot(
        availability=state.availability,
        sample=sample,
        hardware=hardware,
        version=summary.deployment_version if summary else None,
        revision=summary.deployment_revision if summary else None,
        commit_url=deployment_commit_url(summary) if summary else None,
        deployed_at=summary.deployed_at_epoch_seconds if summary else None,
    )


def _operation(row: ModWebOperationRow) -> MonitorOperation:
    view = row.operation
    record = view.record
    return MonitorOperation(
        node=row.node.node_name,
        operation_id=record.operation_id,
        kind=view.kind_label,
        app=record.app_name,
        subject=row.subject_label,
        state=record.state,
        active=record.state.active,
        summary=record.summary,
        phase=record.phase,
        percent=record.progress_percent,
        created=record.created_at_unix_ms,
        started=record.started_at_unix_ms,
        finished=record.finished_at_unix_ms,
        revision=record.detail_revision,
        cancellable=view.cancellable
        and not row.stale
        and view.cancellation_scope is not None,
    )


class ModWebMonitoringMixin(ModWebOperationsMixin):
    def monitor_access(
        self, request: Request, node_name: str, *, operator: bool = False
    ) -> MonitorAccess:
        user = self._require_http_user(
            request=request,
            required_level=Power_Level.sudo if operator else Power_Level.visitor,
        )
        node = self._remote_node_link(node_name)
        return MonitorAccess(
            user, node, self._user_level(user), self._node_is_portal(node)
        )

    def _availability(self, node: ModWebNodeLink) -> HomeAvailability:
        if node.is_current:
            return HomeAvailability.ONLINE
        return self._remote_node_monitor_snapshot(node=node).availability

    @asynccontextmanager
    async def monitor_request(
        self, request: Request, node_name: str, *, operator: bool = True
    ) -> AsyncGenerator[MonitorAccess]:
        access = await run_blocking(
            self.monitor_access, request, node_name, operator=operator
        )
        if (
            request.method != "GET"
            and self._availability(access.node) is not HomeAvailability.ONLINE
        ):
            raise HTTPException(
                503, "Wait for the node to reconnect before making changes."
            )
        try:
            yield access
        except NodeHttpError as error:
            raise HTTPException(
                error.status_code if error.status_code != 401 else 502, error.detail
            ) from error
        except MonitorFieldError as error:
            raise HTTPException(
                422, [{"loc": [error.field], "msg": str(error)}]
            ) from error
        except ValidationError as error:
            raise HTTPException(
                422,
                [
                    {"loc": issue["loc"], "msg": issue["msg"]}
                    for issue in error.errors(
                        include_input=False, include_context=False
                    )
                ],
            ) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except (OSError, RuntimeError) as error:
            log.warning("Monitor request failed for %s: %s", node_name, error)
            raise HTTPException(
                503, "Node request failed. Check the connection and try again."
            ) from error

    async def _monitor_state(self, node: ModWebNodeLink) -> RemoteNodeMonitorSnapshot:
        if not node.is_current:
            return self._remote_node_monitor_snapshot(node=node)
        summary = await run_blocking(self._node_api.system_monitoring.build_summary)
        return RemoteNodeMonitorSnapshot(
            node=node, availability=HomeAvailability.ONLINE, system_summary=summary
        )

    async def monitor_config(self, request: Request, node_name: str) -> MonitorConfig:
        access = await run_blocking(self.monitor_access, request, node_name)
        node = access.node
        state = await self._monitor_state(node)

        def configuration() -> MonitorConfig:
            settings = self._backend.user_settings_for(user_id=access.user.discord_id)
            return MonitorConfig(
                identity=self.browser_identity_for(access.user, settings=settings),
                use_24_hour_time=settings.web_chat.use_24_hour_time,
                name=node.node_name,
                label=node.label,
                avatar=self._node_bot_avatar_uri(node_name=node.node_name),
                color=self._node_role_color_hex(node_name=node.node_name),
                portal=access.portal,
                operator=access.operator,
                root=access.root,
                snapshot=_project(access, state),
                heartbeat_seconds=HOME_HEARTBEAT_SECONDS,
                default_thresholds=NodeThresholds.defaults(),
                activity_text_limit=ACTIVITY_TEXT_LIMIT,
                probe_url=_PORTAL_HEALTH_PATH
                if node.is_current
                else node.latency_probe_url,
                probe_interval_ms=round(
                    _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS * 1000
                ),
                probe_timeout_ms=round(_HOME_NODE_LATENCY_TIMEOUT_SECONDS * 1000),
            )

        return await run_blocking(configuration)

    async def monitor_history(self, access: MonitorAccess) -> NodeSystemHistory:
        if access.node.is_current:
            return self._node_api.system_monitoring.build_history()
        return await self._remote_node_system_history_async(access.node, access.user)

    async def monitor_events(
        self, request: Request, access: MonitorAccess, *, operations: bool
    ) -> AsyncGenerator[str]:
        """Coalesce changes without queueing samples for slow or disconnected browsers."""
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        node = access.node
        snapshots: dict[str, ModWebNodeOperationSnapshot] = {}
        previous: MonitorOperations | MonitorSnapshot | None = None
        next_heartbeat = 0.0
        probes = DashboardProbes(self._node_api, changed)
        availability: dict[str, HomeAvailability] = {}
        sources = self._operation_source_nodes(
            node=node,
            all_nodes=await run_blocking(self._node_links)
            if operations and access.portal
            else (),
            portal=operations and access.portal,
        )

        def update(event: RemoteNodeMonitorSnapshot | NodeStateStreamEvent) -> None:
            if operations and isinstance(event, RemoteNodeMonitorSnapshot):
                # A telemetry tick alone cannot change operation rows.
                if event.availability == availability.get(
                    event.node.node_name.casefold()
                ):
                    return
            loop.call_soon_threadsafe(changed.set)

        def operation_snapshot(snapshot: ModWebNodeOperationSnapshot) -> None:
            def apply() -> None:
                snapshots[snapshot.node_name.casefold()] = snapshot
                changed.set()

            loop.call_soon_threadsafe(apply)

        def recheck() -> None:
            user = self._require_http_user(
                request=request,
                required_level=Power_Level.sudo if operations else Power_Level.visitor,
            )
            if (
                user.discord_id != access.user.discord_id
                or self._user_level(user) != access.level
            ):
                raise HTTPException(403, "Access changed.")

        async with AsyncExitStack() as subscriptions:
            subscriptions.push_async_callback(probes.close)
            for source in sources:
                if operations:
                    subscriptions.callback(
                        self._create_remote_operation_subscription(
                            node=source, user=access.user, on_update=operation_snapshot
                        )
                    )
                if not source.is_current:
                    subscriptions.callback(
                        self._subscribe_remote_node_monitor(
                            node=source, on_update=update, replay=False
                        )
                    )
                elif not operations:
                    subscriptions.callback(
                        self._node_api.subscribe_local_node_state(
                            update, topics=frozenset({NodeStateTopic.SYSTEM})
                        )
                    )
            while True:
                if previous is not None:
                    try:
                        async with asyncio.timeout_at(next_heartbeat):
                            await changed.wait()
                        await asyncio.sleep(HOME_UPDATE_INTERVAL_SECONDS)
                    except TimeoutError:
                        pass
                changed_since_last = changed.is_set()
                changed.clear()
                now = loop.time()
                heartbeat = now >= next_heartbeat
                if heartbeat:
                    next_heartbeat = now + HOME_HEARTBEAT_SECONDS
                current: MonitorSnapshot | MonitorOperations
                if operations:
                    if previous is not None and not changed_since_last:
                        current = previous
                    else:
                        availability = {
                            source.node_name.casefold(): self._availability(source)
                            for source in sources
                        }
                        current = self._operation_snapshot(
                            sources, snapshots, availability
                        )
                else:
                    state = await self._monitor_state(node)
                    if access.operator and not node.is_current:
                        await probes.watch(
                            {node.node_name: state.last_offline_epoch_ms}
                            if state.availability is HomeAvailability.ONLINE
                            else {}
                        )
                    current = _project(
                        access, state, probes.readings.get(node.node_name)
                    )
                updated = current is not previous and current != previous
                if not updated and not heartbeat:
                    continue
                try:
                    await run_blocking(recheck)
                except HTTPException as error:
                    if error.status_code not in (401, 403):
                        raise
                    yield f"event: {'signed-out' if error.status_code == 401 else 'forbidden'}\ndata: {{}}\n\n"
                    return
                if heartbeat:
                    links = await run_blocking(self._node_links)
                    if node not in links or (
                        operations and access.portal and links != sources
                    ):
                        return
                if updated:
                    previous = current
                    yield f"event: snapshot\ndata: {current.model_dump_json()}\n\n"
                else:
                    yield "event: heartbeat\ndata: {}\n\n"

    def _operation_snapshot(
        self,
        sources: tuple[ModWebNodeLink, ...],
        snapshots: dict[str, ModWebNodeOperationSnapshot],
        availability: dict[str, HomeAvailability],
    ) -> MonitorOperations:
        nodes = tuple(
            OperationSource(
                name=source.node_name,
                label=source.label,
                availability=availability[source.node_name.casefold()],
                received=source.node_name.casefold() in snapshots,
            )
            for source in sources
        )
        rows = self._operation_rows(
            nodes=sources,
            snapshots_by_node=snapshots,
            availability_by_node=availability,
        )
        return MonitorOperations(sources=nodes, rows=tuple(map(_operation, rows)))

    async def monitor_detail(
        self, access: MonitorAccess, operation_id: str, *, cancel: bool = False
    ) -> OperationDetail:
        if operation_id in {".", ".."}:
            raise HTTPException(404, "Unknown operation.")
        node = access.node
        view = await self._operation_detail_from_operations_ui(
            node=node,
            operation_id=operation_id,
            user=access.user,
        )
        if cancel:
            if not view.cancellable:
                raise HTTPException(409, "This operation is no longer cancellable.")
            view = await self._cancel_operation_from_operations_ui(
                node=node, operation=view, user=access.user
            )
        record = view.record
        return OperationDetail(
            operation=_operation(
                ModWebOperationRow(node, view, self._availability(node))
            ),
            detail=record.detail,
            lines=record.log_lines,
            requested_by=str(record.requested_by_user_id)
            if record.requested_by_user_id
            else None,
            result=record.result_reference,
        )

    @cached_property
    def _pending_capabilities(
        self,
    ) -> dict[MonitorAccess, asyncio.Future[NodeSystemCapabilities]]:
        return {}

    async def monitor_capabilities(
        self, access: MonitorAccess
    ) -> NodeSystemCapabilities:
        """Share concurrent editor checks only for the same node, viewer and role."""
        pending = self._pending_capabilities.get(access)
        if pending is None:
            pending = asyncio.ensure_future(
                self._remote_node_system_capabilities_async(access.node, access.user)
            )
            self._pending_capabilities[access] = pending
            pending.add_done_callback(lambda _: self._pending_capabilities.pop(access))
        return await asyncio.shield(pending)

    async def monitor_restarts(self, access: MonitorAccess) -> MonitorRestarts:
        state, schedules = await asyncio.gather(
            self._remote_restart_state_async(access.node, access.user),
            self._remote_restart_schedules_async(access.node, access.user),
        )
        return MonitorRestarts(
            state=state,
            schedules=schedules.schedules,
            timezones=dict(_RESTART_TIMEZONES),
            min_minutes=MIN_RESTART_INTERVAL_MINUTES,
            max_minutes=MAX_RESTART_INTERVAL_MINUTES,
        )

    async def monitor_action(
        self, access: MonitorAccess, payload: MonitorAction
    ) -> NodeSystemActionResult:
        caps = await self.monitor_capabilities(access)
        if (
            not caps.supports(payload.action)
            or (payload.silent and not caps.supports_silent_restart)
            or (
                payload.auto_restart_running_apps and not caps.supports_app_auto_restart
            )
        ):
            raise HTTPException(422, "Unsupported restart action or options.")
        return await self._remote_node_system_action_async(
            access.node,
            payload.action,
            payload.auto_restart_running_apps,
            payload.silent,
            access.user,
        )

    async def monitor_schedule(
        self, access: MonitorAccess, payload: ScheduleChange
    ) -> NodeRestartScheduleState:
        if payload.action == "skip":
            return await self._remote_skip_restart_schedule_async(
                access.node, payload.target, access.user
            )
        plan = payload.plan
        anchor = (
            restart_anchor_timestamp(Day(plan.weekday), plan.time, plan.timezone)
            if plan
            else None
        )
        return await self._remote_update_restart_schedule_async(
            access.node,
            payload.target,
            plan.interval_minutes if plan else None,
            anchor,
            access.user,
        )

    async def monitor_logs(self, access: MonitorAccess) -> tuple[MonitorLog, ...]:
        catalog = await self._remote_node_system_log_catalog_async(
            access.node, access.user
        )
        return machine_logs(catalog.entries)

    async def monitor_log(self, access: MonitorAccess, path: str) -> NodeSystemLogTail:
        if not any(item.path == path for item in await self.monitor_logs(access)):
            raise HTTPException(404, "Unknown machine log.")
        return await self._remote_node_system_log_tail_async(
            access.node, path, max_lines=_NODE_SYSTEM_LOG_TAIL_LINES, user=access.user
        )

    async def monitor_editor(
        self,
        access: MonitorAccess,
        section: MonitorSection,
        payload: MonitorEdit | None = None,
    ) -> MonitorEditor:
        """Read or save one independent section using the node's canonical configuration types."""
        node, user = access.node, access.user
        name = node.node_name
        if section not in {"discord", "fonts"} and not access.root:
            raise HTTPException(403, "Root access is required.")
        if section == "thresholds":
            if isinstance(payload, ThresholdEdit):
                result = await self._remote_json_async(
                    node=node,
                    app_name=None,
                    path="/system/thresholds",
                    user=user,
                    scopes=(NodeApiScope.NODE_MANAGE,),
                    method="POST",
                    json_payload=payload.values.model_dump(),
                )
                values = NodeThresholds.model_validate(result)
            else:
                values = (
                    await self._remote_node_system_summary_async(node, user)
                ).thresholds
                if values is None:
                    raise HTTPException(
                        409, "This node does not expose warning thresholds."
                    )
            return MonitorEditor(draft=ThresholdEdit(section=section, values=values))

        caps = await self.monitor_capabilities(access)
        supported = {
            "capacity": caps.supports_node_capacity,
            "fonts": caps.supports_node_font_sources,
            "installs": caps.supports_app_installer_settings,
            "disks": caps.supports_node_disk_settings,
            "discord": caps.supports_discord_settings,
        }
        if not supported[section]:
            raise HTTPException(409, "This node does not support this setting.")
        match section:
            case "capacity":
                if isinstance(payload, CapacityEdit):
                    capacity = config.NodeCapacityProfile.model_validate(
                        payload.model_dump(exclude={"section"})
                    )
                    capacity = (
                        await self._update_node_capacity(
                            node_name=name, user=user, capacity=capacity
                        )
                    ).capacity
                else:
                    capacity = await self._node_capacity(node_name=name, user=user)
                return MonitorEditor(
                    draft=CapacityEdit.model_validate(
                        {"section": section, **capacity.model_dump()}
                    )
                )
            case "fonts":
                if isinstance(payload, FontEdit):
                    fonts = config.NodeFontSourceSettings.model_validate(
                        {"google_font_urls": payload.urls}
                    )
                    fonts = (
                        await self._update_node_font_sources(
                            node_name=name, user=user, settings=fonts
                        )
                    ).settings
                else:
                    fonts = await self._node_font_sources(node_name=name, user=user)
                return MonitorEditor(
                    draft=FontEdit(
                        section=section, urls="\n".join(fonts.google_font_urls)
                    )
                )
            case "installs":
                policy = await self._app_installer_settings(node_name=name, user=user)
                installs = policy.settings
                options = {app.scope: app.label for app in policy.available_apps}
                if isinstance(payload, InstallEdit):
                    if (
                        set(payload.scopes)
                        - options.keys()
                        - set(installs.allowed_scopes or ())
                    ):
                        raise ValueError("Unknown app selection.")
                    installs = build_app_installer_settings(
                        initial_settings=policy,
                        app_installs_enabled=payload.enabled,
                        selected_scopes=payload.scopes,
                    )
                    installs = (
                        await self._update_app_installer_settings(
                            node_name=name, user=user, settings=installs
                        )
                    ).settings
                scopes = (
                    installs.allowed_scopes
                    if installs.allowed_scopes is not None
                    else tuple(options)
                )
                for scope in scopes:
                    options.setdefault(scope, f"Unavailable · {scope}")
                return MonitorEditor(
                    draft=InstallEdit(
                        section=section,
                        enabled=installs.allowed_scopes != (),
                        scopes=scopes,
                    ),
                    choices=options,
                )
            case "disks":
                inventory = await self._node_disk_settings(node_name=name, user=user)
                if isinstance(payload, DiskEdit):
                    if tuple(d.mount for d in payload.disks) != tuple(
                        d.mountpoint for d in inventory.disks
                    ):
                        raise HTTPException(
                            409, "Disk inventory changed. Reload before saving."
                        )
                    prefs = build_node_disk_preferences(
                        initial_settings=inventory,
                        selected_activity_mounts=tuple(
                            d.mount for d in payload.disks if d.activity
                        ),
                        primary_mount=payload.primary,
                        secondary_mount=payload.secondary,
                        label_values={d.mount: d.label for d in payload.disks},
                    )
                    inventory = (
                        await self._update_node_disk_settings(
                            node_name=name, user=user, preferences=prefs
                        )
                    ).settings
                prefs = inventory.preferences
                choices = {
                    d.mountpoint: d.display_name + (" · Bot" if d.is_bot_disk else "")
                    for d in inventory.disks
                }
                for mount in (prefs.primary_mount, prefs.secondary_mount):
                    if mount:
                        choices.setdefault(mount, "Unavailable")
                return MonitorEditor(
                    draft=DiskEdit(
                        section=section,
                        primary=prefs.primary_mount,
                        secondary=prefs.secondary_mount,
                        disks=tuple(
                            DiskChoice(
                                mount=d.mountpoint,
                                label=prefs.labels.get(d.mountpoint, ""),
                                activity=d.is_activity,
                            )
                            for d in inventory.disks
                        ),
                    ),
                    choices=choices,
                )
            case "discord":
                settings = await self._discord_settings(node_name=name, user=user)
                if isinstance(payload, DiscordEdit):
                    if (
                        not access.root
                        and payload.refresh_interval_seconds
                        != settings.activity.refresh_interval_seconds
                    ):
                        raise HTTPException(
                            403, "Only Root can change the activity refresh interval."
                        )
                    settings = config.DiscordSettings.model_validate(
                        {"activity": payload.model_dump(exclude={"section"})}
                    )
                    settings = (
                        await self._update_discord_settings(
                            node_name=name, user=user, settings=settings
                        )
                    ).settings
                return MonitorEditor(
                    draft=DiscordEdit.model_validate(
                        {"section": section, **settings.activity.model_dump()}
                    ),
                    choices={
                        field.value: field.label
                        for field in config.DiscordActivityField
                    },
                )
