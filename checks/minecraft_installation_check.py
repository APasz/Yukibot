"""Offline, end-to-end checks for vanilla provisioning and node-owned credentials."""

import asyncio
import hashlib
import io
import json
import shlex
import tarfile
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pydantic import ValidationError

import config
from _security import Power_Level
from apps import _release_download
from apps._config import AppVersion
from apps._config_files import ConfigAccessError
from apps._install_types import MinecraftInstallOptions
from apps._java_properties import parse_properties
from apps._release_cache import ReleaseCache
from apps.minecraft import Minecraft, Minecraft_Settings, MinecraftServerPropertiesSnapshot, installation, java
from checks.installer_helpers import STATUS, InstallerFixture, installer_service, mock_download, run_install, wait_for_install
from checks.installer_helpers import installer as installer
from checks.storage_helpers import minecraft_with_mods
from node_api.app_install_models import NodeAppInstallRequest, NodeAppInstallState
from node_api.app_installer import NodeAppInstallerService
from node_api.service import NodeApiService
from web_api.workspace_shell import WorkspaceSection
from web_dash.workspace import workspace_tabs

_RELEASE = "1.20.1"
_SERVER = b"test server"
_SECRET = r"test\pass:word=!"
_REQUEST = {
    "scope": "minecraft", "instance_key": "alpha", "friendly_name": "Snow 雪",
    "subfolder": "minecraft-alpha", "branch_id": _RELEASE,
}


def _version(url: str | None = None) -> bytes:
    checksum = hashlib.sha1(_SERVER).hexdigest()
    return json.dumps({
        "id": _RELEASE, "javaVersion": {"majorVersion": 17},
        "downloads": {"server": {
            "url": url or f"https://piston-data.mojang.com/v1/objects/{checksum}/server.jar",
            "size": len(_SERVER), "sha1": checksum,
        }},
    }).encode()


def _manifest(version: bytes, latest: str = "26.4.1") -> bytes:
    return json.dumps({
        "latest": {"release": latest},
        "versions": [
            {"id": name, "type": kind, "sha1": hashlib.sha1(version).hexdigest()}
            for name, kind in (
                ("1.12.2", "release"), ("1.11.2", "release"), ("1.21.1", "snapshot"),
                ("1.20.6", "release"), (_RELEASE, "release"), ("26.4.1", "release"),
            )
        ],
    }).encode()


def _runtime(major: int = 17, *, heap_gib: int = 6) -> tuple[bytes, bytes]:
    script = f"""#!/bin/sh
test "$1" = "-Xmx{heap_gib}G" && test "$2" = "-version" || exit 1
echo 'openjdk version "{major}.0.1"' >&2
""".encode()
    binary = tarfile.TarInfo("temurin/bin/java")
    binary.size = len(script)
    binary.mode = 0o755
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        archive.addfile(binary, io.BytesIO(script))
    content = data.getvalue()
    release = json.dumps({
        "tag_name": "jdk-17.0.1+2", "draft": False, "prerelease": False,
        "assets": [{
            "name": "OpenJDK17U-jre_x64_linux_hotspot_17.0.1_2.tar.gz",
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(), "size": len(content),
        }],
    }).encode()
    return release, content


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NodeAppInstallerService:
    monkeypatch.setenv("APP_COMM_PASS", _SECRET)
    monkeypatch.setitem(java._releases, 17, ReleaseCache())
    monkeypatch.setattr(installation, "_cache", ReleaseCache[tuple[installation.MinecraftRelease, ...]]())
    return installer_service(tmp_path, monkeypatch, "minecraft")


def _request(**changes: object) -> NodeAppInstallRequest:
    options = MinecraftInstallOptions(accept_eula=True, max_heap_gib=6, rcon_port=25675)
    return NodeAppInstallRequest.model_validate({**_REQUEST, "port": 25665, "minecraft": options, **changes})


