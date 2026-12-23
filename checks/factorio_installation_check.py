"""Factorio provisioning, credential handling, and first-start save behaviour."""

import asyncio
import io
import json
import shutil
import sys
import tarfile
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from threading import Event, get_ident
from typing import cast
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

import pytest

import config
from _security import Access_Control
from apps._config import App_Config, FactorioUpdateBranch
from apps._install_types import AppInstallInput, FACTORIO_DEFAULT_SAVE_FILE
from apps._installation import AppInstanceInstaller
from apps._installation_models import AppFactorioInstallRecipe
from apps._instances import read_json_object
from apps._platform import AppPlatform, LINUX_ARM64, LINUX_X86_64
from apps._registry import load_app_types
from apps._settings import Settings_Manager
from apps.factorio import Factorio, Factorio_Settings
from apps.factorio.installation import (
    _prepare_server_settings,
    factorio_install_credentials,
    prepare_factorio_install,
    verify_factorio_installation,
)
from apps.factorio.releases import download_factorio_release, extract_factorio_release, run_factorio_command
from node_api.app_install_models import NodeAppInstallRequest, NodeAppInstallState
from node_api.app_installer import NodeAppInstallerManager, NodeAppInstallerService
from web_dash.app_installer import (
    _preflight_install_request,
    _redact_install_error_detail,
)


@pytest.fixture
def instance_installer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppInstanceInstaller:
    monkeypatch.chdir(tmp_path)
    scope = tmp_path / "apps" / "factorio"
    scope.mkdir(parents=True)
    (scope / "__init__.py").touch()
    monkeypatch.setattr(config, "APP_PATH", tmp_path / "servers")
    return AppInstanceInstaller(load_scope_types=load_app_types)


def _request(**changes: object) -> NodeAppInstallRequest:
    return NodeAppInstallRequest.model_validate(
        {
            "scope": "factorio",
            "instance_key": "alpha",
            "friendly_name": "Factory",
            "subfolder": "factorio-alpha",
            "branch_id": "stable",
            **changes,
        }
    )


@pytest.mark.parametrize("platform", (LINUX_X86_64, LINUX_ARM64))
def test_native_factorio_recipe_discovery(instance_installer: AppInstanceInstaller, platform: AppPlatform) -> None:
    with patch.object(AppPlatform, "current", return_value=platform):
        (recipe,) = instance_installer.list_install_recipes()
    assert isinstance(recipe, AppFactorioInstallRecipe)
    assert recipe.default_port == 34197
    service = NodeAppInstallerService(node_name=lambda: "node", invalidate_state_caches=Mock())
    catalog = asyncio.run(service.build_catalog(manager=cast(NodeAppInstallerManager, instance_installer)))
    assert [branch.branch_id for branch in catalog.recipes[0].branches] == [
        "stable",
        "experimental",
    ]
    assert all(not field.required for field in catalog.recipes[0].fields)


@pytest.mark.parametrize("kind", (AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD))
def test_public_credentials_are_masked_and_preserved(kind: AppInstallInput) -> None:
    secret = " secret with spaces " if kind is AppInstallInput.FACTORIO_PASSWORD else "secret-token"
    request = _request(
        public_listing=True,
        inputs={AppInstallInput.FACTORIO_USERNAME: "factory", kind: secret},
    )
    credentials = factorio_install_credentials(public_listing=True, inputs=request.inputs)
    assert credentials is not None and credentials.secret == secret
    assert secret not in repr(credentials) and secret not in repr(request)
    preflight = _preflight_install_request(request)
    assert preflight.inputs[kind] == "preflight-secret"
    assert secret not in _redact_install_error_detail(f"Rejected {secret}", inputs=request.inputs)


