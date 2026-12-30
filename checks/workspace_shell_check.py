"""The Svelte app shell projects the existing permission and runtime rules."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable, Generator
from contextlib import aclosing, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from fastapi import FastAPI, Request, status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

import config
from _manager import App_Manager
from _security import Power_Level
from apps._app import AppRuntimeFault, AppRuntimeFaultKind, AppVersionSource
from apps._artwork import BannerImage, IconImage
from apps._config import Mod_Config
from apps._update_models import AppUpdateOperationKind, AppUpdateState, AppUpdateStatus, UpdateProgress
from apps.satisfactory import Satisfactory, Satisfactory_Config
from apps.sevendays import Mod_7D2D
from checks.workspace_helpers import APP_NAME, BASE, NODE, USER, _workspace_acl, runtime_summary, workspace_map_app
from mod_web_auth import ModWebAuthService
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppEntry,
    NodeAppResourcePointSummary,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTransitionState,
)
from node_api.console import NodeConsoleStdoutSnapshot
from node_api.request_auth import CANONICAL_APP_HEADER, UNKNOWN_APP_ID
from node_api.service import NodeApiService
from node_api.system import NodeSystemSummary
from node_auth import NodeApiScope
from user_preferences import ModWebUserSettings, RecipeGridSettings
from web_api.browser_contracts import BrowserIdentity
from web_api.update_routes import create_update_router
from web_api.workspace_routes import create_workspace_router
from web_api.workspace_shell import (
    ConsoleConnection,
    ConsoleOutput,
    PowerControl,
    WorkspaceClock,
    WorkspaceRelay,
    WorkspaceSection,
    WorkspaceShell,
    WorkspaceSnapshot,
)
from web_dash.node_access import node_app_entries
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService
from web_dash.types import (
    ModWebConsoleStdoutUpdate,
    RemoteNodeCircuitOpenError,
)
from web_dash.workspace import _TAB_RULES, workspace_tabs


def test_power_control_rejects_kill_without_confirmation() -> None:
    with pytest.raises(ValidationError, match="action"):
        PowerControl.model_validate({"action": "kill", "label": "Start", "disabled": False})


def test_controls_respect_permissions_and_runtime_state() -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    stopped = runtime_summary()
    runtime = service._workspace_runtime(stats=stopped, user=USER)
    assert runtime.state == "stopped"
    assert runtime.start_stop is None and runtime.kill is None
    acl._roles[USER.discord_id] = Power_Level.user
    runtime = service._workspace_runtime(stats=stopped, user=USER)
    assert runtime.start_stop is not None and runtime.start_stop.label == "Start"
    assert not runtime.start_stop.disabled and runtime.kill is None
    blocked = service._workspace_runtime(stats=stopped, start_blocked=True, user=USER)
    assert blocked.start_stop is not None and blocked.start_stop.label == "Blocked"
    assert blocked.start_stop.disabled
    acl._roles[USER.discord_id] = Power_Level.sudo
    unknown = service._workspace_runtime(stats=None, user=USER)
    assert unknown.state is None
    assert unknown.start_stop is not None and unknown.start_stop.disabled
    assert unknown.kill is not None and unknown.kill.disabled
    runtime = service._workspace_runtime(stats=replace(stopped, enabled=False), user=USER)
    assert runtime.state == "disabled" and runtime.status == "Disabled"
    assert runtime.start_stop is not None and runtime.start_stop.disabled
    assert runtime.kill is not None and runtime.kill.disabled
    running = replace(stopped, running=True)
    runtime = service._workspace_runtime(stats=running, user=USER)
    assert runtime.state == "running" and runtime.console_ready
    assert runtime.start_stop is not None and runtime.start_stop.label == "Stop" and not runtime.start_stop.disabled
    assert runtime.kill is not None and not runtime.kill.disabled
    for stats, transition, label, kill_disabled in (
        (stopped, NodeAppTransitionState.STARTING, "Starting", False),
        (running, NodeAppTransitionState.STARTING, "Starting", False),
        (running, NodeAppTransitionState.STOPPING, "Stopping", False),
        (stopped, NodeAppTransitionState.STOPPING, "Stopping", True),
    ):
        runtime = service._workspace_runtime(stats=replace(stats, transition_state=transition), user=USER)
        assert runtime.state == transition.value and not runtime.console_ready
        assert runtime.start_stop is not None and runtime.start_stop.label == runtime.status == label
        assert runtime.start_stop.disabled and runtime.start_stop.action is None
        assert runtime.kill is not None and runtime.kill.disabled == kill_disabled

    fault = AppRuntimeFault(kind=AppRuntimeFaultKind.UNEXPECTED_EXIT)
    failed = service._workspace_runtime(stats=replace(stopped, runtime_fault=fault), user=USER)
    assert failed.state == "crashed" and failed.status == "Stopped unexpectedly"


def test_workspace_distinguishes_absent_stopped_and_empty_runtime() -> None:
    service = ModWebService()
    stopped = runtime_summary()
    running = replace(
        stopped,
        running=True,
        version_source=AppVersionSource.INSTALLED_FILES,
        activity_providers=(
            NodeAppActivityProviderEntry("time", "Game time", True, "!D42/H21", "Warning"),
            NodeAppActivityProviderEntry("day", "Day", False, "D42"),
            NodeAppActivityProviderEntry("players", "Connected", True, "0"),
            NodeAppActivityProviderEntry("stage", "Stage", True, "T2: Logistics"),
            NodeAppActivityProviderEntry("map_age", "Map age", True, "3 days"),
        ),
    )
    with patch.object(service, "_user_has_level", return_value=False):
        missing = service._workspace_runtime(stats=None, user=USER)
        idle = service._workspace_runtime(stats=replace(stopped, version_source=AppVersionSource.INSTANCE_CONFIG), user=USER)
        live = service._workspace_runtime(stats=running, user=USER)
    assert missing.running is None and missing.relay is None
    assert missing.player_count is None and not missing.activity
    assert idle.running is False and idle.player_count is None and not idle.activity
    assert idle.version_source == "Instance configuration"
    assert live.running is True and live.player_count == 0
    assert live.version_source == "Installed files (live)"
    assert live.relay == WorkspaceRelay(label="Game ↔ Chat", inbound=True, outbound=True)
    assert [item.id for item in live.activity] == ["players", "time", "stage", "map_age"]
    players, clock, stage, age = live.activity
    assert players.value == "0 / 8"
    assert clock.value == WorkspaceClock(day=42, hour=21)
    assert clock.urgent and clock.detail == "Warning"
    assert stage.value == "Tier 2: Logistics" and age.value == "3 days"


@contextmanager
def _workspace_stream(
    service: ModWebService, stats: NodeAppRuntimeSummary, system: NodeSystemSummary | None = None,
    *, level: Power_Level = Power_Level.user,
) -> Generator[Request]:
    acl = _workspace_acl(service)
    acl._roles[USER.discord_id] = level
    with (
        patch.object(service, "_subscribe_remote_node_monitor", return_value=Mock()),
        patch.object(service, "_remote_app_runtime_summary_async", return_value=stats),
        patch.object(service, "_remote_node_system_summary_or_none_async", return_value=system),
        patch.object(service, "_require_http_user", return_value=USER),
    ):
        yield Request({"type": "http", "method": "GET", "headers": []})


def _snapshot(event: str) -> WorkspaceSnapshot:
    assert event.startswith("event: snapshot\ndata: ")
    return WorkspaceSnapshot.model_validate_json(event.split("data: ", 1)[1])


type _Publish = Callable[[NodeAppStateStreamEvent], None]


@contextmanager
def _workspace_updates(service: ModWebService, replay: NodeAppStateStreamEvent | None = None) -> Generator[_Publish]:
    """Drive a single app subscription, optionally replaying cached state on subscribe."""
    publish: _Publish

    def register(*, on_update: _Publish, on_replay: _Publish, **_: object) -> Callable[[], None]:
        nonlocal publish
        publish = on_update
        if replay is not None:
            on_replay(replay)
        return Mock()

    with patch.object(service, "_create_remote_app_state_subscription", register):
        yield lambda event: publish(event)


def _runtime_snapshots(initial: NodeAppRuntimeSummary, *updates: NodeAppRuntimeSummary) -> list[WorkspaceSnapshot]:
    service = ModWebService()

    async def collect() -> list[WorkspaceSnapshot]:
        with (
            _workspace_stream(service, initial) as request,
            _workspace_updates(service) as send,
        ):
            async with aclosing(service.workspace_events(request, USER, NODE, APP_NAME)) as events:
                snapshots = [_snapshot(await anext(events))]
                for stats in updates:
                    send(NodeAppStateStreamEvent.runtime(app_name=APP_NAME, app_stats=stats))
                    snapshots.append(_snapshot(await anext(events)))
                return snapshots

    return asyncio.run(asyncio.wait_for(collect(), timeout=3))


def test_workspace_stream_publishes_artwork_only_changes() -> None:
    initial = runtime_summary()
    banner = BannerImage(revision="a" * 64, identity="b" * 64, values={"lights": 0.2})
    installed = replace(initial, banner=banner, icon=IconImage(revision="c" * 64, digest="d" * 64, opacity=1))
    lit = replace(installed, banner=banner.model_copy(update={"values": {"lights": 1.0}}))
    updates = (initial, installed, lit, replace(installed, banner=None), initial)
    for snapshot, stats in zip(_runtime_snapshots(*updates), updates, strict=True):
        assert snapshot.runtime.banner == stats.banner
        assert snapshot.runtime.icon == stats.icon


def test_runtime_refresh_picks_up_reenabled_activity_providers() -> None:
    clock = NodeAppActivityProviderEntry("time", "Game time", False)
    initial = replace(runtime_summary(), running=True, activity_providers=(clock,))
    updated = replace(initial, activity_providers=(replace(clock, enabled=True, current_value="!D42/H21"),))
    first, second = _runtime_snapshots(initial, updated)
    assert all(item.id != "time" for item in first.runtime.activity)
    time, = (item for item in second.runtime.activity if item.id == "time")
    assert time.urgent and time.value == WorkspaceClock(day=42, hour=21)


def test_workspace_skips_capacity_reads_without_power_controls() -> None:
    service = ModWebService()

    async def exercise() -> None:
        with (
            _workspace_stream(service, runtime_summary(), level=Power_Level.visitor) as request,
            _workspace_updates(service),
            patch.object(service, "_remote_node_system_summary_or_none_async") as capacity,
        ):
            async with aclosing(service.workspace_events(request, USER, NODE, APP_NAME)) as events:
                snapshot = _snapshot(await anext(events))
                assert snapshot.runtime.start_stop is None
                capacity.assert_not_called()

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


@pytest.mark.parametrize("progress_events", [False, True])
def test_workspace_progress_reuses_runtime_and_preserves_full_state(progress_events: bool) -> None:
    service = ModWebService()
    stats = runtime_summary()
    first = UpdateProgress(label="Downloading", percent=12.5)
    second = UpdateProgress(label="Verifying", percent=None)

    async def exercise() -> None:
        with (
            _workspace_stream(service, stats) as request,
            _workspace_updates(service) as send,
            patch.object(service, "_workspace_runtime", wraps=service._workspace_runtime) as project,
        ):
            stream = service.workspace_events(request, USER, NODE, APP_NAME, progress_events=progress_events)
            async with aclosing(stream) as events:
                initial = _snapshot(await anext(events))

                async def expect_progress(progress: UpdateProgress) -> None:
                    event = await anext(events)
                    if progress_events:
                        assert event == f"event: progress\ndata: {progress.model_dump_json()}\n\n"
                    else:
                        snapshot = _snapshot(event)
                        assert snapshot.runtime == initial.runtime and snapshot.update == progress

                send(NodeAppStateStreamEvent.update(app_name=APP_NAME, update_progress=first))
                await expect_progress(first)
                project.assert_called_once()

                # Storage changes do not affect any displayed runtime fields.
                advanced = UpdateProgress(label=first.label, percent=75)
                send(NodeAppStateStreamEvent.runtime(
                    app_name=APP_NAME, app_stats=replace(stats, storage_free_bytes=1024), update_progress=advanced,
                ))
                await expect_progress(advanced)
                send(NodeAppStateStreamEvent.runtime(
                    app_name=APP_NAME, app_stats=replace(stats, running=True), update_progress=second,
                ))
                changed = _snapshot(await anext(events))
                assert changed.runtime.running and changed.update == second
                send(NodeAppStateStreamEvent.update(app_name=APP_NAME, update_progress=None))
                completed = _snapshot(await anext(events))
                assert completed.runtime == changed.runtime and completed.update is None
                assert project.call_count == 3

                with patch.object(service, "_user_level", return_value=Power_Level.visitor):
                    send(NodeAppStateStreamEvent.update(app_name=APP_NAME, update_progress=first))
                    assert await anext(events) == "event: forbidden\ndata: {}\n\n"
                    assert await anext(events, None) is None

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


@pytest.mark.parametrize("available", [True, False])
def test_workspace_start_block_prefers_fresh_data_and_tracks_only_this_app(available: bool) -> None:
    service = ModWebService()
    blocked = NodeSystemSummary.from_mapping({"start_blocked_app_ids": [APP_NAME]})
    other = replace(blocked, start_blocked_app_ids=("other",))
    replay = NodeAppStateStreamEvent.system(app_name=APP_NAME, system_summary=blocked)

    async def exercise() -> None:
        with (
            _workspace_stream(service, runtime_summary(), other if available else None) as request,
            _workspace_updates(service, replay) as update,
        ):
            async with aclosing(service.workspace_events(request, USER, NODE, APP_NAME)) as events:
                initial = _snapshot(await anext(events))
                control = initial.runtime.start_stop
                assert control is not None and control.disabled == (not available)
                update(NodeAppStateStreamEvent.system(app_name=APP_NAME, system_summary=blocked if available else other))
                changed = _snapshot(await anext(events))
                control = changed.runtime.start_stop
                assert control is not None and control.disabled == available
                update(NodeAppStateStreamEvent.runtime(app_name=APP_NAME, app_stats=replace(runtime_summary(), running=True)))
                live = _snapshot(await anext(events))
                control = live.runtime.start_stop
                assert control is not None and control.action == "stop" and not control.disabled

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


@pytest.mark.parametrize("count", [0, 1])
def test_workspace_forgets_players_when_only_the_app_stream_disconnects(count: int) -> None:
    service = ModWebService()
    stats = replace(runtime_summary(), running=True, player_count=count, connected_player_names=("Alex",) if count else ())

    async def exercise() -> None:
        with _workspace_stream(service, stats) as request, _workspace_updates(service) as send:
            async with aclosing(service.workspace_events(request, USER, NODE, APP_NAME)) as events:
                live = _snapshot(await anext(events))
                assert live.runtime.player_count == count
                assert not live.runtime.stale
                send(NodeAppStateStreamEvent.runtime(app_name=APP_NAME, app_stats=None))
                disconnected = _snapshot(await anext(events))
                assert not disconnected.node_down
                assert disconnected.runtime.stale and disconnected.runtime.state == live.runtime.state
                assert disconnected.runtime.start_stop == live.runtime.start_stop
                assert disconnected.runtime.player_count is None and not disconnected.runtime.players
                assert all(item.id != "players" for item in disconnected.runtime.activity)
                send(NodeAppStateStreamEvent.runtime(app_name=APP_NAME, app_stats=stats))
                assert _snapshot(await anext(events)) == live

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_workspace_replays_progress_without_overriding_a_fresh_runtime_read() -> None:
    service = ModWebService()
    stats = runtime_summary()
    live = replace(stats, running=True, player_count=3)
    running = AppUpdateStatus(
        state=AppUpdateState.RUNNING, operation_kind=AppUpdateOperationKind.UPDATE,
        summary="Downloading", progress_percent=32.5, log_lines=("private output",),
    )

    async def exercise() -> None:
        sent = asyncio.Event()
        finish = asyncio.Event()

        async def listen(*, on_update: Callable[[NodeAppStateStreamEvent], None], **_: object) -> None:
            on_update(NodeAppStateStreamEvent.initial(app_name=APP_NAME, app_stats=stats, update_progress=UpdateProgress.current(running)))
            on_update(NodeAppStateStreamEvent.runtime(app_name=APP_NAME, app_stats=stats))
            sent.set()
            await finish.wait()
            on_update(NodeAppStateStreamEvent.update(
                app_name=APP_NAME, update_progress=None
            ))
            await asyncio.Future[None]()

        with (
            _workspace_stream(service, live) as request,
            patch.object(service, "_remote_app_state_stream_listener", side_effect=listen) as listener,
        ):
            unsubscribe = service._create_remote_app_state_subscription(
                node=NODE, user=USER, app_name=APP_NAME, on_update=Mock()
            )
            try:
                await sent.wait()
                stream = service.workspace_events(request, USER, NODE, APP_NAME, progress_events=True)
                async with aclosing(stream) as events:
                    initial = await anext(events)
                    assert "private output" not in initial
                    snapshot = _snapshot(initial)
                    assert snapshot.update and snapshot.update.percent == 32.5
                    assert snapshot.runtime.running and snapshot.runtime.player_count == 3
                    finish.set()
                    completed = await anext(events)
                    assert _snapshot(completed).update is None
                listener.assert_awaited_once()
            finally:
                unsubscribe()
                await service._remote_app_state_broker.close()

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_every_workspace_section_is_registered_once() -> None:
    assert Counter(tab.id for tab, _ in _TAB_RULES) == Counter(WorkspaceSection)


def test_recipes_follow_kubejs_capability_and_read_access() -> None:
    entry = NodeAppEntry(
        name="mc_alpha", friendly="Alpha", node="erin", scope="minecraft", running=False, enabled=True,
        supports_mods=True, supports_configs=True, supports_minecraft_recipes=True, supports_names=True,
    )
    for level in Power_Level:
        tabs = [tab.id for tab in workspace_tabs(entry, level)]
        assert (WorkspaceSection.RECIPES in tabs) == (level >= Power_Level.visitor)
        if WorkspaceSection.RECIPES in tabs:
            assert tabs[:2] == [WorkspaceSection.MODS, WorkspaceSection.RECIPES]
    without = replace(entry, supports_minecraft_recipes=False)
    assert all(tab.id != WorkspaceSection.RECIPES for tab in workspace_tabs(without, Power_Level.root))


def test_generation_tab_requires_factorio_and_sudo() -> None:
    for scope in ("factorio", None, "satisfactory"):
        entry = NodeAppEntry(
            name="factorio_alpha", friendly="Alpha", node="erin", scope=scope, running=False, enabled=True,
            supports_mods=True, supports_configs=True, supports_settings=True, supports_saves=True,
        )
        for level in (Power_Level.visitor, Power_Level.user, Power_Level.sudo, Power_Level.root):
            tabs = [tab.id for tab in workspace_tabs(entry, level)]
            expected = scope != "satisfactory" and level >= Power_Level.sudo
            assert (WorkspaceSection.GENERATION in tabs) == expected
            if expected:
                generation = tabs.index(WorkspaceSection.GENERATION)
                assert tabs.index(WorkspaceSection.SETTINGS) < generation < tabs.index(WorkspaceSection.SAVES)


def test_portal_requests_use_exact_ids_without_changing_direct_node_lookups(tmp_path: Path) -> None:
    game = workspace_map_app(tmp_path)
    manager = Mock(spec=App_Manager, apps={game.name: game})
    manager.get.return_value = game
    node = NodeApiService()
    node.set_manager(manager)
    api = FastAPI()
    node.register_routes(api)
    server = replace(config.MOD_WEB_SERVER, token_secret="test-secret")
    with patch.object(config, "MOD_WEB_SERVER", server), TestClient(api) as client:
        def access(name: str) -> dict[str, str]:
            token = node.request_auth.issue_access_token(
                subject=f"web:{USER.discord_id}", app_name=name,
                scopes=(
                    NodeApiScope.APPS_READ, NodeApiScope.MODS_READ, NodeApiScope.APP_CONTROL,
                    NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE,
                ),
                ttl_seconds=60,
            )
            assert token is not None
            return {"Authorization": f"Bearer {token}"}

        exact = {CANONICAL_APP_HEADER: "1"}
        path = f"/api/node/apps/{game.name}"
        canonical = client.get(f"{path}?properties_only=true", headers=access(game.name) | exact)
        assert canonical.raise_for_status().json()["name"] == game.name
        for alias in ("Friendly", game.name.upper()):
            path = f"/api/node/apps/{alias}"
            direct = access(alias)
            by_alias = client.get(f"{path}?properties_only=true", headers=direct)
            assert by_alias.raise_for_status().json()["name"] == game.name
            manager.get.reset_mock()
            headers = direct | exact
            read = client.get(path, headers=headers)
            assert read.status_code == 404 and read.json()["detail"] == UNKNOWN_APP_ID
            settings = f"{path}/settings"
            save = {"action": "save", "revision": "a" * 64, "values": {}}
            query = {"key": "game.rules", "source": "items"}
            for response in (
                client.get(settings, headers=headers),
                client.post(settings, headers=headers, json=save),
                client.post(f"{settings}/references", headers=headers, json=query),
            ):
                assert response.status_code == 404 and response.json()["detail"] == UNKNOWN_APP_ID
            assert client.post(f"{path}/mutate", headers=headers, json={"action": "start"}).status_code == 404
            with (
                pytest.raises(WebSocketDisconnect) as closed,
                client.websocket_connect(f"{path}/state/stream", headers=headers),
            ):
                pytest.fail("An alias must not open a workspace stream.")
            assert closed.value.code == status.WS_1008_POLICY_VIOLATION and closed.value.reason == UNKNOWN_APP_ID
            manager.get.assert_not_called()


def test_home_and_workspace_share_tabs_from_real_node_responses(tmp_path: Path) -> None:
    game = workspace_map_app(tmp_path)
    assert game.mods is not None
    mods = game.mods.folder
    (mods / "Eko").mkdir()
    (mods / "Eko/ModInfo.xml").write_text('<xml><Name value="EkoZombieNames_UL"/></xml>')
    game.mods.index["Eko"] = Mod_7D2D(Mod_Config(name="Eko", directory=mods))

    factory = tmp_path / "factory"
    factory.mkdir()
    cfg = Satisfactory_Config(
        name="satisfactory_beta", instance_key="beta", scope="satisfactory", join_port=7777,
        directory=factory, apps_dir=tmp_path / "apps", admin_password="local-test",
    )
    with patch.object(config, "DIR_LOG", tmp_path / "logs"):
        satisfactory = Satisfactory(Mock(), Mock(), cfg)

    apps = {app.name: app for app in (game, satisfactory)}
    manager = Mock(spec=App_Manager, apps=apps)
    manager.get.side_effect = apps.__getitem__
    node = NodeApiService()
    node.set_manager(manager)
    api = FastAPI()
    with patch.object(node, "build_live_app_entry", side_effect=AssertionError("Expected a properties-only read")):
        node.register_routes(api)
    with patch.object(node.request_auth, "require_access"), TestClient(api) as client:
        entries = node_app_entries(client.get("/api/node/apps").raise_for_status().json())
        assert {entry.name for entry in entries} == set(apps)
        for entry in entries:
            response = client.get(f"/api/node/apps/{entry.name}", params={"properties_only": True})
            brief = NodeAppEntry.from_mapping(response.raise_for_status().json())
            is_sevendays = entry.name == game.name
            assert brief.supports_blueprints == entry.supports_blueprints == (entry.name == satisfactory.name)
            assert brief.supports_map == entry.supports_map == is_sevendays
            assert brief.supports_names == entry.supports_names == is_sevendays
            assert brief.supports_sevendays_sandbox_options == entry.supports_sevendays_sandbox_options == is_sevendays
            for level in (Power_Level.visitor, Power_Level.user, Power_Level.root):
                assert workspace_tabs(entry, level) == workspace_tabs(brief, level)
                sections = [tab.id for tab in workspace_tabs(brief, level)]
                assert ("names" in sections) == is_sevendays
                assert ("blueprints" in sections) == (not is_sevendays and level >= Power_Level.user)
            if is_sevendays:
                assert [tab.id for tab in workspace_tabs(brief, Power_Level.visitor)] == [
                    "mods", "map", "sandbox", "names", "chat",
                ]
            else:
                assert workspace_tabs(brief, Power_Level.user)[0].id == "settings"


def test_workspace_and_console_authorize_the_current_viewer_and_app(tmp_path: Path) -> None:
    service = ModWebService()
    app = FastAPI()
    index = '<div id="app"></div>'
    (tmp_path / "index.html").write_text(index, encoding="utf-8")
    app.include_router(create_workspace_router(service, frontend_root=tmp_path))
    artwork = "/mod-web/nodes/erin/artwork/example"
    app.include_router(create_update_router(service))
    entry = NodeAppEntry(
        name="example",
        friendly="Example",
        node="erin",
        scope="sevendays",
        running=False,
        enabled=True,
        supports_mods=True,
        supports_saves=True,
        supports_updates=True,
        supports_configs=True,
        supports_settings=True,
        supports_console_actions=True,
        supports_chat=True,
        resource_points=NodeAppResourcePointSummary(0, 3, 6, 6),
    )
    identity = BrowserIdentity(user_id="42", display_name="Tester", is_admin=False)
    command = {"action_key": "text", "value": "status"}
    preferences = ModWebUserSettings(recipe_grid=RecipeGridSettings(columns=9, slot_size=38))
    acl = _workspace_acl(service)
    with (
        TestClient(app) as client,
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=None) as current_user,
        patch.object(service._backend, "user_settings_for", return_value=preferences),
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(return_value=entry)) as read,
        patch.object(service, "_remote_console_action_list_async", new=AsyncMock()) as listing,
        patch.object(service, "_remote_execute_console_action_async", new=AsyncMock()) as execute,
        patch.object(service, "browser_identity_for", return_value=identity),
        patch.object(service, "_node_role_color_hex", return_value=None),
    ):
        assert client.get(artwork, follow_redirects=False).status_code == 303
        for suffix in ("/config", "/events", "/console", "/console/events", "/logs", "/settings"):
            assert client.get(BASE + suffix).status_code == 401
        current_user.return_value = USER
        assert client.get(BASE + "/console").status_code == 403
        assert client.get(BASE + "/settings").status_code == 403
        assert client.get(BASE + "/console/events").status_code == 403
        assert client.post(BASE + "/console", json=command).status_code == 403
        read.assert_not_awaited()

        def config() -> WorkspaceShell:
            response = client.get(BASE + "/config")
            assert response.status_code == 200
            assert "no-store" in response.headers["cache-control"]
            return WorkspaceShell.model_validate_json(response.content)

        visitor = config()
        assert visitor.recipe_grid == preferences.recipe_grid
        read.assert_awaited_once_with(NODE, "example", USER, properties_only=True)
        assert [tab.id for tab in visitor.tabs] == ["mods", "chat"]
        assert visitor.chat_url == "/mod-web/nodes/erin/chat/example"
        assert not visitor.properties and not visitor.logs and not visitor.updates and not visitor.artwork
        assert client.get(artwork).status_code == 403
        read.return_value = replace(entry, config_read_level=Power_Level.visitor)
        assert [tab.id for tab in config().tabs] == ["mods", "configs", "chat"]
        read.return_value = entry
        acl._roles[USER.discord_id] = Power_Level.user
        assert not config().artwork
        assert client.get(artwork).status_code == 403
        assert [tab.id for tab in config().tabs] == ["mods", "settings", "saves", "console", "chat"]
        acl._roles[USER.discord_id] = Power_Level.admin
        admin = config()
        assert admin.artwork and not admin.properties and not admin.updates
        assert client.get(artwork).raise_for_status().text == index
        assert client.get(BASE + "/update/catalogue").status_code == 403
        assert client.post(BASE + "/update/start", json={
            "action": "update", "expected_branch_id": "public", "update_branch_id": "public", "revision": "a" * 64,
        }).status_code == 403
        log_id = "a" * 24
        for suffix in ("", "/archive", f"/{log_id}/preview", f"/{log_id}/download"):
            assert client.get(BASE + "/logs" + suffix).status_code == 403
        assert client.post(BASE + "/logs/archive", data={"ids": log_id}).status_code == 403
        acl._roles[USER.discord_id] = Power_Level.sudo
        operator = config()
        assert [tab.id for tab in operator.tabs] == ["mods", "settings", "saves", "configs", "console", "chat"]
        assert operator.properties and operator.logs and operator.updates and operator.artwork
        assert operator.cpu and operator.cpu.running == 0 and operator.cpu.startup == 3
        assert operator.ram and operator.ram.running == operator.ram.startup == 6
        response = client.post(BASE + "/console", json=command, headers={"Origin": "https://other.test"})
        assert response.status_code == 403
        read.return_value = replace(
            entry, supports_mods=False, supports_saves=False, supports_chat=False, supports_configs=False,
            supports_console_actions=False, supports_settings=False, supports_updates=False,
        )
        unsupported = NodeHttpError(url="http://node/apps/example/settings", status_code=404, detail="No settings.")
        with patch.object(service, "_remote_setting_list_async", side_effect=unsupported):
            assert client.get(BASE + "/settings").status_code == 404
        output_only = config()
        assert [tab.id for tab in output_only.tabs] == ["console"]
        assert output_only.chat_url is None and output_only.logs and not output_only.updates
        assert client.post(BASE + "/console", json=command).status_code == 404
        acl._roles[USER.discord_id] = Power_Level.user
        viewer = config()
        assert viewer.tabs == output_only.tabs and not viewer.logs
        response = client.get(BASE + "/console")
        assert response.status_code == 200 and response.json()["actions"] == []
        acl._roles[USER.discord_id] = Power_Level.visitor
        assert not config().tabs
        listing.assert_not_awaited()
        execute.assert_not_awaited()

        acl._roles[USER.discord_id] = Power_Level.user
        read.side_effect = RemoteNodeCircuitOpenError(node_name="private-node", retry_after_seconds=5)
        for suffix in ("/config", "/console", "/console/events"):
            response = client.get(BASE + suffix)
            assert response.status_code == 503
            assert "temporarily unavailable" in response.json()["detail"]
            assert "private-node" not in response.text


def test_update_requires_same_origin_and_keeps_credentials_out_of_responses() -> None:
    from apps._update_models import AppUpdateInfo, AppUpdateProviderKind, UpdateCatalogue
    from node_api.app_state import NODE_APP_MUTATION_ADAPTER, NodeAppUpdateRequest

    service = ModWebService()
    app = FastAPI()
    app.include_router(create_update_router(service))
    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.STEAMCMD, provider_label="SteamCMD", selected_branch_id="public",
        branches=(), allows_custom_branch=True,
    )
    catalogue = UpdateCatalogue(
        info=info, revision=info.revision, checked_at_unix_ms=1234, blocked=None, can_view_logs=False, attempt=None,
    )
    secret = "beta-secret"
    body = dict(
        action="update", expected_branch_id="public", update_branch_id="hidden", custom_branch=True,
        revision=info.revision, beta_password=secret, confirm_downgrade=True,
    )
    with (
        TestClient(app) as client,
        patch.object(service, "_require_http_user", return_value=USER) as require,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", new=AsyncMock(return_value=catalogue.model_dump(mode="json"))) as send,
    ):
        for suffix, refresh in (("", "auto"), ("?refresh=true", "true"), ("?refresh=false", "false")):
            reply = client.get(BASE + "/update/catalogue" + suffix)
            assert UpdateCatalogue.model_validate_json(reply.content) == catalogue
            assert "no-store" in reply.headers["cache-control"]
            assert require.call_args.kwargs["required_level"] is Power_Level.sudo
            assert send.await_args_list[-1].kwargs["path"] == f"/apps/example/update/catalogue?refresh={refresh}"
            assert send.await_args_list[-1].kwargs["scopes"] == (NodeApiScope.APP_MANAGE,)

        send.reset_mock()
        url = BASE + "/update/start"
        assert client.post(url, json=body, headers={"Origin": "https://other.test"}).status_code == 403
        for invalid_password in ("+" + secret, " " + secret, secret + "\n", secret + " ", secret * 24):
            invalid = client.post(url, json={**body, "beta_password": invalid_password})
            assert invalid.status_code == 422 and secret not in invalid.text
            assert "no-store" in invalid.headers["cache-control"]
        send.assert_not_awaited()
        send.return_value = dict(
            app_name="example", app_friendly="Example", node="erin", action="update", message="Started.", app_stats=None,
        )
        reply = client.post(url, json=body)
        assert reply.json() == {"message": "Started."}
        assert "no-store" in reply.headers["cache-control"]
        assert require.call_args.kwargs["required_level"] is Power_Level.sudo
        assert send.await_args_list[-1].kwargs["path"] == "/apps/example/mutate"
        assert send.await_args_list[-1].kwargs["json_payload"] == body
        mutation = NODE_APP_MUTATION_ADAPTER.validate_python(body)
        assert isinstance(mutation, NodeAppUpdateRequest)
        assert secret not in repr(mutation) and secret not in mutation.model_dump_json()

        send.side_effect = NodeHttpError(url="http://private-node", status_code=412, detail="Recheck the target.")
        stale = client.post(url, json=body)
        assert stale.status_code == 412 and stale.json() == {"detail": "Recheck the target."}
        send.side_effect = RuntimeError("private-node is unavailable")
        unavailable = client.get(BASE + "/update/catalogue")
        assert unavailable.status_code == 502 and "private-node" not in unavailable.text
        assert not send.await_args_list[-1].kwargs.get("passthrough_errors")


def test_missing_instance_stops_workspace_retries_after_legacy_lookup() -> None:
    service = ModWebService()
    app = FastAPI()
    app.include_router(create_workspace_router(service))
    missing = NodeHttpError(url="http://node/apps/example", status_code=404, detail="Not found")
    with (
        TestClient(app) as client,
        patch.object(service, "_require_http_user", return_value=USER),
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", AsyncMock(side_effect=[missing, {"apps": []}])) as read,
    ):
        response = client.get(BASE + "/config")
        assert response.status_code == 404
        assert read.await_args_list[-1].kwargs["path"] == "/apps"


def test_log_archive_streams_the_selection_to_the_instance() -> None:
    service = ModWebService()
    app = FastAPI()
    app.include_router(create_workspace_router(service))
    ids = ["a" * 24, "b" * 24]

    async def chunks(_size: int) -> AsyncIterator[bytes]:
        yield b"first"
        yield b"second"

    stream = Mock(
        status=200,
        headers={"Content-Type": "application/zip", "Content-Disposition": "attachment", "Cache-Control": "no-store"},
        content_length=None,
        content_disposition=None,
        content=Mock(iter_chunked=chunks),
    )
    closed = AsyncMock(return_value=False)
    post = Mock(return_value=AsyncMock(__aenter__=AsyncMock(return_value=stream), __aexit__=closed))
    session = Mock(spec=aiohttp.ClientSession, post=post)
    with (
        TestClient(app) as client,
        patch.object(service, "_require_http_user", return_value=USER),
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_http_client", AsyncMock(return_value=session)),
        patch.object(service, "_absolute_node_api_base_url", return_value="http://node/api/node"),
        patch.object(service, "_remote_token", return_value="test") as token,
    ):
        endpoint = BASE + "/logs/archive"
        assert client.post(endpoint, data={"ids": ids}, headers={"Origin": "https://other.test"}).status_code == 403
        assert client.post(endpoint, data={"ids": "invalid"}).status_code == 422
        post.assert_not_called()
        response = client.post(endpoint, data={"ids": ids})
        assert response.status_code == 200
        assert response.content == b"firstsecond"
        assert response.headers["content-disposition"] == "attachment"
        assert "no-store" in response.headers["cache-control"]
        assert post.call_args.args == ("http://node/api/node/apps/example/logs/archive",)
        assert post.call_args.kwargs["json"] == {"ids": ids}
        assert token.call_args.kwargs["scopes"] == (NodeApiScope.LOGS_READ,)
        closed.assert_awaited_once()


def test_console_stream_replaces_reset_logs_and_releases_subscription_on_role_change() -> None:
    service = ModWebService()
    unsubscribe = Mock()
    request = Request({"type": "http", "headers": []})

    updates: asyncio.Future[Callable[[ModWebConsoleStdoutUpdate], None]]

    def subscribe(*, on_update: Callable[[ModWebConsoleStdoutUpdate], None], **_kwargs: object) -> Callable[[], None]:
        updates.set_result(on_update)
        return unsubscribe

    async def exercise() -> None:
        nonlocal updates
        updates = asyncio.get_running_loop().create_future()
        events = service.console_events(request, USER, NODE, "example")
        initial = asyncio.create_task(anext(events))
        publish = await asyncio.wait_for(updates, timeout=3)

        def update(*lines: str) -> None:
            snapshot = NodeConsoleStdoutSnapshot("example", "Example", "erin", lines, False, True)
            publish(ModWebConsoleStdoutUpdate(ConsoleConnection.LIVE, snapshot))

        def parse(event: str) -> ConsoleOutput:
            assert event.startswith("event: snapshot\n")
            return ConsoleOutput.model_validate_json(event.split("data: ", 1)[1])

        async with asyncio.timeout(3):
            update("first", "second")
            frame = parse(await initial)
            assert not frame.append and frame.lines == ("first", "second")
            update("first", "second", "second")
            frame = parse(await anext(events))
            assert frame.append and frame.lines == ("second",)
            update("second")
            frame = parse(await anext(events))
            assert not frame.append and frame.lines == ("second",)
            update("restart")
            frame = parse(await anext(events))
            assert not frame.append and frame.lines == ("restart",)
            level.return_value = Power_Level.visitor
            update("private")
            assert await anext(events) == "event: forbidden\ndata: {}\n\n"
            assert await anext(events, None) is None

    with (
        patch.object(service, "_user_level", return_value=Power_Level.user) as level,
        patch.object(service, "_require_http_user", return_value=USER),
        patch.object(service, "_create_remote_console_stdout_subscription", new=subscribe),
    ):
        asyncio.run(exercise())
    unsubscribe.assert_called_once_with()
