from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

import hikari

import authority_service
import config
import main
import restart_state
import rupdater
from _manager import AppStartBlocker, AppStartBlockerKind, App_Manager
from apps._app import App
from apps._config import AppResourcePointProfile, App_Config
from checks.app_manage_helpers import ManagedAppStub, managed_app
from maintenance import MaintenanceService
from mirror_models import MirrorProject
from relay_notices import BotLifecycleStage, RelayNoticeSeverity, render_system_notice_text
from restart_state import RestartKind
from restart_targets import RestartTarget


class _FakeApp(ManagedAppStub):
    _is_running: bool = False

    def check_running(self) -> bool:
        return self._is_running


def _build_fake_app(*, friendly: str, scope: str | None = None) -> _FakeApp:
    name = friendly.casefold().replace(" ", "_")
    cfg = App_Config(
        name=name,
        instance_key=name,
        friendly_name=friendly,
        directory=Path("."),
        apps_dir=Path("."),
        scope=scope or name.partition("_")[0],
    )
    cfg.resource_points = AppResourcePointProfile(
        running=config.ResourcePointSet(),
        startup=None,
    )
    return managed_app(_FakeApp, cfg)


def _build_resource_app(
    *,
    friendly: str,
    scope: str,
    running_cpu_points: int,
    startup_cpu_points: int,
    running_ram_points: int = 0,
    startup_ram_points: int | None = None,
) -> _FakeApp:
    app = _build_fake_app(friendly=friendly, scope=scope)
    app.cfg.resource_points = AppResourcePointProfile(
        running=config.ResourcePointSet(cpu_points=running_cpu_points, ram_points=running_ram_points),
        startup=config.ResourcePointSet(
            cpu_points=startup_cpu_points,
            ram_points=running_ram_points if startup_ram_points is None else startup_ram_points,
        ),
    )
    return app


class _SelectionManager(App_Manager):
    def __init__(
        self,
        *,
        auto_start_app_names: tuple[str, ...],
        app: App[App_Config] | None,
        error: Exception | None = None,
    ) -> None:
        super().__init__()
        self._auto_start_app_names = auto_start_app_names
        self._app = app
        self._error = error

    def consume_restart_auto_start_apps(self) -> tuple[str, ...]:
        if self._error is not None:
            raise self._error
        return self._auto_start_app_names

    def get(self, name: str) -> App[App_Config]:
        if self._app is None:
            raise LookupError(name)
        return self._app


class _LaunchManager(App_Manager):
    def __init__(self) -> None:
        super().__init__()
        self.launched: list[App[App_Config]] = []
        self._blockers_by_name: dict[str, AppStartBlocker | None] = {}
        self._errors_by_name: dict[str, Exception] = {}

    def set_blocker(self, app: App[App_Config], blocker: AppStartBlocker | None) -> None:
        self._blockers_by_name[app.name] = blocker

    def set_launch_error(self, app: App[App_Config], error: Exception) -> None:
        self._errors_by_name[app.name] = error

    def start_blocker(
        self,
        app: App[App_Config],
        *,
        include_current_activity: bool = True,
    ) -> AppStartBlocker | None:
        if app.name in self._blockers_by_name:
            return self._blockers_by_name[app.name]
        return super().start_blocker(app, include_current_activity=include_current_activity)

    async def launch(self, name: str | App[App_Config]) -> None:
        if isinstance(name, str):
            raise AssertionError("launch helper expected an app instance")
        error = self._errors_by_name.get(name.name)
        if error is not None:
            raise error
        self.launched.append(name)
        setattr(name, "_is_running", True)


@dataclass(frozen=True, slots=True)
class _FakeDisk:
    percent: int
    mountpoint_text: str


class _FakeStats:
    def __init__(self, *, disk: _FakeDisk | None = None) -> None:
        self._disk = disk
        self.paths: list[Path] = []

    def disk_for_path(self, path: Path) -> _FakeDisk | None:
        self.paths.append(path)
        return self._disk