@pytest.mark.parametrize(
    ("public", "inputs", "message"),
    (
        (False, {AppInstallInput.FACTORIO_TOKEN: "secret"}, "require public listing"),
        (True, {}, "username is required"),
        (True, {AppInstallInput.FACTORIO_USERNAME: "factory"}, "exactly one"),
        (
            True,
            {
                AppInstallInput.FACTORIO_USERNAME: "factory",
                AppInstallInput.FACTORIO_TOKEN: "one",
                AppInstallInput.FACTORIO_PASSWORD: "two",
            },
            "exactly one",
        ),
    ),
)
def test_invalid_public_setup_fails(public: bool, inputs: dict[AppInstallInput, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        factorio_install_credentials(public_listing=public, inputs=inputs)


def _archive(root: Path, *, version: str = "2.1.25", binary: str = "bin/x64/factorio") -> Path:
    source = root / "source" / "factorio"
    executable = source / binary
    executable.parent.mkdir(parents=True)
    executable.write_text("fake executable")
    data = source / "data"
    (data / "base").mkdir(parents=True)
    (data / "base" / "info.json").write_text(json.dumps({"version": version}))
    for filename in ("server-settings", "map-gen-settings", "map-settings"):
        (data / f"{filename}.example.json").write_text(json.dumps({"require_user_verification": True}))
    archive = root / "release.tar.xz"
    with tarfile.open(archive, "w:xz") as output:
        output.add(source, arcname="factorio")
    return archive


def _mock_release(monkeypatch: pytest.MonkeyPatch, archive: Path, *, verification: AsyncMock) -> None:
    async def download(
        destination: Path,
        *,
        version_text: str,
        progress: Callable[[int, int | None], None],
    ) -> None:
        assert version_text == "2.1.25"
        shutil.copyfile(archive, destination)
        progress(100, 100)

    monkeypatch.setattr(
        "apps.factorio.installation.fetch_factorio_releases",
        AsyncMock(return_value={branch: (2, 1, 25) for branch in FactorioUpdateBranch}),
    )
    monkeypatch.setattr("apps.factorio.installation.download_factorio_release", download)
    monkeypatch.setattr("apps.factorio.installation.verify_factorio_installation", verification)


@pytest.mark.parametrize(
    "credential",
    (None, AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD),
)
def test_installation_prepares_settings_without_a_production_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    credential: AppInstallInput | None,
) -> None:
    archive = _archive(tmp_path)
    verification = AsyncMock()
    _mock_release(monkeypatch, archive, verification=verification)
    directory = tmp_path / "install"
    directory.mkdir()
    inputs = {AppInstallInput.FACTORIO_USERNAME: "factory", credential: "secret"} if credential is not None else {}
    credentials = factorio_install_credentials(public_listing=credential is not None, inputs=inputs)
    version = asyncio.run(
        prepare_factorio_install(
            directory,
            branch=FactorioUpdateBranch.STABLE,
            friendly_name="Factory",
            credentials=credentials,
            report=Mock(),
        )
    )
    assert version.main == "2.1.25"
    verification.assert_awaited_once_with(directory)
    settings = read_json_object(directory / "data/server-settings.json")
    assert settings["name"] == "Factory"
    assert settings["visibility"] == {"public": credential is not None, "lan": False}
    assert settings["token"] == ("secret" if credential is AppInstallInput.FACTORIO_TOKEN else "")
    assert settings["password"] == ("secret" if credential is AppInstallInput.FACTORIO_PASSWORD else "")
    assert settings["require_user_verification"] is True
    assert (directory / "data/server-settings.json").stat().st_mode & 0o777 == 0o600
    assert not tuple((directory / "saves").iterdir())
    assert (directory / "mods").is_dir()
    assert not tuple(directory.glob(".install-*"))
    assert not (directory / ".factorio-download.tar.xz").exists()


def test_wrong_architecture_and_version_fail_before_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verification = AsyncMock()
    archive = _archive(tmp_path, version="2.1.24")
    _mock_release(monkeypatch, archive, verification=verification)
    directory = tmp_path / "install"
    directory.mkdir()
    with pytest.raises(RuntimeError, match="does not match requested version"):
        asyncio.run(
            prepare_factorio_install(
                directory,
                branch=FactorioUpdateBranch.STABLE,
                friendly_name="Factory",
                credentials=None,
                report=Mock(),
            )
        )
    verification.assert_not_awaited()
    with (
        patch.object(AppPlatform, "current", return_value=LINUX_ARM64),
        pytest.raises(FileNotFoundError, match="bin/arm64/factorio"),
    ):
        second = tmp_path / "arm-install"
        second.mkdir()
        asyncio.run(
            prepare_factorio_install(
                second,
                branch=FactorioUpdateBranch.STABLE,
                friendly_name="Factory",
                credentials=None,
                report=Mock(),
            )
        )


@pytest.mark.parametrize(
    ("name", "kind"),
    (
        ("../escape", tarfile.REGTYPE),
        ("/absolute", tarfile.REGTYPE),
        ("factorio/link", tarfile.SYMTYPE),
        ("factorio/device", tarfile.CHRTYPE),
    ),
)
def test_invalid_archive_members_are_rejected(tmp_path: Path, name: str, kind: bytes) -> None:
    archive = tmp_path / "bad.tar.xz"
    with tarfile.open(archive, "w:xz") as output:
        member = tarfile.TarInfo(name)
        member.type = kind
        output.addfile(member, io.BytesIO())
    with pytest.raises(ValueError):
        extract_factorio_release(archive, tmp_path / "extracted")


def test_extraction_observes_cancellation(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    cancelled = Event()
    cancelled.set()
    with pytest.raises(InterruptedError):
        extract_factorio_release(archive, tmp_path / "extracted", cancelled)


@pytest.mark.parametrize("failure", (False, True))
@pytest.mark.parametrize("relative", (False, True))
def test_disposable_world_is_isolated_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool, relative: bool
) -> None:
    directory = tmp_path / "install"
    binary = directory / "bin/x64/factorio"
    binary.parent.mkdir(parents=True)
    binary.touch()
    monkeypatch.chdir(tmp_path)
    install_path = directory.relative_to(tmp_path) if relative else directory
    commands: list[list[str]] = []

    async def run(command: list[str], *, directory: Path, **_kwargs: object) -> None:
        commands.append(command)
        assert Path(command[0]) == binary
        assert directory.parent == binary.parents[2]
        assert "--config" in command and "--mod-directory" in command
        settings = Path(command[command.index("--config") + 1]).read_text()
        assert f"read-data={binary.parents[2] / 'data'}\n" in settings
        assert f"write-data={directory}\n" in settings
        if "--create" in command:
            Path(command[command.index("--create") + 1]).touch()
        if failure:
            raise RuntimeError("verification failed")

    with patch("apps.factorio.installation.run_factorio_command", new=run):
        if failure:
            with pytest.raises(RuntimeError, match="verification failed"):
                asyncio.run(verify_factorio_installation(install_path))
        else:
            asyncio.run(verify_factorio_installation(install_path))
            assert "--benchmark" in commands[1]
    assert not tuple(directory.glob(".install-verification-*"))
    assert not (directory / "saves").exists()
    assert not (directory / "mods").exists()


@pytest.mark.parametrize("outcome", ("success", "failure", "cancel"))
def test_factorio_operation_registers_only_verified_installations(
    instance_installer: AppInstanceInstaller,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    verification = AsyncMock(side_effect=RuntimeError("verification failed") if outcome == "failure" else None)
    _mock_release(monkeypatch, _archive(tmp_path), verification=verification)
    manager = Mock(spec=NodeAppInstallerManager)
    for name in (
        "list_install_recipes",
        "suggest_instance_install_defaults",
        "prepare_instance_creation",
        "create_instance",
    ):
        getattr(manager, name).side_effect = getattr(instance_installer, name)
    manager.load_instance = AsyncMock()
    manager.discard_unloaded_instance = Mock()
    acl = Mock(spec=Access_Control)
    acl.perm_check = AsyncMock()
    service = NodeAppInstallerService(node_name=lambda: "node", invalidate_state_caches=Mock())

    async def install() -> None:
        if outcome == "cancel":
            entered = asyncio.Event()

            async def verify(_directory: Path) -> None:
                entered.set()
                await asyncio.Future[None]()

            verification.side_effect = verify
        with patch(
            "node_api.app_installer.run_steamcmd_command",
            new=AsyncMock(side_effect=AssertionError("Factorio must not use SteamCMD")),
        ):
            queued = await service.start_install(actor_user_id=42, request=_request(), manager=manager, acl=acl)
            if outcome == "cancel":
                await asyncio.wait_for(entered.wait(), timeout=5)
                await service.cancel_install(job_id=queued.job_id, actor_user_id=42, acl=acl)

            async def finished() -> None:
                while service.install_status(job_id=queued.job_id).running:
                    await asyncio.sleep(0.005)

            await asyncio.wait_for(finished(), timeout=5)
            expected = {
                "success": NodeAppInstallState.READY,
                "failure": NodeAppInstallState.FAILED,
                "cancel": NodeAppInstallState.CANCELLED,
            }[outcome]
            assert service.install_status(job_id=queued.job_id).state is expected
            # Terminal state can precede staging cleanup; retain task ownership until it finishes.
            await asyncio.gather(*service._operations._tasks.values(), return_exceptions=True)

    asyncio.run(install())
    instances = read_json_object(tmp_path / "apps/factorio/instances.json")
    if outcome == "success":
        configuration = instances["alpha"]
        assert isinstance(configuration, dict)
        assert configuration["factorio_save_file"] == FACTORIO_DEFAULT_SAVE_FILE
        assert configuration["factorio_create_fresh_world"] is True
        assert configuration["factorio_update"] == {
            "selected_branch": "stable",
            "installed_branch": "stable",
        }
        assert configuration["version"]["main"] == "2.1.25"
        assert not tuple((tmp_path / "servers/factorio-alpha/saves").iterdir())
    else:
        assert instances == {}
        assert not (tmp_path / "servers/factorio-alpha").exists()
        manager.load_instance.assert_not_awaited()
    assert not tuple((tmp_path / "servers").glob(".*.install-*"))


@pytest.mark.parametrize(
    "state",
    (
        "missing_directory",
        "empty",
        "temporary_only",
        "selected_missing",
        "latest",
        "fresh",
        "fresh_failed",
    ),
)
def test_first_start_resolves_saves_explicitly(tmp_path: Path, state: str) -> None:
    app = cast(Factorio, object.__new__(Factorio))
    app.directory = tmp_path
    app.cfg = App_Config(
        name="factorio_alpha",
        scope="factorio",
        instance_key="alpha",
        directory=tmp_path,
        apps_dir=tmp_path,
    )
    saved = Mock()
    app.persist_instance_config_overrides = saved
    if state != "missing_directory":
        (tmp_path / "saves").mkdir()
    if state in {"temporary_only", "latest"}:
        (tmp_path / "saves" / ("tmp.zip" if state == "temporary_only" else "world.zip")).touch()
    if state == "selected_missing":
        app.cfg.factorio_save_file = "lost.zip"
    if state.startswith("fresh"):
        app.cfg.factorio_save_file = "Factory.zip"
        app.cfg.factorio_create_fresh_world = True

    config_path = tmp_path / "server-settings.json"
    config_path.write_text("{}")
    settings = Factorio_Settings(config_path, saves_directory=tmp_path / "saves", cfg=app.cfg)
    app.settings = Settings_Manager(app.cfg, settings)
    before = app.settings.revision(123)

    async def create(filename: str) -> None:
        if state == "fresh_failed":
            raise RuntimeError("generation failed")
        (tmp_path / "saves" / filename).touch()

    with patch.object(app, "_create_fresh_world", new=AsyncMock(side_effect=create)) as generate:
        if state in {
            "missing_directory",
            "empty",
            "temporary_only",
            "selected_missing",
        }:
            with pytest.raises(FileNotFoundError):
                asyncio.run(app._prepare_start_save())
            generate.assert_not_awaited()
        elif state == "fresh_failed":
            with pytest.raises(RuntimeError, match="generation failed"):
                asyncio.run(app._prepare_start_save())
            assert app.cfg.factorio_create_fresh_world is True
            saved.assert_not_called()
        else:
            result = asyncio.run(app._prepare_start_save())
            assert result == ("Factory.zip" if state == "fresh" else "world.zip")
            if state == "fresh":
                saved.assert_called_once_with()
                assert app.cfg.factorio_create_fresh_world is False
                after = app.settings.snapshot(123)
                assert after.revision != before
                assert after.values["factorio_save_selection"] == "save:Factory.zip"
                name = settings.get_setting("name")
                assert name
                app.settings.save(123, edits=[(name, "Orbit")])
                assert not app.cfg.factorio_create_fresh_world


@pytest.mark.parametrize("stop", ("cancel", "timeout"))
def test_verification_stops_its_child_before_returning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    processes: list[asyncio.subprocess.Process] = []
    create_subprocess = asyncio.create_subprocess_exec

    async def run() -> None:
        entered = asyncio.Event()

        async def create(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
            process = await create_subprocess(*args, **kwargs)
            processes.append(process)
            entered.set()
            return process

        with patch("apps.factorio.releases.asyncio.create_subprocess_exec", new=create):
            task = asyncio.create_task(
                run_factorio_command(
                    [sys.executable, "-c", "import time; time.sleep(60)"],
                    directory=tmp_path,
                    timeout=0.05 if stop == "timeout" else None,
                )
            )
            await entered.wait()
            if stop == "cancel":
                task.cancel()
            with pytest.raises(asyncio.CancelledError if stop == "cancel" else RuntimeError):
                await asyncio.wait_for(task, timeout=5)
        assert len(processes) == 1
        assert processes[0].returncode is not None

    asyncio.run(run())


@pytest.mark.parametrize("cancel_count", (0, 1, 2))
def test_download_writes_leave_the_event_loop_and_finish_before_cleanup(
    tmp_path: Path, cancel_count: int
) -> None:
    archive = tmp_path / "release.tar.xz"
    response = MagicMock(status=200, content_length=7)
    response.__aenter__.return_value = response
    response.content.iter_chunked.return_value.__aiter__.return_value = [b"release"]
    session = MagicMock()
    session.__aenter__.return_value = session
    session.get.return_value = response
    entered = Event()
    release = Event()
    progress = Mock()

    async def download() -> None:
        loop_thread = get_ident()
        with archive.open("wb") as output:
            def write(chunk: bytes) -> int:
                assert get_ident() != loop_thread
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("Download writer was not released.")
                return output.write(chunk)

            writer = MagicMock()
            writer.__enter__.return_value = writer
            writer.write.side_effect = write
            with (
                patch("apps.factorio.releases.aiohttp.ClientSession", return_value=session),
                patch.object(Path, "open", return_value=writer),
            ):
                task = asyncio.create_task(download_factorio_release(
                    archive, version_text="2.1.25", progress=progress,
                ))
                try:
                    async def started() -> None:
                        while not entered.is_set():
                            await asyncio.sleep(0)

                    await asyncio.wait_for(started(), timeout=2)
                    for _ in range(cancel_count):
                        task.cancel()
                        await asyncio.sleep(0)
                    assert not task.done()
                    assert archive.exists()
                    progress.assert_not_called()
                    release.set()
                    if cancel_count:
                        with pytest.raises(asyncio.CancelledError):
                            await task
                        assert not archive.exists()
                        progress.assert_not_called()
                    else:
                        await task
                        progress.assert_called_once_with(7, 7)
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)

    asyncio.run(download())
    if not cancel_count:
        assert archive.read_bytes() == b"release"


def test_new_install_resets_inherited_world_selection(instance_installer: AppInstanceInstaller) -> None:
    pointer = Path("apps/factorio/instances.json")
    pointer.write_text(
        json.dumps(
            {
                "previous": {
                    "directory": "{APPS}/previous",
                    "friendly_name": "Previous",
                    "factorio_save_file": "Missing.zip",
                    "factorio_fresh_save_file": "Old name.zip",
                    "factorio_create_fresh_world": False,
                    "factorio_update": {"selected_branch": "stable", "installed_branch": "stable"},
                    "version": {"main": "1.0.0"},
                }
            }
        )
    )
    request = NodeAppInstallerService._create_request(_request(branch_id="experimental"))
    instance_installer.create_instance(request)
    configuration = read_json_object(pointer)["alpha"]
    assert isinstance(configuration, dict)
    assert configuration["factorio_save_file"] == FACTORIO_DEFAULT_SAVE_FILE
    assert configuration["factorio_create_fresh_world"] is True
    assert "factorio_fresh_save_file" not in configuration
    assert "version" not in configuration
    assert configuration["factorio_update"] == {"selected_branch": "experimental", "installed_branch": "experimental"}


def test_install_request_accepts_legacy_branch_input_but_serializes_the_generic_name() -> None:
    request = _request()
    payload = request.model_dump()
    payload["steam_branch_id"] = payload.pop("branch_id")
    restored = NodeAppInstallRequest.model_validate(payload)
    assert restored.branch_id == "stable"
    assert "steam_branch_id" not in restored.model_dump()


@pytest.mark.parametrize("outcome", ("failure", "cancel", "conflict"))
def test_failed_world_creation_never_publishes_or_overwrites_a_save(tmp_path: Path, outcome: str) -> None:
    app = cast(Factorio, object.__new__(Factorio))
    app.directory = tmp_path
    app.friendly = "Factory"
    destination = tmp_path / "saves/Factory.zip"

    async def create(command: list[str], **_kwargs: object) -> None:
        generated = tmp_path / command[command.index("--create") + 1]
        generated.write_bytes(b"generated world")
        if outcome == "conflict":
            destination.write_bytes(b"uploaded world")
        elif outcome == "cancel":
            raise asyncio.CancelledError
        else:
            raise RuntimeError("generation failed")

    error = {"failure": RuntimeError, "cancel": asyncio.CancelledError, "conflict": FileExistsError}[outcome]
    with patch("apps.factorio.run_factorio_command", new=create), pytest.raises(error):
        asyncio.run(app._create_fresh_world("Factory.zip"))
    if outcome == "conflict":
        assert destination.read_bytes() == b"uploaded world"
    else:
        assert not destination.exists()
    assert not tuple((tmp_path / "saves").glob(".yukibot-world-*"))


def test_factorio_subprocess_output_memory_is_bounded(tmp_path: Path) -> None:
    script = "import os; [os.write(1, b'x' * 65536) for _ in range(256)]; print('latest failure', flush=True); raise SystemExit(1)"
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    baseline, _ = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    try:
        with pytest.raises(RuntimeError, match="latest failure") as error:
            asyncio.run(run_factorio_command([sys.executable, "-c", script], directory=tmp_path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if not already_tracing:
            tracemalloc.stop()
    assert len(str(error.value)) < 2_100
    assert peak - baseline < 4 * 1024 * 1024


@pytest.mark.parametrize("cancel_count", (1, 2))
def test_cancellation_during_process_creation_retains_child_ownership(tmp_path: Path, cancel_count: int) -> None:
    create_subprocess = asyncio.create_subprocess_exec

    async def run() -> None:
        spawned = asyncio.Event()
        release_spawn = asyncio.Event()
        processes: list[asyncio.subprocess.Process] = []

        async def create(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
            process = await create_subprocess(*args, **kwargs)
            processes.append(process)
            spawned.set()
            await release_spawn.wait()
            return process

        with patch("apps.factorio.releases.asyncio.create_subprocess_exec", new=create):
            task = asyncio.create_task(run_factorio_command(
                [sys.executable, "-c", "import time; time.sleep(60)"], directory=tmp_path,
            ))
            try:
                await asyncio.wait_for(spawned.wait(), timeout=5)
                for _ in range(cancel_count):
                    task.cancel()
                    await asyncio.sleep(0)
                release_spawn.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=5)
                assert processes[0].returncode is not None
            finally:
                release_spawn.set()
                for process in processes:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_server_settings_write_is_private_and_atomic_on_failure(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    original = '{"name": "Original"}'
    (data / "server-settings.example.json").write_text(original)
    settings = data / "server-settings.json"
    credentials = factorio_install_credentials(public_listing=True, inputs={
        AppInstallInput.FACTORIO_USERNAME: "factory", AppInstallInput.FACTORIO_TOKEN: "private-token",
    })

    def fail_replace(source: Path, target: Path) -> Path:
        assert source.stat().st_mode & 0o777 == 0o600
        assert target.stat().st_mode & 0o777 == 0o600
        raise OSError("Replacement failed")

    with patch.object(Path, "replace", new=fail_replace), pytest.raises(OSError, match="Replacement failed"):
        _prepare_server_settings(tmp_path, friendly_name="New", credentials=credentials)
    assert settings.read_text() == original
    assert all("private-token" not in path.read_text() for path in data.iterdir())
    assert sorted(path.name for path in data.iterdir()) == ["server-settings.example.json", "server-settings.json"]


def test_startup_leaves_temporary_saves_and_symlink_targets_untouched(tmp_path: Path) -> None:
    app = cast(Factorio, object.__new__(Factorio))
    app.directory = tmp_path
    app._lock = tmp_path / ".lock"
    app.cfg = App_Config(
        name="factorio_alpha", scope="factorio", instance_key="alpha", directory=tmp_path, apps_dir=tmp_path,
        factorio_save_file=" chosen.tmp.zip ",
    )
    saves = tmp_path / "saves"
    saves.mkdir()
    selected = saves / "chosen.tmp.zip"
    selected.write_bytes(b"selected world")
    other = saves / "world.zip"
    other.write_bytes(b"another world")
    (saves / "linked.tmp.zip").symlink_to(other)
    (saves / "broken.tmp.zip").symlink_to(saves / "missing.zip")
    temporary = saves / "interrupted.tmp.zip"
    temporary.write_bytes(b"recoverable")
    unrelated = saves / "attemptmp.zip"
    unrelated.write_bytes(b"permanent")
    before = set(saves.iterdir())
    with (
        patch("apps.factorio._ensure_factorio_binary_executable"),
        patch.object(app, "_factorio_start_command", return_value=[]),
        patch.object(Factorio, "yuki_bridge_enabled", new_callable=PropertyMock, return_value=False),
        patch.object(app, "_std_launch", new=AsyncMock(side_effect=RuntimeError("Reached launch"))),
        pytest.raises(RuntimeError, match="Reached launch"),
    ):
        asyncio.run(app.start())
    assert selected.read_bytes() == b"selected world"
    assert other.read_bytes() == b"another world"
    assert set(saves.iterdir()) == before
    assert temporary.read_bytes() == b"recoverable"
    assert unrelated.read_bytes() == b"permanent"
