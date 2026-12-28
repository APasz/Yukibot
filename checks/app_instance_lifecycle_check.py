import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, Mock, create_autospec

import hikari
import pytest

import config
from _discord import DC_Relay
from _manager import App_Manager
from apps._admission import AppStartBlockerKind
from apps._config import App_Config
from apps._installation_models import AppInstanceCreateRequest
from apps._instances import AppInstanceStore
from apps._updater import AppUpdateState, AppUpdateStatus
from checks.app_manage_helpers import ManagedAppStub, _build_dummy_app, managed_app


@pytest.fixture
def instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[App_Manager, ManagedAppStub]:
    scope_path = tmp_path / "apps" / "demo"
    scope_path.mkdir(parents=True)
    (scope_path / "__init__.py").touch()
    directory = tmp_path / "games" / "demo-alpha"
    directory.mkdir(parents=True)
    store = AppInstanceStore(scope_path / "instances.json")
    store.add("alpha", {"friendly_name": "Demo", "directory": str(directory)})
    cfg = App_Config(
        name="demo_alpha",
        scope="demo",
        instance_key="alpha",
        friendly_name="Demo",
        directory=directory,
        apps_dir=scope_path,
    )
    app = managed_app(ManagedAppStub, cfg)
    monkeypatch.setattr(app, "post_init", AsyncMock())
    monkeypatch.setattr(app, "deregister_activity_providers", Mock())
    monkeypatch.setattr(app, "set_instance_config_change_handler", Mock())
    manager = object.__new__(App_Manager)
    App_Manager.__init__(manager)
    manager.bot = Mock(spec=hikari.GatewayBot)
    manager._bot_configuration_path = tmp_path / "configuration.json"
    monkeypatch.setattr(
        manager, "_load_scope_types", Mock(return_value=(ManagedAppStub, App_Config))
    )
    monkeypatch.setattr(manager, "_instantiate_app", Mock(return_value=app))
    monkeypatch.setattr(manager, "dump_enabled", Mock())
    monkeypatch.setattr(DC_Relay, "bind_app_channel", Mock())
    monkeypatch.setattr(DC_Relay, "unregister_app", Mock())
    monkeypatch.setattr(config, "APP_PATH", directory.parent)
    monkeypatch.chdir(tmp_path)
    return manager, app


def _bot(manager: App_Manager) -> hikari.GatewayBot:
    assert manager.bot is not None
    return manager.bot


def _recorded(method: Callable[..., object]) -> Mock:
    assert isinstance(method, Mock)
    return method


def _assert_bindings_released(app: ManagedAppStub) -> None:
    _recorded(app.deregister_activity_providers).assert_called_once_with()
    _recorded(app.set_instance_config_change_handler).assert_called_once_with(None)


@pytest.mark.parametrize("force", (False, True))
def test_dashboard_restart_keeps_pollers_on_the_bot_runtime_loop(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
    force: bool,
) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    manager._register_lookup_aliases(app.name, app)
    monkeypatch.setattr(manager, "load_apps", AsyncMock())
    monkeypatch.setattr(manager, "monitor_apps", AsyncMock())
    monkeypatch.setattr(
        manager, "discord_settings", Mock(return_value=Mock(activity=object()))
    )
    monkeypatch.setattr(manager, "_notify_app_lifecycle", Mock())
    lifecycle_loops: list[asyncio.AbstractEventLoop] = []

    async def exercise() -> None:
        owner_loop = asyncio.get_running_loop()
        await manager.post_init(Mock(), Mock())
        assert manager._update_task is not None
        await manager._update_task
        running = False
        refresh = asyncio.Event()
        poller: asyncio.Task[None] | None = None

        async def poll() -> None:
            await refresh.wait()

        async def start() -> bool:
            nonlocal running, poller
            lifecycle_loops.append(asyncio.get_running_loop())
            running = True
            poller = asyncio.create_task(poll())
            await asyncio.sleep(0)
            return True

        async def stop() -> bool:
            nonlocal running
            lifecycle_loops.append(asyncio.get_running_loop())
            running = False
            assert poller is not None
            poller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await poller
            return True

        monkeypatch.setattr(app, "check_running", lambda: running)
        monkeypatch.setattr(app, "start", start)
        monkeypatch.setattr(app, "stop", stop)
        monkeypatch.setattr(app, "kill", stop)
        shutdown = manager.kill if force else manager.end

        async def restart_from_dashboard() -> None:
            assert asyncio.get_running_loop() is not owner_loop
            assert await shutdown(app.name) == {app.name.title()}
            await manager.launch(app)

        await manager.launch(app)
        try:
            async with asyncio.timeout(2):
                await asyncio.to_thread(asyncio.run, restart_from_dashboard())
            assert poller is not None
            assert not poller.done()
            assert poller.get_loop() is owner_loop
            assert lifecycle_loops == [owner_loop] * 3
        finally:
            await shutdown(app.name)

    asyncio.run(exercise())