class _FakeCleaner:
    def __init__(self, folders_to_clear: dict[Path, timedelta]) -> None:
        self.folders_to_clear = folders_to_clear
        self.calls: list[tuple[set[Path], timedelta]] = []

    def clear(self, paths: set[Path], threshold: timedelta | None = None) -> set[Path]:
        if threshold is None:
            raise AssertionError("cleanup helper should always pass a threshold")
        self.calls.append((paths, threshold))
        return set()


class RuntimeLoopTests(unittest.TestCase):
    def _provide_uvloop(self) -> asyncio.AbstractEventLoop:
        if os.name == "nt":
            self.skipTest("uvloop is not installed on Windows")
        import uvloop

        loop = uvloop.new_event_loop()
        self.addCleanup(loop.close)
        self.enterContext(patch.object(uvloop, "new_event_loop", return_value=loop))
        return loop

    def _check_portal_startup(self, expected_loop: asyncio.AbstractEventLoop | None = None) -> None:
        async def portal() -> None:
            name_cache.assert_called_once_with()
            if expected_loop is not None:
                self.assertIs(asyncio.get_running_loop(), expected_loop)

        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.PORTAL]),
            patch.object(config, "IS_SHUTTINGDOWN", False),
            patch.object(main.profile_service, "start"),
            patch.object(main, "Name_Cache") as name_cache,
            patch.object(main, "_run_portal", side_effect=portal) as run_portal,
        ):
            main._run()
        run_portal.assert_awaited_once_with()

    def test_portal_preloads_names_then_runs_on_uvloop_and_closes_it(self) -> None:
        loop = self._provide_uvloop()
        self._check_portal_startup(loop)
        self.assertTrue(loop.is_closed())

    def test_portal_preloads_names_with_the_default_runner(self) -> None:
        with patch.dict("sys.modules", {"uvloop": None}):
            self._check_portal_startup()

    def test_gateway_owns_uvloop_even_when_startup_fails(self) -> None:
        loop = self._provide_uvloop()
        bot = hikari.GatewayBot("MTIz.test.test", banner=None, logs=None, suppress_optimization_warning=True)

        async def fail_start(**_kwargs: object) -> None:
            self.assertIs(asyncio.get_running_loop(), loop)
            raise RuntimeError("Simulated gateway startup failure")

        with (
            patch.object(hikari.GatewayBot, "start", side_effect=fail_start),
            self.assertRaisesRegex(RuntimeError, "Simulated gateway startup failure"),
        ):
            main._run_gateway(bot)
        self.assertTrue(loop.is_closed())

    def test_missing_uvloop_preserves_the_default_runner(self) -> None:
        with patch.dict("sys.modules", {"uvloop": None}):
            self.assertIsNone(main._runtime_loop_factory())


class MainHelpersTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        config.Singleton._instances.pop(_SelectionManager, None)
        config.Singleton._instances.pop(_LaunchManager, None)

    async def _assert_command_reply(self, expected: str, *causes: Exception) -> None:
        ctx = Mock(spec=main.lightbulb.Context)
        ctx.command_data.qualified_name = "ops logs"
        failure = main.lightbulb.exceptions.ExecutionPipelineFailedException(
            [(Mock(), cause) for cause in causes], None, Mock(), ctx,
        )
        self.assertTrue(await main._handle_command_error(failure))
        ctx.respond.assert_awaited_once_with(expected)

    async def test_unexpected_command_errors_are_logged_and_get_one_public_reply(self) -> None:
        causes = [RuntimeError("private detail"), ValueError("second failure")]
        with self.assertLogs(main.log, level="ERROR") as logs:
            await self._assert_command_reply("The command failed. Try again later.", *causes)
        self.assertEqual([record.exc_info[1] for record in logs.records], causes)
        self.assertIn("ops logs", logs.output[0])

    async def test_blocked_commands_give_public_guidance_without_exception_text(self) -> None:
        await self._assert_command_reply(
            "Try again in 1s.\nAsk a bot admin for access to this command.",
            main.lightbulb.prefab.OnCooldown(0.1), PermissionError("private detail"),
        )

    async def test_activity_provider_failure_does_not_block_remaining_providers(self) -> None:
        bot = hikari.GatewayBot("MTIz.test.test", banner=None, logs=None, suppress_optimization_warning=True)
        client = main.lightbulb.client_from_app(bot)
        self.addAsyncCleanup(client.di.close)
        registry = client.di.registry_for(main.lightbulb.di.Contexts.DEFAULT)
        registry.register_value(main.Stats_System, Mock(spec=main.Stats_System, ram=Mock()))
        registry.register_value(App_Manager, Mock(spec=App_Manager))
        errors: list[str] = []
        with (
            patch.object(main.Activity_Manager, "_load_activity_settings", return_value=config.DiscordActivitySettings()),
            patch.object(main.Provider_CPU, "__init__", side_effect=RuntimeError("CPU unavailable")),
            self.assertLogs(main.log, level="ERROR"),
        ):
            activity = await main._register_activity_manager(client, bot, errors)

        self.assertEqual(errors, ["CPU unavailable"])
        self.assertEqual(
            list(activity.providers), [main.Provider_RAM, main.Provider_Player, main.Provider_Process, main.Provider_DISK],
        )
        async with client.di.enter_context(main.lightbulb.di.Contexts.DEFAULT) as ctx:
            self.assertIs(await ctx.get(main.Activity_Manager), activity)

    def test_consume_restart_auto_launch_selection_returns_scheduled_notice(self) -> None:
        auto_app = _build_fake_app(friendly="Minecraft Alpha")
        manager = _SelectionManager(auto_start_app_names=("minecraft_alpha",), app=auto_app)

        selection = main._consume_restart_auto_launch_selection(manager)

        self.assertEqual(selection.apps, (auto_app,))
        self.assertEqual(selection.error_lines, ())
        self.assertEqual(selection.started_notice_lines, ("\tAuto-Launch Scheduled: Minecraft Alpha",))

    def test_consume_restart_auto_launch_selection_returns_error_text(self) -> None:
        manager = _SelectionManager(
            auto_start_app_names=("minecraft_alpha",),
            app=None,
            error=LookupError("unknown app"),
        )

        selection = main._consume_restart_auto_launch_selection(manager)

        self.assertEqual(selection.apps, ())
        self.assertEqual(selection.error_lines, ("unknown app",))
        self.assertEqual(selection.started_notice_lines, ())

    async def _start_services(self, server: main.AuthorityServer, manager: App_Manager) -> main.RestartAutoLaunchSelection:
        async with main._start_node_services(
            authority_server=server, node_api_server=Mock(spec=main.NodeApiHttpService), app_manager=manager,
            bot=Mock(spec=hikari.GatewayBot), activity_manager=Mock(spec=main.Activity_Manager), acl=Mock(spec=main.Access_Control),
        ) as selection:
            return selection

    async def test_authority_passes_readiness_while_game_restoration_is_waiting(self) -> None:
        game = _build_fake_app(friendly="Minecraft Alpha")
        manager = _SelectionManager(auto_start_app_names=(game.name,), app=game)
        server = main.AuthorityServer(Mock(spec=main.Name_Cache))
        initializing, initialized = asyncio.Event(), asyncio.Event()
        launching, ready = asyncio.Event(), asyncio.Event()

        async def post_init(*_: object) -> None:
            initializing.set()
            await initialized.wait()

        async def launch(app: main.ManagedApp) -> None:
            self.assertIs(app, game)
            launching.set()
            await ready.wait()

        with (
            TemporaryDirectory() as directory,
            patch.object(restart_state, "PROCESS_RESTART_STATE_PATH", Path(directory) / "started"),
            patch.object(restart_state, "PENDING_PROCESS_RESTART_KIND_PATH", Path(directory) / "restart"),
            patch.object(rupdater, "PENDING_PROCESS_RESTART_KIND_PATH", restart_state.PENDING_PROCESS_RESTART_KIND_PATH),
            patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 2),
            patch.dict(vars(config), {
                "DATA_AUTHORITY_SERVER_ENABLED": True,
                "DATA_AUTHORITY_MODE": config.DataAuthorityMode.LOCAL,
                "DATA_AUTHORITY_ENDPOINT": config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=80),
                "DATA_AUTHORITY_SERVER_BINDING": config.AuthorityServerBinding(host="127.0.0.1", port=0),
                "DATA_AUTHORITY_TOKEN": "test-token",
            }),
            patch.object(manager, "post_init", side_effect=post_init),
            patch.object(manager, "launch", side_effect=launch) as restore,
        ):
            restart_state.mark_pending_process_restart(RestartKind.UPDATE_BOT)
            try:
                async with asyncio.TaskGroup() as tasks:
                    startup = tasks.create_task(self._start_services(server, manager))
                    await asyncio.wait_for(initializing.wait(), timeout=2)
                    assert server._runner is not None
                    address = cast(tuple[str, int], server._runner.addresses[0])
                    config.DATA_AUTHORITY_ENDPOINT = config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=address[1])
                    await asyncio.to_thread(rupdater.wait_for_authority_ready)
                    initialized.set()
                    await asyncio.wait_for(launching.wait(), timeout=2)
                    await asyncio.to_thread(rupdater.wait_for_authority_ready)
                    self.assertFalse(startup.done())
                    ready.set()
                self.assertEqual(startup.result(), main.RestartAutoLaunchSelection(apps=(game,)))
                restore.assert_awaited_once_with(game)
            finally:
                await server.stop()

    async def test_aborted_startup_closes_authority_and_keeps_restore_selection(self) -> None:
        game = _build_fake_app(friendly="Minecraft Alpha")
        manager = _SelectionManager(auto_start_app_names=(game.name,), app=game)
        for error in (OSError("bind failed"), RuntimeError("setup failed"), asyncio.CancelledError()):
            server = Mock(spec=main.AuthorityServer)
            with (
                self.subTest(error=error),
                patch.object(main, "record_process_start") as started,
                patch.object(manager, "consume_restart_auto_start_apps") as consume,
                patch.object(manager, "post_init") as post_init,
            ):
                if isinstance(error, OSError):
                    server.start.side_effect = error
                else:
                    post_init.side_effect = error
                with self.assertRaises(type(error)) as raised:
                    await self._start_services(server, manager)
                self.assertIs(raised.exception, error)
                self.assertEqual(started.called, post_init.called)
                server.stop.assert_awaited_once_with()
                consume.assert_not_called()

    async def test_game_failure_reaches_the_notice_without_aborting_startup(self) -> None:
        game = _build_fake_app(friendly="Minecraft Alpha")
        manager = _SelectionManager(auto_start_app_names=(game.name,), app=game)
        server = Mock(spec=main.AuthorityServer)
        server.start.return_value = False
        with (
            patch.object(main, "record_process_start"),
            patch.object(manager, "post_init"),
            patch.object(manager, "launch", side_effect=RuntimeError("launch failed")),
            self.assertLogs(main.log, "ERROR"),
        ):
            selection = await self._start_services(server, manager)
        self.assertEqual(selection, main.RestartAutoLaunchSelection(apps=(game,), error_lines=("launch failed",)))
        server.stop.assert_not_awaited()

    def test_build_startup_notice_renders_existing_lines(self) -> None:
        auto_app = _build_fake_app(friendly="Minecraft Alpha")
        auto_launch = main.RestartAutoLaunchSelection(apps=(auto_app,))

        with patch.object(config, "IS_DEBUG", False):
            notice = main._build_startup_notice(
                auto_launch=auto_launch,
                startup_disabled_lines=("Auto-disabled: BeamMP (missing file)",),
                error_lines=("unknown app",),
            )

        self.assertEqual(notice.stage, BotLifecycleStage.STARTED)
        self.assertEqual(notice.severity, RelayNoticeSeverity.WARNING)
        self.assertEqual(
            render_system_notice_text(notice),
            "Started\n\tAuto-Launch Scheduled: Minecraft Alpha\nAuto-disabled: BeamMP (missing file)\nunknown app",
        )

    def test_build_shutdown_notice_renders_uptime(self) -> None:
        notice = main._build_shutdown_notice(
            started_at=datetime.fromisoformat("2026-06-05T12:00:00"),
            now=datetime.fromisoformat("2026-06-05T13:02:03"),
        )

        self.assertEqual(notice.stage, BotLifecycleStage.STOPPING)
        self.assertEqual(render_system_notice_text(notice), "Shutting Down; uptime: 1h 2m 3s")

    async def test_launch_restart_auto_app_waits_then_launches(self) -> None:
        auto_app = _build_fake_app(friendly="Minecraft Alpha")
        manager = _LaunchManager()

        with patch("main.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await main._launch_restart_auto_apps(manager, (auto_app,), delay_seconds=3.5)

        sleep_mock.assert_awaited_once_with(3.5)
        self.assertEqual(manager.launched, [auto_app])

    async def test_launch_restart_auto_apps_skips_existing_running_app_and_continues(self) -> None:
        running_app = _build_fake_app(friendly="Minecraft Alpha")
        queued_app = _build_fake_app(friendly="Factorio Lab")
        manager = _LaunchManager()
        manager.set_blocker(
            running_app,
            AppStartBlocker(
                kind=AppStartBlockerKind.ALREADY_RUNNING,
                message=f"{running_app.friendly} is already running.",
            ),
        )

        await main._launch_restart_auto_apps(manager, (running_app, queued_app), delay_seconds=0.0)

        self.assertEqual(manager.launched, [queued_app])

    async def test_launch_restart_auto_apps_tries_later_apps_before_raising_blockers(self) -> None:
        blocked_app = _build_fake_app(friendly="Minecraft Alpha")
        launchable_app = _build_fake_app(friendly="Factorio Lab")
        manager = _LaunchManager()
        manager.set_blocker(
            blocked_app,
            AppStartBlocker(
                kind=AppStartBlockerKind.CPU_POINTS,
                message="Cannot start Minecraft Alpha; node `test` has insufficient CPU points (required 5, available 0).",
                required_points=5,
                available_points=0,
            ),
        )

        with self.assertRaisesRegex(RuntimeError, "Cannot start Minecraft Alpha; node `test` has insufficient CPU points"):
            await main._launch_restart_auto_apps(manager, (blocked_app, launchable_app), delay_seconds=0.0)

        self.assertEqual(manager.launched, [launchable_app])

    async def test_launch_restart_auto_apps_uses_feasible_resource_order(self) -> None:
        app_a = _build_resource_app(
            friendly="App Alpha",
            scope="alpha",
            running_cpu_points=2,
            startup_cpu_points=3,
        )
        app_b = _build_resource_app(
            friendly="App Beta",
            scope="beta",
            running_cpu_points=2,
            startup_cpu_points=4,
        )
        manager = _LaunchManager()
        manager.apps = {app_a.name: app_a, app_b.name: app_b}
        manager._load_bot_configuration = Mock(
            return_value=config.BotConfiguration(
                node_capacity=config.NodeCapacityProfile(
                    cpu_points_total=5,
                    ram_points_total=5,
                    cpu_points_reserved=0,
                    ram_points_reserved=0,
                )
            )
        )

        await main._launch_restart_auto_apps(manager, (app_a, app_b), delay_seconds=0.0)

        self.assertEqual(manager.launched, [app_b, app_a])

    def test_restart_auto_launch_plan_rejects_port_conflicts(self) -> None:
        candidate = _build_fake_app(friendly="Minecraft Alpha")
        active = _build_fake_app(friendly="Factorio Lab")
        manager = _LaunchManager()
        manager.listening_port_conflict = Mock(return_value=object())  # type: ignore[method-assign]

        fits = main._restart_auto_launch_fits_after_ready(
            manager,
            candidate,
            active_apps=(active,),
        )

        self.assertFalse(fits)
        manager.listening_port_conflict.assert_called_once_with(candidate, other_apps=(active,))

    def test_clear_managed_files_once_skips_when_service_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            cleaner = _FakeCleaner({folder: timedelta(hours=1)})
            stats = _FakeStats()
            profile = config.BotProfileConfig(
                name=config.BotProfileName.YUKI,
                command_groups=(),
                services=frozenset(),
            )

            main._clear_managed_files_once(cleaner, stats, profile=profile)

        self.assertEqual(cleaner.calls, [])
        self.assertEqual(stats.paths, [])

    def test_clear_managed_files_once_uses_configured_thresholds(self) -> None:
        with TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            uploads = base / "uploads"
            zips = base / "zips"
            uploads.mkdir()
            zips.mkdir()
            upload_file = uploads / "a.txt"
            zip_file = zips / "b.zip"
            upload_file.write_text("upload", encoding="utf-8")
            zip_file.write_text("zip", encoding="utf-8")
            cleaner = _FakeCleaner(
                {
                    uploads: timedelta(hours=1),
                    zips: timedelta(hours=2),
                }
            )
            stats = _FakeStats()

            main._clear_managed_files_once(cleaner, stats, profile=config.BOT_PROFILES[config.BotProfileName.YUKI])

        self.assertEqual(
            cleaner.calls,
            [
                ({upload_file}, timedelta(hours=1)),
                ({zip_file}, timedelta(hours=2)),
            ],
        )
        self.assertEqual(stats.paths, [uploads, zips])

    async def test_refresh_portal_remote_state_reloads_acl_and_bot_registry(self) -> None:
        acl = Mock()

        async def _run_in_thread(func, *args):
            return func(*args)

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch("main.run_blocking", side_effect=_run_in_thread) as run_blocking_mock,
            patch.object(authority_service, "fetch_remote_bot_registry") as fetch_remote_bot_registry,
        ):
            await main._refresh_portal_remote_state(acl)

        self.assertEqual(
            run_blocking_mock.call_args_list,
            [call(acl.reload), call(fetch_remote_bot_registry)],
        )
        acl.reload.assert_called_once_with()
        fetch_remote_bot_registry.assert_called_once_with()

    async def test_refresh_portal_remote_state_skips_when_not_remote(self) -> None:
        acl = Mock()

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL),
            patch("main.run_blocking", new=AsyncMock()) as run_blocking_mock,
        ):
            await main._refresh_portal_remote_state(acl)

        run_blocking_mock.assert_not_awaited()

    async def test_portal_mirror_sync_loop_checks_one_due_project_per_tick(self) -> None:
        stop_event = asyncio.Event()
        result = main.MirrorAutoSyncResult(
            project_id="example",
            outcome=main.MirrorAutoSyncOutcome.UNCHANGED,
            project=cast(MirrorProject, Mock(status_detail="Revision is already published.")),
        )
        mirrors = Mock()
        mirrors.sync_next_due_git_project.return_value = result

        async def run_in_thread(function: Callable[[], object]) -> object:
            self.assertIs(function, mirrors.sync_next_due_git_project)
            stop_event.set()
            return function()

        with patch("main.run_blocking", side_effect=run_in_thread):
            await main._portal_mirror_sync_loop(
                mirrors=cast(main.MirrorService, mirrors),
                stop_event=stop_event,
                interval_seconds=0.01,
            )

        mirrors.sync_next_due_git_project.assert_called_once_with()

    async def test_portal_maintenance_skips_failed_configuration_reload(self) -> None:
        stop_event = asyncio.Event()
        maintenance = Mock(spec=MaintenanceService)
        maintenance.reload.side_effect = (False, True)
        maintenance.due_restart_targets.return_value = (RestartTarget.BOT,)
        on_restart = Mock(side_effect=lambda _: stop_event.set())

        await main._portal_maintenance_restart_loop(
            maintenance=maintenance,
            stop_event=stop_event,
            on_restart=on_restart,
            interval_seconds=0,
        )

        self.assertEqual(maintenance.reload.call_count, 2)
        maintenance.due_restart_targets.assert_called_once()
        maintenance.mark_triggered.assert_called_once()
        on_restart.assert_called_once_with(RestartKind.SCHEDULED_BOT)

    async def test_portal_maintenance_retries_after_state_write_failure(self) -> None:
        stop_event = asyncio.Event()
        maintenance = Mock(spec=MaintenanceService)
        maintenance.reload.return_value = True
        maintenance.due_restart_targets.return_value = (RestartTarget.BOT,)
        maintenance.mark_triggered.side_effect = (OSError("State file is temporarily unavailable"), None)
        on_restart = Mock(side_effect=lambda _: stop_event.set())

        with self.assertLogs("system", level="ERROR") as logs:
            await main._portal_maintenance_restart_loop(
                maintenance=maintenance,
                stop_event=stop_event,
                on_restart=on_restart,
                interval_seconds=0,
            )

        self.assertEqual(maintenance.mark_triggered.call_count, 2)
        self.assertIn("Portal maintenance restart cycle failed", logs.output[0])
        on_restart.assert_called_once_with(RestartKind.SCHEDULED_BOT)

    async def test_portal_maintenance_propagates_cancellation(self) -> None:
        maintenance = Mock(spec=MaintenanceService)
        maintenance.reload.side_effect = asyncio.CancelledError
        on_restart = Mock()

        with self.assertRaises(asyncio.CancelledError):
            await main._portal_maintenance_restart_loop(
                maintenance=maintenance,
                stop_event=asyncio.Event(),
                on_restart=on_restart,
                interval_seconds=0,
            )

        on_restart.assert_not_called()

    async def test_portal_closes_after_background_failure(self) -> None:
        mod_web = Mock(start=AsyncMock(), stop=AsyncMock())
        loop = asyncio.get_running_loop()
        with (
            patch.object(main, "record_process_start"),
            patch("main.Access_Control"),
            patch("main.ModWebService", return_value=mod_web),
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL),
            patch.object(config, "mirror_hosting_enabled", return_value=False),
            patch("main._portal_maintenance_restart_loop", side_effect=RuntimeError("scheduler failed")),
            patch.object(loop, "add_signal_handler") as install,
            patch.object(loop, "remove_signal_handler") as remove,
            self.assertRaises(ExceptionGroup) as raised,
        ):
            await asyncio.wait_for(main._run_portal(), timeout=2)

        self.assertIsInstance(raised.exception.exceptions[0], RuntimeError)
        self.assertEqual(str(raised.exception.exceptions[0]), "scheduler failed")
        self.assertCountEqual(
            [call.args[0] for call in install.call_args_list], [call.args[0] for call in remove.call_args_list],
        )
        mod_web.stop.assert_awaited_once_with()

    async def test_portal_process_action_signals_the_active_launcher(self) -> None:
        for enabled, code in (("0", 1), ("1", restart_state.DEV_CLUSTER_RESTART_EXIT_CODE)):
            with self.subTest(code=code), patch.dict(os.environ, {restart_state.DEV_CLUSTER_RESTART_ENV: enabled}):
                await self._assert_portal_restart_exit(code)

    async def _assert_portal_restart_exit(self, code: int) -> None:
        restart_handler: Callable[[main.NodeSystemAction, bool, bool], None] = Mock()
        mod_web = Mock()

        def _set_restart_handler(handler: Callable[[main.NodeSystemAction, bool, bool], None]) -> None:
            nonlocal restart_handler
            restart_handler = handler

        async def _start(*, acl: object) -> None:
            del acl
            restart_handler(main.NodeSystemAction.RESTART_PROCESS, True, False)

        mod_web.set_system_action_handler.side_effect = _set_restart_handler
        mod_web.start = AsyncMock(side_effect=_start)
        mod_web.stop = AsyncMock()

        with (
            patch.object(main, "record_process_start"),
            patch("main.Access_Control", return_value=Mock()),
            patch("main.ModWebService", return_value=mod_web),
            patch("main.mark_pending_process_restart_if_missing"),
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL),
            patch.object(config, "IS_RESTARTING", False),
        ):
            with self.assertRaises(SystemExit) as raised:
                await main._run_portal()

            self.assertEqual(raised.exception.code, code)
            self.assertTrue(config.IS_RESTARTING)

        mod_web.stop.assert_awaited_once_with()

    def test_clear_managed_files_once_shortens_threshold_when_debug_disk_is_full(self) -> None:
        with TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            target = folder / "stale.txt"
            target.write_text("stale", encoding="utf-8")
            cleaner = _FakeCleaner({folder: timedelta(hours=1)})
            stats = _FakeStats(disk=_FakeDisk(percent=91, mountpoint_text="/opt/yukibot"))

            with patch.object(config, "IS_DEBUG", True):
                main._clear_managed_files_once(cleaner, stats, profile=config.BOT_PROFILES[config.BotProfileName.YUKI])

        self.assertEqual(cleaner.calls, [({target}, timedelta(seconds=1))])
        self.assertEqual(stats.paths, [folder])
