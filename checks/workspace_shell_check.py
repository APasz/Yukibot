"""The Svelte app shell projects the existing permission and runtime rules."""

from dataclasses import replace
from unittest.mock import patch

from _security import Power_Level
from apps._app import ChatRelaySupport
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppResourcePointSummary,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTransitionState,
)
from web_api.workspace_shell import WorkspaceClock, WorkspacePoints, WorkspaceRelay
from node_api.files import NodeConfigList
from web_dash.service import ModWebService
from web_dash.types import ModWebOverviewPageModel


def model() -> ModWebOverviewPageModel:
    stats = NodeAppRuntimeSummary(
        running=False,
        enabled=True,
        version="1.0",
        player_count=0,
        player_capacity=8,
        relay_support=ChatRelaySupport.BIDIRECTIONAL,
        storage_percent=None,
        storage_free_bytes=None,
        storage_total_bytes=None,
    )
    return ModWebOverviewPageModel(
        node_name="erin",
        app_name="example",
        app_friendly="Example",
        app_color_hex=None,
        supports_configs=False,
        config_read_level=Power_Level.user,
        config_write_level=Power_Level.sudo,
        supports_save_uploads=False,
        supports_save_rename=False,
        save_write_level=Power_Level.user,
        configs=NodeConfigList(
            app_name="example", app_friendly="Example", node="erin", configs=()
        ),
        saves=None,
        app_stats=stats,
        app_start_blocked=False,
        settings=None,
    )


def test_controls_respect_permissions_and_runtime_state() -> None:
    service = ModWebService()
    user = ModWebUser(42, "Tester", None, None)
    stopped = model()
    with patch.object(
        service,
        "_user_has_level",
        side_effect=lambda user, level: level <= Power_Level.visitor,
    ):
        state = service._workspace_runtime(model=stopped, user=user)
        assert state.start_stop is None and state.kill is None
    with patch.object(
        service,
        "_user_has_level",
        side_effect=lambda user, level: level <= Power_Level.user,
    ):
        state = service._workspace_runtime(model=stopped, user=user)
        assert state.start_stop is not None and state.start_stop.label == "Start"
        assert not state.start_stop.disabled and state.kill is None
        blocked = service._workspace_runtime(
            model=replace(stopped, app_start_blocked=True), user=user
        )
        assert blocked.start_stop is not None and blocked.start_stop.label == "Blocked"
        assert blocked.start_stop.disabled
    assert stopped.app_stats is not None
    running = replace(stopped, app_stats=replace(stopped.app_stats, running=True))
    starting = replace(
        stopped,
        app_stats=replace(
            stopped.app_stats, transition_state=NodeAppTransitionState.STARTING
        ),
    )
    with patch.object(service, "_user_has_level", return_value=True):
        state = service._workspace_runtime(model=running, user=user)
        assert (
            state.start_stop is not None
            and state.start_stop.label == "Stop"
            and not state.start_stop.disabled
        )
        assert state.kill is not None and not state.kill.disabled
        state = service._workspace_runtime(model=starting, user=user)
        assert state.start_stop is not None and state.start_stop.disabled
        assert state.kill is not None and not state.kill.disabled


def test_workspace_distinguishes_absent_stopped_and_empty_runtime() -> None:
    service = ModWebService()
    user = ModWebUser(42, "Tester", None, None)
    stopped = model()
    assert stopped.app_stats is not None
    providers = (
        NodeAppActivityProviderEntry("time", "Game time", True, "!D42/H21", "Warning"),
        NodeAppActivityProviderEntry("day", "Day", True, "D42"),
        NodeAppActivityProviderEntry("players", "Connected", True, "0"),
    )
    running = replace(
        stopped,
        app_stats=replace(
            stopped.app_stats, running=True, activity_providers=providers
        ),
        resource_points=NodeAppResourcePointSummary(0, 3, 6, 6),
        activity_providers=(
            providers[0],
            replace(providers[1], enabled=False),
            providers[2],
        ),
    )
    with patch.object(service, "_user_has_level", return_value=False):
        missing = service._workspace_runtime(
            model=replace(stopped, app_stats=None), user=user
        )
        idle = service._workspace_runtime(model=stopped, user=user)
        live = service._workspace_runtime(model=running, user=user)
    assert missing.running is None and missing.relay is None
    assert missing.player_count is None and not missing.activity
    assert idle.running is False and idle.player_count is None and not idle.activity
    assert live.running is True and live.player_count == 0
    assert live.cpu == WorkspacePoints(running=0, startup=3)
    assert live.ram == WorkspacePoints(running=6, startup=6)
    assert live.relay == WorkspaceRelay(
        label="Game ↔ Chat", inbound=True, outbound=True
    )
    assert [item.id for item in live.activity] == ["players", "time"]
    players, clock = live.activity
    assert players.value == "0 / 8"
    assert clock.value == WorkspaceClock(day=42, hour=21)
    assert clock.urgent and clock.detail == "Warning"


def test_runtime_refresh_picks_up_reenabled_activity_providers() -> None:
    service = ModWebService()
    clock = NodeAppActivityProviderEntry("time", "Game time", False)
    initial = replace(model(), activity_providers=(clock,))
    assert initial.app_stats is not None
    stats = replace(
        initial.app_stats,
        running=True,
        activity_providers=(replace(clock, enabled=True, current_value="!D42/H21"),),
    )
    updated, _ = service._apply_live_app_state_update(
        model=initial,
        event=NodeAppStateStreamEvent.runtime(app_name=initial.app_name, app_stats=stats),
        last_system_summary=None,
    )
    assert updated.activity_providers == stats.activity_providers