def test_running_update_excludes_launch_and_removal(instance: tuple[App_Manager, ManagedAppStub]) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    status = AppUpdateStatus(state=AppUpdateState.RUNNING, summary="Updating")
    app.updater = Mock(status=Mock(return_value=status))
    blocker = manager.start_blocker(app)
    assert blocker is not None and blocker.kind is AppStartBlockerKind.UPDATING
    with pytest.raises(RuntimeError, match="updating"):
        asyncio.run(manager.launch(app))
    with pytest.raises(RuntimeError, match="updating"):
        asyncio.run(manager.delete_instance(app))
    with pytest.raises(RuntimeError, match="updating"), manager.instance_maintenance(app):
        pytest.fail("An updating instance cannot be reserved for maintenance.")
    assert manager.apps[app.name] is app
    assert app.directory.exists()


def test_interrupted_update_blocks_launch_across_node_restarts(
    instance: tuple[App_Manager, ManagedAppStub],
) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    app.update_guard.begin()
    # Reconstruct from disk, with no updater or in-memory attempt left.
    app._update_guard = None
    blocker = manager.start_blocker(app)
    assert blocker is not None and blocker.kind is AppStartBlockerKind.UPDATE_REQUIRED
    assert app.name in manager._admission.summary().blocked_ids
    with pytest.raises(RuntimeError, match="Run Update"):
        asyncio.run(manager.launch(app))
    with manager.instance_maintenance(app):
        app.update_guard.clear()
    app._update_guard = None
    assert manager.start_blocker(app) is None