@pytest.mark.parametrize("changes", [
    {"scope": "beammp"}, {"minecraft": None}, {"minecraft": {"accept_eula": False}},
    {"minecraft": {"accept_eula": 1}}, {"port": 25675},
    {"port": None, "minecraft": {"accept_eula": True, "rcon_port": 25565}},
    {"minecraft": {"accept_eula": True, "max_heap_gib": 0}},
    {"minecraft": {"accept_eula": True, "max_heap_gib": 1.5}},
    {"minecraft": {"accept_eula": True, "rcon_password": "ignore"}},
])
def test_install_requires_explicit_consent_and_valid_options(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _request(**changes)


@pytest.mark.parametrize("port", [True, "25575", 1.5, 0, 65536])
def test_game_and_rcon_ports_require_the_same_strict_range(port: object) -> None:
    with pytest.raises(ValidationError):
        _request(port=port)
    with pytest.raises(ValidationError):
        _request(minecraft={"accept_eula": True, "rcon_port": port})


def test_remote_preflight_and_install_preserve_vanilla_options(installer: InstallerFixture) -> None:
    client, portal = installer
    request = _request()
    replies = {
        "preflight": {"node": "erin", "scope": request.scope, "message": "Ready."},
        "jobs": replace(STATUS, scope=request.scope).to_mapping(),
    }
    for endpoint, reply in replies.items():
        with patch.object(portal, "_remote_json_async", return_value=reply) as remote:
            response = client.post(
                f"/api/app-installer/nodes/erin/{endpoint}",
                json=request.model_dump(mode="json"), headers={"x-test-level": "sudo"},
            )
        assert response.status_code == 200, response.text
        remote.assert_awaited_once()
        assert remote.await_args is not None
        assert NodeAppInstallRequest.model_validate(remote.await_args.kwargs["json_payload"]) == request


def test_catalog_and_preflight(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, _manifest(_version()))

    async def check() -> None:
        (catalog,) = (await service.build_catalog()).recipes
        get.assert_not_called()
        assert catalog.default_port == 25565 and catalog.branches == ()
        recipe = await service.build_recipe(scope=catalog.scope)
        assert recipe.default_branch_id == "26.4.1"
        assert [branch.branch_id for branch in recipe.branches] == ["26.4.1", _RELEASE, "1.12.2"]
        ready = await service.preflight_install(actor_user_id=42, request=_request())
        assert _SECRET not in str(ready.to_mapping())
        with pytest.raises(ValueError, match="unavailable"):
            await service.start_install(actor_user_id=42, request=_request(branch_id="1.20.6"))
        monkeypatch.setenv("APP_COMM_PASS", "''")
        with pytest.raises(ValueError, match="RCON password"):
            await service.preflight_install(actor_user_id=42, request=_request())
        get.assert_called_once_with(installation._MANIFEST, allow_redirects=False)
        assert not config.APP_PATH.exists()

    asyncio.run(check())


def test_invalid_release_data_is_not_cached(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = _manifest(_version())
    monkeypatch.setattr(_release_download, "_MAX_METADATA_BYTES", len(manifest))
    get = mock_download(monkeypatch, manifest + b" ", _manifest(_version(), latest="1.11.2"), manifest)
    for error in ("size limit", "invalid release data"):
        with pytest.raises(ValueError, match=error):
            asyncio.run(service.build_recipe(scope="minecraft"))
    assert asyncio.run(service.build_recipe(scope="minecraft")).default_branch_id == "26.4.1"
    assert get.call_count == 3


def test_invalid_java_release_is_not_cached(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    release, runtime = _runtime()
    get = mock_download(monkeypatch, release.replace(b"sha256:", b"unknown:"), release, runtime)
    with pytest.raises(ValueError, match="No verified"):
        asyncio.run(java.ensure_java(17, 6, Mock()))
    assert asyncio.run(java.ensure_java(17, 6, Mock())).is_file()
    assert get.call_count == 3


def test_cancel_during_java_probe_cleans_up_before_reporting_completion(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    version = _version()
    get = mock_download(monkeypatch, _manifest(version), version, *_runtime())
    checking = Event()
    cancelled = Event()

    def probe(*_args: object) -> None:
        checking.set()
        assert cancelled.wait(timeout=5)

    async def check() -> None:
        job = await service.start_install(actor_user_id=42, request=_request())
        assert await asyncio.to_thread(checking.wait, 5)
        await service.cancel_install(actor_user_id=42, job_id=job.job_id)
        status = await wait_for_install(service, job.job_id)
        assert status.state is NodeAppInstallState.CANCELLED
        assert not tuple((config.DIR_OPT / "minecraft-java").iterdir())
        assert not tuple(config.APP_PATH.iterdir())
        assert not Path("apps/minecraft/instances.json").exists()

    with patch.object(java, "Event", return_value=cancelled), patch.object(java, "_check_java", probe):
        asyncio.run(check())
    assert cancelled.is_set()
    assert get.call_count == 4


def test_legacy_logging_config_is_verified_before_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, bytes(installation._LEGACY_LOG_BYTES))
    for release in ("1.12.2", "1.16.5"):
        with pytest.raises(ValueError, match="SHA-1"):
            asyncio.run(installation._logging_arguments(AppVersion(main=release), tmp_path))
    assert not tuple(tmp_path.iterdir())
    assert asyncio.run(installation._logging_arguments(AppVersion(main="1.18.2"), tmp_path)) == ()
    assert get.call_count == 2
    get.side_effect = TimeoutError()
    with pytest.raises(ValueError, match="Cannot reach Minecraft logging configuration"):
        asyncio.run(installation._logging_arguments(AppVersion(main="1.12.2"), tmp_path))
    assert not tuple(tmp_path.iterdir())


def test_existing_instances_retain_config_access(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    app.config_file_read_level_override = Power_Level.admin
    app.config_file_write_level_override = Power_Level.sudo
    assert not app.cfg.managed_vanilla
    assert app.config_file_read_level_for_root("server") == Power_Level.admin
    assert app.config_file_write_level_for_root("server") == Power_Level.sudo


def test_cleanup_only_targets_the_selected_server(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    sibling = tmp_path / "sibling"
    sibling.mkdir()

    def process(cwd: Path | None, argument: str = "nogui") -> Mock:
        return Mock(info={"name": "java", "cmdline": ["/bin/java", "-jar", "server.jar", argument],
                          "cwd": str(cwd) if cwd else None})

    target = process(tmp_path)
    others = process(sibling), process(None), process(tmp_path, "gui")
    with patch("apps._app.psutil.process_iter", return_value=(target, *others)):
        app._terminate_leftover_processes_sync()
    target.terminate.assert_called_once()
    for other in others:
        other.terminate.assert_not_called()


@pytest.mark.parametrize("failure", [None, "metadata", "url", "runtime", "java", "jar"])
def test_only_verified_installs_are_registered(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch, failure: str | None,
) -> None:
    version = _version("https://example.org/server.jar" if failure == "url" else None)
    release, runtime = _runtime(8 if failure == "java" else 17)
    get = mock_download(
        monkeypatch, _manifest(version, latest=_RELEASE), version + b" " if failure == "metadata" else version,
        release, bytes(len(runtime)) if failure == "runtime" else runtime,
        bytes(len(_SERVER)) if failure == "jar" else _SERVER,
    )
    request = _request()
    status = asyncio.run(run_install(service, request))
    assert _SECRET not in str(status.to_mapping())
    directory = config.APP_PATH / request.subfolder
    registry = Path("apps/minecraft/instances.json")
    assert not tuple(directory.parent.glob(".*.install-*"))
    if failure:
        assert status.state is NodeAppInstallState.FAILED
        assert status.detail and {
            "metadata": "SHA-1", "url": "unexpected", "runtime": "SHA-256", "java": "Java 17", "jar": "SHA-1",
        }[failure] in status.detail
        assert not directory.exists() and not registry.exists()
        if failure != "jar":
            assert not tuple(config.DIR_OPT.glob("minecraft-java/*"))
        return

    assert status.state is NodeAppInstallState.READY, status.detail
    assert status.app_name == "minecraft_alpha"
    app = service._resolve_manager(None).apps[status.app_name]
    assert isinstance(app, Minecraft)
    assert app.cfg.managed_vanilla and app.cfg.version == AppVersion(main=_RELEASE, loader="vanilla")
    assert app.mods is None and app.mod_catalog is None
    assert app.config_file_read_level_for_root("server") == Power_Level.root
    assert app.config_file_write_level_for_root("server") == Power_Level.root
    assert app.config_file_read_level_for_root("mod-configs") == Power_Level.visitor
    assert app.highest_setting_power_level == Power_Level.sudo
    file_id = "server/server.properties"
    restricted = app.config_files(Power_Level.sudo)
    roots, entries = restricted.catalogue()
    assert all(root.id != "server" for root in roots)
    assert all(entry.id != file_id for entry in entries)
    with pytest.raises(ConfigAccessError):
        restricted.read(file_id)
    with pytest.raises(ConfigAccessError):
        restricted.write(file_id, "motd=Overwritten", revision=None)
    assert app.config_files(Power_Level.root).read(file_id).content == (directory / "server.properties").read_text()
    assert _SECRET not in registry.read_text()
    assert (directory / "eula.txt").read_text() == "eula=true\n"
    assert not (directory / "world").exists()
    properties = directory / "server.properties"
    assert properties.stat().st_mode & 0o777 == 0o600
    assert "rcon_password" not in repr(MinecraftServerPropertiesSnapshot.load(properties))
    assert {entry.key: entry.value for entry in parse_properties(properties.read_text())} == {
        "motd": request.friendly_name, "server-port": "25665", "enable-rcon": "true",
        "rcon.port": "25675", "rcon.password": _SECRET,
    }
    cached = asyncio.run(java.ensure_java(17, 6, Mock()))
    assert get.call_count == 5
    script = directory / "run.sh"
    assert script.stat().st_mode & 0o100
    assert shlex.split(script.read_text(), comments=True) == [
        "exec", str(cached), "-Xmx6G", "-jar", f"server-{_RELEASE}.jar", "nogui",
    ]


def test_instances_can_share_default_ports_but_not_directories(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    version = _version()
    get = mock_download(monkeypatch, _manifest(version), version, *_runtime(heap_gib=4), _SERVER, version, _SERVER)
    for key in ("alpha", "beta"):
        request = _request(
            instance_key=key, subfolder=key, friendly_name=key.title(), port=None, minecraft={"accept_eula": True},
        )
        status = asyncio.run(run_install(service, request))
        assert status.state is NodeAppInstallState.READY and status.app_name, status.detail
        app = service._resolve_manager(None).apps[status.app_name]
        assert {claim.port for claim in app.listening_port_claims} == {25565, 25575}
    assert get.call_count == 7
    for subfolder in ("alpha/config/other", "servers/{HOME}/other"):
        with pytest.raises(ValueError, match="overlaps|configuration tokens"):
            asyncio.run(service.preflight_install(actor_user_id=42, request=_request(
                instance_key="gamma", subfolder=subfolder,
            )))


def test_registration_rechecks_the_original_destination(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_download(monkeypatch, _manifest(_version()))
    config.APP_PATH.mkdir()
    alias = config.APP_PATH / "servers"
    alias.symlink_to("first", target_is_directory=True)
    manager = service._resolve_manager(None)
    install = asyncio.run(service._validated_install_request(
        manager=manager, request=_request(subfolder="servers/alpha"),
    ))
    alias.unlink()
    alias.symlink_to("second", target_is_directory=True)
    with pytest.raises(ValueError, match="folder changed"):
        manager.create_instance(install.create_request)
    assert not Path("apps/minecraft/instances.json").exists()


def test_jar_version_applies_before_settings_load(tmp_path: Path) -> None:
    (tmp_path / "server-26.4.1.jar").touch()
    with patch("apps.minecraft._detect_runtime_from_logs", side_effect=AssertionError("Unnecessary log scan")):
        app = minecraft_with_mods(tmp_path)
    assert app.cfg.version == AppVersion(main="26.4.1", loader="vanilla")
    assert app.mods is None and app.mod_catalog is None
    assert app.settings is not None
    settings = app.settings.app
    access = settings.get_setting("white-list")
    assert access is not None and access.value is True
    assert settings.get_setting("pvp") is None


@pytest.mark.parametrize("fabric_installed", [False, True])
def test_mods_tab_tracks_loader_detection(tmp_path: Path, fabric_installed: bool) -> None:
    if fabric_installed:
        (tmp_path / "fabric-server-launch.jar").touch()
    app = minecraft_with_mods(tmp_path)
    node = NodeApiService()

    def tabs() -> set[WorkspaceSection]:
        entry = node.build_property_entry(app)
        return {tab.id for tab in workspace_tabs(entry, Power_Level.root)}

    async def check() -> None:
        initial = tabs()
        assert WorkspaceSection.MODS in initial
        await app._matchers.match_runtime("Starting minecraft server version 1.20.1")
        assert tabs() == (initial if fabric_installed else initial - {WorkspaceSection.MODS})
        await app._matchers.match_runtime("Loading Minecraft 1.20.1 with Fabric Loader 0.16.1")
        assert tabs() == initial

    with patch.object(app, "persist_instance_config_overrides"):
        asyncio.run(check())


def test_ready_server_refreshes_generated_defaults_and_preserves_pending_edits(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    assert app.settings is not None
    settings = app.settings.app
    motd = settings.get_setting("motd")
    assert motd is not None
    app.settings.update_setting(42, motd, "Pending edit")
    app.cfg.version = AppVersion(main="26.4.1", loader="vanilla")
    app._file_settings.write_text("level-name=world\nmax-players=5\n")
    assert settings.files_changed()
    with (
        patch.object(app, "wait_for_ready_event", new_callable=AsyncMock),
        patch.object(app._relay, "setup", new_callable=AsyncMock),
    ):
        asyncio.run(app._wait_for_startup_ready())
    settings.check_files_current()
    assert app.settings.draft_state(42)[1] == (("motd", "Pending edit"),)
    assert settings.max_player == 5
    assert settings.get_setting("pvp") is None
    access = settings.get_setting("white-list")
    assert access is not None and access.value is True


def test_settings_follow_late_version_detection_and_preserve_retired_keys(tmp_path: Path) -> None:
    version = None
    properties = tmp_path / "server.properties"
    properties.write_text("difficulty=2\n")
    settings = Minecraft_Settings(properties, version_getter=lambda: version)
    settings.save()
    assert properties.read_text() == "difficulty=2\n"
    version = AppVersion(main="26.4.1")
    properties.write_text("pvp=retired\ndifficulty=2\n")
    settings.load()
    assert settings.get_setting("pvp") is None
    access = settings.get_setting("white-list")
    assert access is not None and access.value is True
    settings.save()
    assert properties.read_text() == "pvp=retired\ndifficulty=normal\n"


@pytest.mark.parametrize(("release", "whitelist", "has_pvp"), [
    ("1.12.2", False, True), ("1.20.1", False, True), ("1.21.11", False, False), ("26.4.1", True, False),
])
def test_version_defaults_and_properties(tmp_path: Path, release: str, whitelist: bool, has_pvp: bool) -> None:
    properties = tmp_path / "server.properties"
    properties.write_text("difficulty=2\ngamemode=0\n")
    settings = Minecraft_Settings(properties, version_getter=lambda: AppVersion(main=release))
    for key in ("pvp", "enable-command-block"):
        assert (settings.get_setting(key) is not None) is has_pvp
    assert (settings.get_setting("enforce-whitelist") is None) is (release == "1.12.2")
    access = settings.get_setting("white-list")
    assert access is not None and access.value is whitelist
    difficulty = settings.get_setting("difficulty")
    mode = settings.get_setting("gamemode")
    assert difficulty is not None and difficulty.value == "normal"
    assert mode is not None and mode.value == "survival"
    difficulty.update("hard")
    mode.update("creative")
    settings.save()
    assert properties.read_text() == (
        "difficulty=3\ngamemode=1\n" if release == "1.12.2" else "difficulty=hard\ngamemode=creative\n"
    )