def test_dashboard_launch_propagates_runtime_errors_and_cancellation(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance

    async def exercise() -> None:
        owner_loop = asyncio.get_running_loop()
        manager._runtime_loop = owner_loop
        started = asyncio.Event()
        cleanup_started = asyncio.Event()
        finish_cleanup = asyncio.Event()
        cancelled = asyncio.Event()

        async def fail_start() -> bool:
            raise ValueError("invalid launch configuration")

        async def block_start() -> bool:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleanup_started.set()
                await finish_cleanup.wait()
                cancelled.set()
            return True

        async def from_dashboard(operation: Callable[[], Awaitable[None]]) -> None:
            await asyncio.to_thread(lambda: asyncio.run(operation()))

        monkeypatch.setattr(app, "start", fail_start)
        with pytest.raises(ValueError, match="invalid launch configuration"):
            await from_dashboard(lambda: manager.launch(app))

        monkeypatch.setattr(app, "start", block_start)

        async def cancel_launch() -> None:
            task = asyncio.create_task(manager.launch(app))
            while not started.is_set():
                await asyncio.sleep(0)
            task.cancel()
            try:
                while not cleanup_started.is_set():
                    await asyncio.sleep(0)
                assert not task.done()
                assert app.name.casefold() in manager._pending_start_names
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
            finally:
                owner_loop.call_soon_threadsafe(finish_cleanup.set)
            with pytest.raises(asyncio.CancelledError):
                await task
            assert cancelled.is_set()
            assert manager._pending_start_names == set()

        async with asyncio.timeout(2):
            await from_dashboard(cancel_launch)
            await cancelled.wait()
        assert manager._pending_start_names == set()

    asyncio.run(exercise())


def test_concurrent_load_cannot_replace_an_initialising_instance(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance

    async def exercise() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        first_call = True

        async def post_init() -> None:
            nonlocal first_call
            if first_call:
                first_call = False
                entered.set()
                await release.wait()

        monkeypatch.setattr(app, "post_init", post_init)
        first = asyncio.create_task(
            manager.load_instance(scope="demo", instance_key="alpha")
        )
        await entered.wait()
        try:
            with pytest.raises(RuntimeError, match="in progress"):
                await manager.load_instance(scope="demo", instance_key="alpha")
            with pytest.raises(RuntimeError, match="in progress"):
                manager.discard_unloaded_instance(scope="demo", instance_key="alpha")
        finally:
            release.set()
            assert await first is app
        assert manager.apps == {app.name: app}

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "error", (RuntimeError("setup failed"), asyncio.CancelledError())
)
def test_failed_load_cleans_bindings_and_allows_retry(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    manager, app = instance
    monkeypatch.setattr(app, "post_init", AsyncMock(side_effect=error))
    with pytest.raises(type(error)):
        asyncio.run(manager.load_instance(scope="demo", instance_key="alpha"))
    assert manager.apps == {}
    _assert_bindings_released(app)
    monkeypatch.setattr(app, "post_init", AsyncMock())
    assert asyncio.run(manager.load_instance(scope="demo", instance_key="alpha")) is app


def test_deleting_instance_cannot_be_recreated_or_restarted_during_removal(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    manager._register_lookup_aliases(app.name, app)

    async def exercise() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def remove(directory: Path) -> bool:
            entered.set()
            await release.wait()
            directory.rmdir()
            return False

        monkeypatch.setattr(
            manager, "_remove_directory_with_deferred_cancellation", remove
        )
        deletion = asyncio.create_task(manager.delete_instance(app))
        await entered.wait()
        request = AppInstanceCreateRequest(
            scope="demo",
            instance_key="ALPHA",
            friendly_name="Replacement",
            subfolder="demo-alpha",
        )
        try:
            for action in (manager.prepare_instance_creation, manager.create_instance):
                with pytest.raises(RuntimeError, match="in progress"):
                    action(request)
            with pytest.raises(RuntimeError, match="in progress"):
                await manager.launch(app)
            with pytest.raises(ValueError, match="No such app"):
                manager.get(app.name)
        finally:
            release.set()
            await deletion
        assert manager.apps == {}

    asyncio.run(exercise())


def test_installation_rejects_symlink_resolving_to_the_app_root(
    instance: tuple[App_Manager, ManagedAppStub],
) -> None:
    manager, app = instance
    (app.directory.parent / "root-alias").symlink_to(
        app.directory.parent, target_is_directory=True
    )
    with pytest.raises(ValueError, match="beneath DIR_APP"):
        manager.prepare_instance_creation(
            AppInstanceCreateRequest(
                scope="demo",
                instance_key="beta",
                friendly_name="Demo Beta",
                subfolder="root-alias",
            )
        )


def test_cleanup_failure_preserves_setup_error_and_releases_other_bindings(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    monkeypatch.setattr(
        app, "post_init", AsyncMock(side_effect=ValueError("setup failed"))
    )
    monkeypatch.setattr(
        app,
        "deregister_activity_providers",
        Mock(side_effect=OSError("cleanup failed")),
    )
    with pytest.raises(ValueError, match="setup failed"):
        asyncio.run(manager.load_instance(scope="demo", instance_key="alpha"))
    _recorded(app.set_instance_config_change_handler).assert_called_once_with(None)
    _recorded(DC_Relay.unregister_app).assert_called_once_with(app)


def test_relay_setup_failure_unwinds_constructor_bindings(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    manager.activity_manager = Mock()
    monkeypatch.setattr(
        manager, "_apply_relay_channel", Mock(side_effect=OSError("relay setup failed"))
    )
    with pytest.raises(OSError, match="relay setup failed"):
        App_Manager._instantiate_app(
            manager, bot=_bot(manager), app_cls=create_autospec(ManagedAppStub, return_value=app), cfg=app.cfg
        )
    _recorded(app.deregister_activity_providers).assert_called_once_with()
    _recorded(app.set_instance_config_change_handler).assert_called_with(None)
    _recorded(DC_Relay.unregister_app).assert_called_once_with(app)


def test_bulk_load_releases_bindings_when_metadata_sync_fails(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    monkeypatch.setattr(
        manager,
        "_sync_app_instance_config",
        Mock(side_effect=OSError("metadata failure")),
    )
    asyncio.run(manager.load_apps(_bot(manager)))
    assert manager.apps == {}
    _assert_bindings_released(app)


def test_bulk_load_releases_bindings_when_post_init_fails(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    monkeypatch.setattr(
        app, "post_init", AsyncMock(side_effect=RuntimeError("post-init failure"))
    )
    with pytest.raises(RuntimeError, match="post-init failure"):
        asyncio.run(manager.load_apps(_bot(manager)))
    assert manager.apps == {}
    _assert_bindings_released(app)


@pytest.mark.parametrize("bulk", (False, True))
@pytest.mark.parametrize("stage", ("relay", "aliases", "dump"))
def test_failed_publication_rolls_back_management_and_bindings(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
    bulk: bool,
    stage: str,
) -> None:
    manager, app = instance
    original_apps = manager.apps

    def fail_aliases(_name: str, _app: ManagedAppStub) -> None:
        manager._lookup["partial-alias"] = app.name
        raise OSError("publication failure")

    if stage == "relay":
        monkeypatch.setattr(
            DC_Relay,
            "bind_app_channel",
            Mock(side_effect=OSError("publication failure")),
        )
    elif stage == "aliases":
        monkeypatch.setattr(manager, "_register_lookup_aliases", fail_aliases)
    else:
        monkeypatch.setattr(
            manager, "dump_enabled", Mock(side_effect=OSError("publication failure"))
        )
    with pytest.raises(OSError, match="publication failure"):
        asyncio.run(
            manager.load_apps(_bot(manager))
            if bulk
            else manager.load_instance(scope="demo", instance_key="alpha")
        )
    assert manager.apps is original_apps
    assert manager.apps == {}
    assert manager._lookup == {}
    _assert_bindings_released(app)


@pytest.mark.parametrize("failure", ("providers", "restart"))
def test_deletion_finishes_bookkeeping_after_cleanup_failure(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    manager._register_lookup_aliases(app.name, app)
    manager._notified_runtime_fault_names.add(app.name.casefold())
    manager._reserved_port_claims_by_name()[app.name.casefold()] = ()
    remove_restart = Mock(
        side_effect=OSError("cleanup failure") if failure == "restart" else None
    )
    monkeypatch.setattr(manager, "_remove_restart_auto_start_app", remove_restart)
    if failure == "providers":
        monkeypatch.setattr(
            app,
            "deregister_activity_providers",
            Mock(side_effect=OSError("cleanup failure")),
        )
    with pytest.raises(OSError, match="cleanup failure"):
        asyncio.run(manager.delete_instance(app))
    assert not app.directory.exists()
    assert AppInstanceStore(app.file_instances).read() == {}
    assert app.name not in manager._lookup.values()
    assert manager._reserved_port_claims_by_name() == {}
    assert manager._notified_runtime_fault_names == set()
    remove_restart.assert_called_once_with(app.name)
    _recorded(manager.dump_enabled).assert_called_once_with()


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("name", "another_instance"),
        ("scope", "other"),
        ("instance_key", "beta"),
        ("apps_dir", "apps/other"),
    ),
)
def test_instance_document_cannot_override_managed_identity(
    instance: tuple[App_Manager, ManagedAppStub],
    field: str,
    value: str,
) -> None:
    manager, app = instance
    with pytest.raises(ValueError, match="managed identity"):
        manager._build_app_config(
            scope="demo",
            scope_path=app.cfg.apps_dir,
            cfg_cls=App_Config,
            instance_key="alpha",
            raw_cfg={"directory": str(app.directory), field: value},
        )


def test_cloning_a_template_drops_its_managed_identity(
    instance: tuple[App_Manager, ManagedAppStub],
) -> None:
    manager, app = instance
    store = AppInstanceStore(app.file_instances)
    store.update(
        "alpha",
        {
            "name": app.name,
            "scope": app.scope,
            "instance_key": "alpha",
            "apps_dir": str(app.cfg.apps_dir),
        },
    )
    manager.create_instance(
        AppInstanceCreateRequest(
            scope="demo",
            instance_key="beta",
            friendly_name="Demo Beta",
            subfolder="demo-beta",
        )
    )
    payload = store.instance("beta")
    assert not {"name", "scope", "instance_key", "apps_dir"}.intersection(payload)


def test_enabled_dump_failure_keeps_previous_file(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manager, app = instance
    manager.apps[app.name] = app
    pointer = tmp_path / "enabled.txt"
    pointer.write_text("previous contents")
    monkeypatch.setattr(config, "ENABLED_DUMP_FILE", pointer)
    monkeypatch.setattr(
        Path, "replace", Mock(side_effect=OSError("dump replacement failed"))
    )
    with pytest.raises(OSError, match="dump replacement failed"):
        App_Manager.dump_enabled(manager)
    assert pointer.read_text() == "previous contents"


def test_cancellation_during_bulk_failure_cleanup_waits_and_releases_bindings(
    instance: tuple[App_Manager, ManagedAppStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, app = instance
    other = Mock(spec=ManagedAppStub)
    other.name = "demo_beta"
    AppInstanceStore(app.file_instances).add("beta", {"directory": str(app.directory)})
    monkeypatch.setattr(manager, "_instantiate_app", Mock(side_effect=(app, other)))
    monkeypatch.setattr(manager, "_sync_app_instance_config", Mock())

    async def exercise() -> None:
        started = asyncio.Event()
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()
        cleanup_finished = asyncio.Event()

        async def fail_setup() -> None:
            await started.wait()
            raise RuntimeError("setup failure")

        async def blocked_setup() -> None:
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cleanup_started.set()
                await allow_cleanup.wait()
                cleanup_finished.set()
                raise

        monkeypatch.setattr(app, "post_init", fail_setup)
        other.post_init = blocked_setup
        loading = asyncio.create_task(manager.load_apps(_bot(manager)))
        await cleanup_started.wait()
        loading.cancel()
        allow_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await loading
        assert cleanup_finished.is_set()

    asyncio.run(exercise())
    _recorded(app.deregister_activity_providers).assert_called_once_with()
    other.deregister_activity_providers.assert_called_once_with()
    assert manager.apps == {}


@pytest.mark.parametrize("reverse", (False, True))
def test_friendly_aliases_cannot_shadow_canonical_instance_names(
    instance: tuple[App_Manager, ManagedAppStub],
    reverse: bool,
) -> None:
    manager, app = instance
    other = _build_dummy_app()
    other.name = "demo_Prime"
    other.friendly = app.name
    app.friendly = other.name
    manager.apps = {app.name: app, other.name: other}
    for candidate in (other, app) if reverse else (app, other):
        manager._register_lookup_aliases(candidate.name, candidate)
    for candidate in (app, other):
        for name in (candidate.name, candidate.name.lower(), candidate.name.upper()):
            assert manager.get(name) is candidate
