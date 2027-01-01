"""Offline, end-to-end checks for Minecraft provisioning and node-owned credentials."""

import asyncio
import hashlib
import io
import json
import shlex
import tarfile
import zipfile
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, get_ident
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pydantic import ValidationError

import config
from _security import Power_Level
from apps import _release_download
from apps._config import AppVersion, ClientPackKubeJsScript, ClientPackModSnapshot
from apps._config_files import ConfigAccessError
from apps._instances import AppInstanceStore
from apps._install_types import (
    MANAGED_JAVA, InstallableLoader, LoaderRange, MinecraftInstallOptions, MinecraftLoader, MinecraftLoaderCatalog,
    minecraft_java_versions,
)
from apps._java_properties import parse_properties
from apps._release_cache import ReleaseCache
from apps._update_models import AppUpdateOperationKind, AppUpdateState, UpdateBranchConflict
from apps.minecraft import (
    Minecraft, Minecraft_Settings, MinecraftServerPropertiesSnapshot, _detect_minecraft_runtime, installation, java, loaders,
)
from apps.minecraft.loaders import base, fabric as fabric_loader, forge
from apps.minecraft.loaders.base import LoaderInstall
from apps.minecraft.loaders.fabric import FabricInstall
from apps.minecraft.loaders.forge import ForgeInstall
from apps.minecraft.loaders.forge_base import ForgeServerInstall
from apps.minecraft.loaders.neoforge import NeoForgeInstall
from apps.minecraft.updates import MinecraftUpdater
from checks.installer_helpers import STATUS, InstallerFixture, installer_service, mock_download, run_install, wait_for_install
from checks.installer_helpers import installer as installer
from checks.storage_helpers import minecraft_with_mods
from checks.update_helpers import reviewed_target, start_update
from node_api.app_install_models import NodeAppInstallRecipe, NodeAppInstallRequest, NodeAppInstallState, NodeAppInstallStatus
from node_api.app_installer import NodeAppInstallerService
from node_api.app_state import NodeAppEntry, NodeAppRuntimeSummary
from node_api.service import NodeApiService
from web_api.workspace_shell import WorkspaceSection
from web_dash.workspace import workspace_tabs

_RELEASE = "1.20.1"
_DUAL_RELEASE = "1.21.1"
_SERVER = b"test server"
_SECRET = r"test\pass:word=!"
_REQUEST = {
    "scope": "minecraft", "instance_key": "alpha", "friendly_name": "Snow 雪",
    "subfolder": "minecraft-alpha", "branch_id": _RELEASE,
}


def _version(url: str | None = None, *, game: str = _RELEASE, major: int | None = None) -> bytes:
    checksum = hashlib.sha1(_SERVER).hexdigest()
    return json.dumps({
        "id": game, "javaVersion": {"majorVersion": major or minecraft_java_versions(game)[0]},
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
                ("1.12.2", "release"), ("1.11.2", "release"), ("1.16.5", "release"),
                (_DUAL_RELEASE, "release" if latest == _DUAL_RELEASE else "snapshot"),
                ("1.20.6", "release"), (_RELEASE, "release"), ("26.4.1", "release"),
            )
        ],
    }).encode()


def _runtime(major: int = 17, *, heap_gib: int = 6, reported: str | None = None) -> tuple[bytes, bytes]:
    script = f"""#!/bin/sh
test "$1" = "-Xmx{heap_gib}G" && test "$2" = "-version" || exit 1
echo 'openjdk version "{reported or major}.0.1"' >&2
""".encode()
    binary = tarfile.TarInfo("temurin/bin/java")
    binary.size = len(script)
    binary.mode = 0o755
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        archive.addfile(binary, io.BytesIO(script))
    content = data.getvalue()
    release = json.dumps({
        "tag_name": f"jdk-{major}.0.1+2", "draft": False, "prerelease": False,
        "assets": [{
            "name": f"OpenJDK{major}U-jre_x64_linux_hotspot_{major}.0.1_2.tar.gz",
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(), "size": len(content),
        }],
    }).encode()
    return release, content


@pytest.fixture(autouse=True)
def _reset_loader_catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "_cache", {})
    monkeypatch.setattr(forge, "_catalogs", ReleaseCache[dict[str, MinecraftLoaderCatalog]]())


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NodeAppInstallerService:
    monkeypatch.setenv("APP_COMM_PASS", _SECRET)
    for major in MANAGED_JAVA:
        monkeypatch.setitem(java._releases, major, ReleaseCache())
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
    {"minecraft": {"accept_eula": True, "java_major": 8}},
    {"minecraft": {"accept_eula": True, "java_major": 19}},
    {"minecraft": {"accept_eula": True, "java_major": "21"}},
    {"minecraft": {"accept_eula": True, "java_major": 21.0}},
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


@pytest.mark.parametrize("modded", [False, True])
def test_remote_preflight_and_install_preserve_options(installer: InstallerFixture, modded: bool) -> None:
    client, portal = installer
    request = _modded_request("fabric", "0.20.1") if modded else _request()
    loader = MinecraftLoader.FABRIC if modded else None
    status = replace(STATUS, scope=request.scope, minecraft_loader=loader)
    replies = {
        "preflight": {"node": "erin", "scope": request.scope, "message": "Ready."},
        "jobs": status.to_mapping(),
    }
    for endpoint, reply in replies.items():
        with patch.object(portal, "_remote_json_async", return_value=reply) as remote:
            response = client.post(
                f"/api/app-installer/nodes/erin/{endpoint}",
                json=request.model_dump(mode="json"), headers={"x-test-level": "sudo"},
            )
        assert response.status_code == 200, response.text
        if endpoint == "jobs":
            assert response.json()["status"]["minecraft_loader"] == loader
        remote.assert_awaited_once()
        assert remote.await_args is not None
        assert NodeAppInstallRequest.model_validate(remote.await_args.kwargs["json_payload"]) == request


def test_status_accepts_legacy_nodes_and_rejects_invalid_loaders() -> None:
    status = replace(STATUS, scope="minecraft")
    legacy = status.to_mapping()
    del legacy["minecraft_loader"]
    assert NodeAppInstallStatus.from_mapping(legacy) == status
    with pytest.raises(ValueError, match="Minecraft scope"):
        NodeAppInstallStatus.from_mapping({**STATUS.to_mapping(), "minecraft_loader": "forge"})
    with pytest.raises(ValidationError):
        NodeAppInstallStatus.from_mapping({**legacy, "minecraft_loader": "unsupported"})


def test_catalog_and_preflight(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, _manifest(_version()))

    async def check() -> None:
        (catalog,) = (await service.build_catalog()).recipes
        get.assert_not_called()
        assert catalog.default_port == 25565 and catalog.branches == ()
        recipe = await service.build_recipe(scope=catalog.scope)
        assert recipe.default_branch_id == "26.4.1"
        assert [branch.branch_id for branch in recipe.branches] == ["26.4.1", _RELEASE, "1.16.5", "1.12.2"]
        assert [branch.minecraft_loaders for branch in recipe.branches] == [
            (MinecraftLoader.FABRIC,), (MinecraftLoader.FABRIC, MinecraftLoader.FORGE),
            (MinecraftLoader.FABRIC, MinecraftLoader.FORGE), (MinecraftLoader.FORGE,),
        ]
        assert [branch.java_versions for branch in recipe.branches] == [
            (25,), (17, 21, 25), (8, 17, 21, 25), (8, 17, 21, 25),
        ]
        assert NodeAppInstallRecipe.from_mapping(recipe.to_mapping()) == recipe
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


@pytest.mark.parametrize("advertised", [[], ["neoforge"], ["fabric", "neoforge"]])
def test_remote_loader_choices(installer: InstallerFixture, advertised: list[str]) -> None:
    client, portal = installer
    url = "/api/app-installer/nodes/erin/apps/minecraft"
    release: dict[str, object] = {"branch_id": _DUAL_RELEASE, "label": _DUAL_RELEASE}
    if advertised:
        release["minecraft_loaders"] = advertised
    recipe = {
        "scope": "minecraft", "label": "Minecraft", "default_port": 25565, "default_branch_id": _DUAL_RELEASE,
        "branches": [release],
    }
    with patch.object(portal, "_remote_json_async", return_value=recipe):
        response = client.get(url, headers={"x-test-level": "sudo"})
    assert response.status_code == 200, response.text
    assert response.json()["branches"][0]["minecraft_loaders"] == advertised


@pytest.mark.parametrize("advertised", [["fabric", "fabric"], ["neoforge"], ["quilt"], "fabric"])
def test_invalid_node_software_choices(installer: InstallerFixture, advertised: object) -> None:
    client, portal = installer
    recipe = {
        "scope": "minecraft", "label": "Minecraft", "default_branch_id": _RELEASE,
        "branches": [{"branch_id": _RELEASE, "label": _RELEASE, "minecraft_loaders": advertised}],
    }
    with patch.object(portal, "_remote_json_async", return_value=recipe):
        response = client.get("/api/app-installer/nodes/erin/apps/minecraft", headers={"x-test-level": "sudo"})
    assert response.status_code == 502 and "invalid release list" in response.text


def test_invalid_release_data_is_not_cached(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = _manifest(_version())
    monkeypatch.setattr(_release_download, "_MAX_METADATA_BYTES", len(manifest))
    get = mock_download(monkeypatch, manifest + b" ", _manifest(_version(), latest="1.11.2"), manifest)
    for error in ("size limit", "invalid release data"):
        with pytest.raises(ValueError, match=error):
            asyncio.run(service.build_recipe(scope="minecraft"))
    assert asyncio.run(service.build_recipe(scope="minecraft")).default_branch_id == "26.4.1"
    assert get.call_count == 3


def test_installed_latest_release_remains_repairable(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, _manifest(_version(), latest=_RELEASE))
    recipe = asyncio.run(service.build_recipe(scope="minecraft"))
    assert "26.4.1" not in {branch.branch_id for branch in recipe.branches}
    assert asyncio.run(installation.runtime_release("26.4.1")).branch_id == "26.4.1"
    assert get.call_count == 1


def test_invalid_java_release_is_not_cached(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    release, runtime = _runtime()
    get = mock_download(monkeypatch, release.replace(b"sha256:", b"unknown:"), release, runtime)
    with pytest.raises(ValueError, match="No verified"):
        asyncio.run(java.ensure_java(17, 6, Mock()))
    assert asyncio.run(java.ensure_java(17, 6, Mock())).is_file()
    assert get.call_count == 3


def test_concurrent_java_requests_share_one_download(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    release, archive = _runtime()
    get = mock_download(monkeypatch, release, archive, archive)

    async def check() -> None:
        first, second = await asyncio.gather(*(java.ensure_java(17, 6, Mock()) for _ in range(2)))
        assert first == second and first.is_file()
        with pytest.raises(ValueError, match="heap size"):
            await java.ensure_java(17, 8, Mock())

    asyncio.run(check())
    assert get.call_count == 2


def test_cached_java_probes_run_independently(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_download(monkeypatch, *_runtime())
    probes = Barrier(2, timeout=3)

    def probe(*_args: object) -> None:
        probes.wait()

    async def check() -> None:
        binary = await java.ensure_java(17, 6, Mock())
        monkeypatch.setattr(java, "_check_java", probe)
        paths = await asyncio.gather(*(java.ensure_java(17, heap, Mock()) for heap in (6, 8)))
        assert paths == [binary, binary]

    asyncio.run(check())


def test_java_checks_a_runtime_published_by_another_process(tmp_path: Path) -> None:
    home = tmp_path / "shared"
    archive = tmp_path / "java.tar.gz"
    archive.write_bytes(_runtime()[1])
    java._publish_runtime(archive, home, 17, 6, Event())
    binary = home / "bin/java"
    original = binary.stat().st_ino
    java._publish_runtime(archive, home, 17, 6, Event())
    assert binary.stat().st_ino == original
    binary.unlink()
    with pytest.raises(ValueError, match="Invalid Java"):
        java._publish_runtime(archive, home, 17, 6, Event())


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
            asyncio.run(installation._prepare_logging(AppVersion(main=release), tmp_path))
    assert not tuple(tmp_path.iterdir())
    assert asyncio.run(installation._prepare_logging(AppVersion(main="1.18.2"), tmp_path)) == base.LaunchSpec()
    logging = asyncio.run(installation._prepare_logging(AppVersion(main="1.17.1"), tmp_path))
    assert logging.arguments == ("-Dlog4j2.formatMsgNoLookups=true",) and not logging.files
    assert get.call_count == 2
    get.side_effect = TimeoutError()
    with pytest.raises(ValueError, match="Cannot reach Minecraft logging configuration"):
        asyncio.run(installation._prepare_logging(AppVersion(main="1.12.2"), tmp_path))
    assert not tuple(tmp_path.iterdir())


def test_existing_instances_retain_config_access(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    app.config_file_read_level_override = Power_Level.admin
    app.config_file_write_level_override = Power_Level.sudo
    assert not app.cfg.managed_install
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
    release, runtime = _runtime(reported="1.8" if failure == "java" else None)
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
    assert app.cfg.managed_install and app.cfg.version == AppVersion(main=_RELEASE, loader="vanilla")
    assert app.cfg.java_major == 17
    assert not app.supports_updates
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


@pytest.mark.parametrize("required", [17, 25])
def test_selected_java_is_checked_before_download_and_saved(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch, required: int,
) -> None:
    version = _version(major=required)
    get = mock_download(monkeypatch, _manifest(version), version, *_runtime(21), _SERVER)
    request = _request(minecraft={"accept_eula": True, "max_heap_gib": 6, "java_major": 21})
    status = asyncio.run(run_install(service, request))
    if required > 21:
        assert status.state is NodeAppInstallState.FAILED
        assert "requires Java 25" in (status.detail or "")
        assert get.call_count == 2
        return
    assert status.state is NodeAppInstallState.READY and status.app_name
    app = service._resolve_manager(None).apps[status.app_name]
    assert isinstance(app, Minecraft) and app.cfg.java_major == 21
    assert "temurin-21-" in (app.directory / "run.sh").read_text()
    assert json.loads(Path("apps/minecraft/instances.json").read_text())["alpha"]["java_major"] == 21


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

    def tabs(expected_loader: MinecraftLoader | None) -> set[WorkspaceSection]:
        entry = NodeAppEntry.from_mapping(node.build_property_entry(app).to_mapping())
        assert entry.minecraft_loader is expected_loader
        return {tab.id for tab in workspace_tabs(entry, Power_Level.root)}

    async def check() -> None:
        initial = tabs(MinecraftLoader.FABRIC if fabric_installed else None)
        assert WorkspaceSection.MODS in initial
        await app._matchers.match_runtime("Starting minecraft server version 1.20.1")
        detected = tabs(MinecraftLoader.FABRIC if fabric_installed else MinecraftLoader.VANILLA)
        assert detected == (initial if fabric_installed else initial - {WorkspaceSection.MODS})
        await app._matchers.match_runtime("Loading Minecraft 1.20.1 with Fabric Loader 0.16.1")
        assert tabs(MinecraftLoader.FABRIC) == initial

    with patch.object(app, "persist_instance_config_overrides"):
        asyncio.run(check())


def _minecraft_with_fabric_log(directory: Path, game: str, build: str) -> Minecraft:
    log = directory / "logs/latest.log"
    log.parent.mkdir()
    log.write_text(f"Loading Minecraft {game} with Fabric Loader {build}")
    return minecraft_with_mods(directory)


def test_legacy_fabric_tracks_launcher_and_live_versions(tmp_path: Path) -> None:
    launcher = tmp_path / "legacy-fabric-server-launch.jar"
    launcher.touch()
    app = _minecraft_with_fabric_log(tmp_path, "1.8.9", "0.16.0")
    assert app.cfg.version == AppVersion(main="1.8.9", loader="legacy_fabric", framework="0.16.0")

    async def check() -> None:
        message = "Loading Minecraft 1.8.9 with Fabric Loader 0.16.1"
        await app._matchers.match_runtime(message)
        assert app.cfg.version == AppVersion(main="1.8.9", loader="legacy_fabric", framework="0.16.1")
        launcher.unlink()
        await app._matchers.match_runtime(message)
        assert app.cfg.version == AppVersion(main="1.8.9", loader="fabric", framework="0.16.1")

    with patch.object(app, "persist_instance_config_overrides"):
        asyncio.run(check())


def test_loader_does_not_inherit_an_unrelated_build(tmp_path: Path) -> None:
    (tmp_path / "quilt-server-launch.jar").touch()
    app = _minecraft_with_fabric_log(tmp_path, "1.20.1", "0.16.1")
    assert app.cfg.version == AppVersion(main="1.20.1", loader="quilt")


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


def _modded_request(loader: str, version: str, game: str = _DUAL_RELEASE) -> NodeAppInstallRequest:
    return _request(branch_id=game, minecraft={
        "accept_eula": True, "max_heap_gib": 6, "mod_loader": {"loader": loader, "version": version},
    })


_FABRIC_LIST = json.dumps([
    {"loader": {"version": version, "stable": version == "0.20.1"}}
    for version in ("0.20.2-beta", "0.20.1", "0.19.9", "0.19.10", "0.3.6+build.147", "0.2.0.56")
]).encode()
_NEO_LIST = b'{"versions":["21.10.1","21.1.9","21.1.10","21.1.11-beta","20.1.1"]}'
_FORGE_LIST = b'{"1.20.1":["1.20.1-47.0.9","1.20.1-47.0.10","1.20.1-47.0.11","1.20.1-47.0.12-beta"]}'
_FORGE_PROMOS = b'{"promos":{"1.20.1-recommended":"47.0.10","1.20.1-latest":"47.0.11"}}'


def test_loader_catalog_permissions_and_identity(installer: InstallerFixture) -> None:
    client, portal = installer
    path = "/app-installer/minecraft/1.21.1/loaders/fabric"
    url = "/api/app-installer/nodes/erin" + path.removeprefix("/app-installer")
    reply = {"game_version": "1.21.1", "loader": "fabric", "stable": ["0.20.1"], "prereleases": []}
    with patch.object(portal, "_remote_json_async", return_value=reply) as remote:
        assert client.get(url, headers={"x-test-level": "admin"}).status_code == 403
        assert client.get(url.replace("1.21.1", "1.12.1"), headers={"x-test-level": "sudo"}).status_code == 422
        assert client.get(url.replace("1.21.1", "1.12.2"), headers={"x-test-level": "sudo"}).status_code == 400
        unsupported = url.replace("1.21.1/loaders/fabric", "1.20.1/loaders/neoforge")
        assert client.get(unsupported, headers={"x-test-level": "sudo"}).status_code == 400
        remote.assert_not_called()
        response = client.get(url, headers={"x-test-level": "sudo"})
        assert response.status_code == 200, response.text
        assert response.json() == reply
        assert remote.await_args and remote.await_args.kwargs["path"] == path
        for stable in ([], ["0.20.1", "0.20.1"], ["0.20.1-beta"], ["0.12.12"], ["0.19.9", "0.19.10"]):
            remote.return_value = {**reply, "stable": stable}
            invalid = client.get(url, headers={"x-test-level": "sudo"})
            assert invalid.status_code == 502 and "invalid loader list" in invalid.text
        remote.return_value = {**reply, "loader": "neoforge", "stable": ["21.1.9"]}
        assert client.get(url, headers={"x-test-level": "sudo"}).status_code == 409
        older = url.replace("1.21.1", "1.16.5")
        remote.return_value = reply
        assert client.get(older, headers={"x-test-level": "sudo"}).status_code == 409
        remote.return_value = {**reply, "game_version": "1.16.5"}
        assert client.get(older, headers={"x-test-level": "sudo"}).status_code == 200
        remote.return_value = {**reply, "prereleases": ["0.15.11-beta"]}
        assert client.get(url, headers={"x-test-level": "sudo"}).status_code == 502


@pytest.mark.parametrize("endpoint", ["preflight", "jobs"])
def test_incompatible_loader_never_reaches_remote_node(installer: InstallerFixture, endpoint: str) -> None:
    client, portal = installer
    payload = _modded_request("fabric", "0.12.12", "1.16.5").model_dump(mode="json")
    payload["branch_id"] = "1.20.1"
    with patch.object(portal, "_remote_json_async") as remote:
        response = client.post(
            f"/api/app-installer/nodes/erin/{endpoint}", json=payload, headers={"x-test-level": "sudo"},
        )
        assert response.status_code == 422
        remote.assert_not_called()


@pytest.mark.parametrize("loader,version", [("forge", "1.2.3"), ("vanilla", "1.2.3"), ("fabric", ""), ("neoforge", "../lib")])
def test_invalid_loader_request(loader: str, version: str) -> None:
    with pytest.raises(ValidationError):
        _modded_request(loader, version)


def test_loader_build_validation(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, _manifest(_version(), _DUAL_RELEASE), _FABRIC_LIST, _NEO_LIST)

    async def check() -> None:
        unsupported: tuple[tuple[InstallableLoader, str], ...] = (
            (MinecraftLoader.NEOFORGE, _RELEASE), (MinecraftLoader.FABRIC, "1.12.2"),
        )
        for loader, game in unsupported:
            with pytest.raises(ValueError, match="unavailable"):
                await service.minecraft_loaders(game, loader)
        cases: tuple[tuple[InstallableLoader, tuple[str, ...], str], ...] = (
            (MinecraftLoader.FABRIC, ("0.20.1", "0.19.10", "0.19.9"), "0.20.2-beta"),
            (MinecraftLoader.NEOFORGE, ("21.1.10", "21.1.9"), "21.1.11-beta"),
        )
        for loader, stable, preview in cases:
            catalog = await service.minecraft_loaders(_DUAL_RELEASE, loader)
            assert catalog.stable == stable and catalog.prereleases == (preview,)
            await service.preflight_install(actor_user_id=42, request=_modded_request(loader, preview))
            missing = _modded_request(loader, "0.19.8" if loader is MinecraftLoader.FABRIC else "21.1.8")
            for submit in (service.preflight_install, service.start_install):
                with pytest.raises(ValueError, match="unavailable"):
                    await submit(actor_user_id=42, request=missing)

    asyncio.run(check())
    assert get.call_count == 3
    assert not config.APP_PATH.exists()


@pytest.mark.parametrize("game,minimum", [
    ("1.16.5", "0.12.12"), ("1.18.2", "0.13.3"), ("1.19.2", "0.14.6"), ("1.20.1", "0.14.19"),
    ("1.21.1", "0.15.11"), ("1.21.11", "0.18.1"), ("26.4.1", "0.20.1"),
])
def test_fabric_catalog_filters_older_builds(game: str, minimum: str) -> None:
    prefix, _, patch_number = minimum.rpartition(".")
    previous = f"{prefix}.{int(patch_number) - 1}"
    data = json.dumps([
        {"loader": {"version": version, "stable": version == minimum}}
        for version in (previous, f"{minimum}-beta", minimum, "0.21.0-beta")
    ]).encode()
    catalog = FabricInstall.parse_catalog(data, game)
    assert catalog.stable == (minimum,)
    assert catalog.prereleases == ("0.21.0-beta",)


def test_fabric_builds_are_scoped_to_the_selected_game(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = b'[{"loader":{"version":"0.12.12","stable":false}},{"loader":{"version":"0.20.1","stable":true}}]'
    get = mock_download(monkeypatch, _manifest(_version()), catalog, catalog)

    async def check() -> None:
        await service.preflight_install(actor_user_id=42, request=_modded_request("fabric", "0.12.12", "1.16.5"))
        newer = await service.minecraft_loaders("1.20.1", MinecraftLoader.FABRIC)
        assert newer.stable == ("0.20.1",)
        with pytest.raises(ValidationError, match="unavailable"):
            _modded_request("fabric", "0.12.12", "1.20.1")

    asyncio.run(check())
    assert get.call_count == 3
    assert not config.APP_PATH.exists()


@pytest.mark.parametrize("stable,previews", [
    ((), ("47.0.11",)), (("47.0.10",), ("47.0.9",)), (("47.0.010", "47.0.10"), ()),
])
def test_forge_rejects_misleading_catalog(stable: tuple[str, ...], previews: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError):
        MinecraftLoaderCatalog(loader=MinecraftLoader.FORGE, game_version=_RELEASE, stable=stable, prereleases=previews)


def test_loader_range_bounds() -> None:
    maximum = (14, 23, 5, 2860)
    support = LoaderRange(maximum=maximum)
    assert support.version_key("14.23.5.2860") == maximum
    assert support.version_key("14.23.5") is None
    with pytest.raises(ValueError, match="bounds"):
        LoaderRange(minimum=(14, 23, 5), maximum=maximum)
    with pytest.raises(ValueError, match="bounds"):
        LoaderRange(minimum=(14, 23, 5, 2861), maximum=maximum)


def test_loader_catalog_natural_order_and_no_stable_builds() -> None:
    releases = b'{"versions":["21.1.1-beta.2","21.1.1-beta.10","21.1.1-beta9","21.1.1-beta.2","21.1.1-dev+build.2"]}'
    catalog = NeoForgeInstall.parse_catalog(releases, _DUAL_RELEASE)
    assert catalog.stable == ()
    assert catalog.prereleases == ("21.1.1-beta.10", "21.1.1-beta9", "21.1.1-beta.2")
    fabric = b'[{"loader":{"version":"0.21.0-beta","stable":false}},{"loader":{"version":"0.21.0","stable":false}}]'
    catalog = FabricInstall.parse_catalog(fabric, _DUAL_RELEASE)
    assert catalog.stable == () and catalog.prereleases == ("0.21.0", "0.21.0-beta")


def test_oversized_loader_versions_cannot_break_discovery() -> None:
    oversized = "1" * 70
    fabric = json.dumps([
        {"loader": {"version": "0.20.1", "stable": True}},
        {"loader": {"version": f"0.21.{oversized}", "stable": False}},
    ]).encode()
    neo = json.dumps({"versions": ["21.1.9", f"21.1.{oversized}"]}).encode()
    assert FabricInstall.parse_catalog(fabric, _DUAL_RELEASE).stable == ("0.20.1",)
    assert NeoForgeInstall.parse_catalog(neo, _DUAL_RELEASE).stable == ("21.1.9",)


@pytest.mark.parametrize("game,major", [("1.20.1", 47), ("1.19.2", 43), ("1.18.2", 40)])
def test_forge_recommendations(monkeypatch: pytest.MonkeyPatch, game: str, major: int) -> None:
    builds = ["0.9", "0.10", "0.11", "0.10-beta", "0.11", "invalid"]
    versions = [f"{game}-{major}.{build}" for build in builds] + [f"{game}-99.0.1", f"1.16.5-{major}.0.7"]
    get = mock_download(
        monkeypatch, json.dumps({game: versions}).encode(),
        json.dumps({"promos": {f"{game}-recommended": f"{major}.0.10", f"{game}-latest": f"{major}.0.11"}}).encode(),
    )
    catalog = asyncio.run(ForgeInstall.discover(game))
    assert get.call_count == 2
    assert catalog.stable == (f"{major}.0.10", f"{major}.0.9")
    assert catalog.prereleases == (f"{major}.0.11", f"{major}.0.10-beta")
    with pytest.raises(ValidationError, match="unavailable"):
        _modded_request("forge", "99.0.1", game)


@pytest.mark.parametrize("game,minimum,recommended,latest,invalid", [
    ("1.12.2", "14.23.5.2854", "14.23.5.2859", "14.23.5.2860",
     ("14.23.5.2852", "14.23.5.2861", "14.23.5.2864", "14.23.5", "14.23.5.2854-beta")),
    ("1.16.5", "36.2.26", "36.2.34", "36.2.42", ("36.2.25", "36.2.26-beta", "36.2.33.1", "37.0.0")),
])
def test_legacy_forge_limits(
    monkeypatch: pytest.MonkeyPatch, game: str, minimum: str, recommended: str, latest: str, invalid: tuple[str, ...],
) -> None:
    releases = [f"{game}-{build}" for build in (*invalid, latest, minimum, recommended)]
    mock_download(
        monkeypatch, json.dumps({game: releases}).encode(),
        json.dumps({"promos": {f"{game}-recommended": recommended}}).encode(),
    )
    catalog = asyncio.run(ForgeInstall.discover(game))
    assert catalog.stable == (recommended, minimum)
    assert catalog.prereleases == (latest,)
    for build in invalid:
        with pytest.raises(ValidationError):
            _modded_request("forge", build, game)


def test_forge_retries_invalid_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    get = mock_download(monkeypatch, b"{}", b"invalid", _FORGE_LIST, _FORGE_PROMOS)
    with pytest.raises(ValueError, match="Forge returned invalid release data"):
        asyncio.run(ForgeInstall.discover(_RELEASE))
    assert asyncio.run(ForgeInstall.discover(_RELEASE)).stable[0] == "47.0.10"
    assert get.call_count == 4


def test_forge_shares_metadata_across_games(monkeypatch: pytest.MonkeyPatch) -> None:
    releases = b'{"1.20.1":["1.20.1-47.0.10"],"1.19.2":["1.19.2-43.5.0"]}'
    promos = b'{"promos":{"1.20.1-recommended":"47.0.10","1.19.2-recommended":"43.5.0"}}'
    get = mock_download(monkeypatch, releases, promos)

    async def check() -> None:
        first, second = await asyncio.gather(
            loaders.loader_catalog(_RELEASE, MinecraftLoader.FORGE),
            loaders.loader_catalog("1.19.2", MinecraftLoader.FORGE),
        )
        assert first.stable == ("47.0.10",)
        assert second.stable == ("43.5.0",)
        assert await loaders.loader_catalog(_RELEASE, MinecraftLoader.FORGE) is first

    asyncio.run(check())
    assert get.call_count == 2


@pytest.mark.parametrize("promotions", [
    _FORGE_PROMOS, b'{"promos":{"1.20.1-recommended":"47.0.10","1.19.2-recommended":null}}',
])
def test_forge_retries_missing_game_without_blocking_other_games(
    monkeypatch: pytest.MonkeyPatch, promotions: bytes,
) -> None:
    get = mock_download(monkeypatch, _FORGE_LIST, promotions, _FORGE_LIST, promotions)
    with pytest.raises(ValueError, match="recommended build"):
        asyncio.run(ForgeInstall.discover("1.19.2"))
    assert asyncio.run(ForgeInstall.discover(_RELEASE)).stable[0] == "47.0.10"
    assert get.call_count == 2
    with pytest.raises(ValueError, match="recommended build"):
        asyncio.run(ForgeInstall.discover("1.19.2"))
    assert get.call_count == 4


@pytest.mark.parametrize("recommended", ["", "47.0.13", "47.0.12-beta", "43.5.0"])
def test_forge_rejects_invalid_recommendation(monkeypatch: pytest.MonkeyPatch, recommended: str) -> None:
    promos = {"1.20.1-recommended": recommended} if recommended else {}
    mock_download(monkeypatch, _FORGE_LIST, json.dumps({"promos": promos}).encode())
    with pytest.raises(ValueError, match="recommended build"):
        asyncio.run(ForgeInstall.discover(_RELEASE))


_FORGE_ARGS = (
    "-p libraries/bootstrap.jar\n"
    "-DlegacyClassPath=libraries/bootstrap.jar:libraries/resources.jar\n"
    "cpw.mods.bootstraplauncher.BootstrapLauncher\n--launchTarget forgeserver\n"
)


def _forge_resources(game: str) -> dict[str, dict[str, str]]:
    return {
        f"MC_{kind.upper()}": {"server": f"[net.minecraft:server:{game}-20230612.114412:{kind}]"}
        for kind in ("srg", "extra")
    }


def _forge_installer(game: str, profile: str | None, arguments: str = _FORGE_ARGS) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("install_profile.json", json.dumps({
            "minecraft": game, "version": profile, "data": _forge_resources(game),
            "libraries": [{"name": "net.minecraftforge:fmlcore:1.20.1-47.0.10"}],
            "serverJarPath": "{LIBRARY_DIR}/net/minecraft/server/{MINECRAFT_VERSION}/server-{MINECRAFT_VERSION}.jar",
        }))
        archive.writestr("data/unix_args.txt", arguments)
    return data.getvalue()


@pytest.mark.parametrize("profile", [None, "1.20.1-forge-47.0.11", "neoforge-47.0.10", "1.19.2-forge-47.0.10"])
def test_forge_checks_profile_before_execution(tmp_path: Path, profile: str | None) -> None:
    plan = ForgeInstall("47.0.10", _RELEASE, tmp_path, tmp_path / "java")
    jar = tmp_path / "installer.jar"
    jar.write_bytes(_forge_installer(_RELEASE, profile))
    with patch.object(LoaderInstall, "_run_installer") as run, pytest.raises(ValueError, match="installer profile"):
        plan.install(jar, Event())
    run.assert_not_called()


@pytest.mark.parametrize("arguments", ["", "-p libraries/bootstrap.jar", _FORGE_ARGS.replace("resources", "../external")])
def test_forge_checks_launch_paths_before_execution(tmp_path: Path, arguments: str) -> None:
    plan = ForgeInstall("47.0.10", _RELEASE, tmp_path, tmp_path / "java")
    jar = tmp_path / "installer.jar"
    jar.write_bytes(_forge_installer(_RELEASE, "1.20.1-forge-47.0.10", arguments))
    with patch.object(LoaderInstall, "_run_installer") as run, pytest.raises(ValueError, match="class path"):
        plan.install(jar, Event())
    run.assert_not_called()


@pytest.mark.parametrize("failure,error", [
    ("arguments", ValueError), ("module", FileNotFoundError), ("resource", zipfile.BadZipFile), ("empty", ValueError),
    ("srg", FileNotFoundError), ("fmlcore", FileNotFoundError),
])
def test_forge_rejects_incomplete_launch_files(
    tmp_path: Path, failure: Literal["arguments", "module", "resource", "empty", "srg", "fmlcore"], error: type[Exception],
) -> None:
    java = tmp_path / "java"
    java.touch()
    plan = ForgeInstall("47.0.10", _RELEASE, tmp_path, java)
    jar = tmp_path / "installer.jar"
    jar.write_bytes(_forge_installer(_RELEASE, "1.20.1-forge-47.0.10"))
    _fake_installer(plan, jar, ("--installServer",), Event())
    if failure == "arguments":
        next(tmp_path.rglob("unix_args.txt")).write_text("other")
    elif failure == "module":
        (tmp_path / "libraries/bootstrap.jar").unlink()
    elif failure == "resource":
        (tmp_path / "libraries/resources.jar").write_bytes(b"corrupt")
    elif failure in ("srg", "fmlcore"):
        next(tmp_path.rglob(f"*{failure}*.jar")).unlink()
    else:
        _write_library(tmp_path / "libraries/resources.jar", data=b"")
    with patch.object(LoaderInstall, "_run_installer"), pytest.raises(error):
        plan.install(jar, Event())


def _write_library(path: Path, member: str = "Example.class", data: bytes = b"fixture") -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, data)


def _legacy_installer(game: str, build: str) -> bytes:
    coordinate = f"{game}-{build}"
    main = "net.minecraftforge.server.ServerMain"
    libraries = "libraries/dependency.jar"
    if game == "1.12.2":
        main = "net.minecraftforge.fml.relauncher.ServerLaunchWrapper"
        libraries += f" minecraft_server.{game}.jar"
    launcher = io.BytesIO()
    with zipfile.ZipFile(launcher, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", f"Main-Class: {main}\nClass-Path: {libraries}\n")
        archive.writestr(main.replace(".", "/") + ".class", b"launcher")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("install_profile.json", json.dumps({
            "minecraft": game, "version": f"{game}-forge-{build}", "path": f"net.minecraftforge:forge:{coordinate}",
            "data": _forge_resources(game) if game != "1.12.2" else {},
        }))
        archive.writestr(f"maven/net/minecraftforge/forge/{coordinate}/forge-{coordinate}.jar", launcher.getvalue())
    return data.getvalue()


def _fabric_launcher(directory: Path, version: str, dependency: str) -> None:
    library = Path(f"libraries/net/fabricmc/fabric-loader/{version}/fabric-loader-{version}.jar")
    (directory / library.parent).mkdir(parents=True)
    _write_library(directory / library, "example/Launcher.class")
    with zipfile.ZipFile(directory / "fabric-server-launch.jar", "w") as archive:
        archive.writestr(
            "META-INF/MANIFEST.MF",
            f"Main-Class: example.Launcher\nClass-Path: {dependency} {library.parent.as_posix()}/\n {library.name}\n",
        )


def _fake_installer(
    plan: LoaderInstall, installer: Path, arguments: tuple[str, ...], cancelled: Event,
) -> None:
    directory = plan.directory
    assert installer.is_file() and plan.java.is_file() and not cancelled.is_set()
    assert not (directory / "server.properties").exists()
    if plan.loader is MinecraftLoader.FABRIC:
        version = plan.version
        assert arguments == ("server", "-dir", ".", "-mcversion", plan.game_version, "-loader", version)
        dependency = "libraries/net/fabricmc/intermediary/mappings.jar"
        _fabric_launcher(directory, version, dependency)
        (directory / "libraries/extra.jar").write_bytes(b"installer only")
        (directory / dependency).parent.mkdir()
        _write_library(directory / dependency, "mappings/mappings.tiny")
    else:
        assert isinstance(plan, ForgeServerInstall)
        assert arguments == ("--installServer",)
        libraries = directory / "libraries" / plan.artifact / plan.artifact_version
        libraries.mkdir(parents=True)
        if plan.game_version in ("1.16.5", "1.12.2"):
            assert (directory / f"minecraft_server.{plan.game_version}.jar").read_bytes() == _SERVER
            name = f"forge-{plan.artifact_version}.jar"
            with zipfile.ZipFile(installer) as archive:
                (directory / name).write_bytes(archive.read(f"maven/{plan.artifact}/{plan.artifact_version}/{name}"))
            _write_library(directory / "libraries/dependency.jar")
            if plan.game_version == "1.12.2":
                return
        else:
            (libraries / "unix_args.txt").write_text(_FORGE_ARGS)
            if plan.loader is MinecraftLoader.FORGE:
                core = directory / "libraries/net/minecraftforge/fmlcore" / plan.artifact_version
                core.mkdir(parents=True)
                _write_library(core / f"fmlcore-{plan.artifact_version}.jar")
            _write_library(directory / "libraries/bootstrap.jar")
            _write_library(directory / "libraries/resources.jar", "data/pack.mcmeta")
            (directory / "user_jvm_args.txt").touch()
            (directory / "run.sh").write_text("java")
        version = f"{plan.game_version}-20230612.114412"
        resources = directory / "libraries/net/minecraft/server" / version
        resources.mkdir(parents=True)
        for kind in ("srg", "extra"):
            _write_library(resources / f"server-{version}-{kind}.jar")
        for kind in ("server", "universal"):
            _write_library(libraries / f"{plan.loader}-{plan.artifact_version}-{kind}.jar")


@pytest.mark.parametrize("failure", ["launcher", "dependency", "patched_server"])
def test_legacy_forge_rejects_incomplete_install(
    tmp_path: Path, failure: Literal["launcher", "dependency", "patched_server"],
) -> None:
    game, build = "1.16.5", "36.2.34"
    java = tmp_path / "java"
    java.touch()
    plan = ForgeInstall(build, game, tmp_path, java)
    plan.server_jar.write_bytes(_SERVER)
    installer = tmp_path / "installer.jar"
    installer.write_bytes(_legacy_installer(game, build))
    _fake_installer(plan, installer, ("--installServer",), Event())
    if failure == "launcher":
        (tmp_path / f"forge-{game}-{build}.jar").write_bytes(b"changed")
    elif failure == "dependency":
        (tmp_path / "libraries/dependency.jar").unlink()
    else:
        next(tmp_path.rglob("*-server.jar")).unlink()
    with patch.object(LoaderInstall, "_run_installer"), pytest.raises(
        ValueError if failure == "launcher" else FileNotFoundError,
    ):
        plan.install(installer, Event())


@pytest.mark.parametrize("dependency,error", [
    ("libraries/missing.jar", FileNotFoundError),
    ("libraries/empty.jar", ValueError),
    ("libraries/../external.jar", ValueError),
    ("https://example.org/remote.jar", ValueError),
])
def test_fabric_rejects_invalid_classpath(tmp_path: Path, dependency: str, error: type[Exception]) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    _fabric_launcher(tmp_path, plan.version, dependency)
    _write_library(tmp_path / "libraries/empty.jar", data=b"")
    _write_library(tmp_path / "external.jar")
    with patch.object(LoaderInstall, "_run_installer"), pytest.raises(error):
        plan.install(tmp_path / "installer.jar", Event())


@pytest.mark.parametrize("other", [
    "libraries/net/fabricmc/fabric-loader/0.19.10/fabric-loader-0.19.10.jar",
    "libraries/dependency.jar",
    "fabric-server-launch.jar",
])
def test_fabric_rejects_a_shadowed_entry_point(tmp_path: Path, other: str) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    if other == "fabric-server-launch.jar":
        _fabric_launcher(tmp_path, plan.version, "")
        with zipfile.ZipFile(tmp_path / other, "a") as archive:
            archive.writestr("example/Launcher.class", b"other")
    else:
        _fabric_launcher(tmp_path, plan.version, other)
        (tmp_path / other).parent.mkdir(exist_ok=True)
        _write_library(tmp_path / other, "example/Launcher.class")
    with patch.object(LoaderInstall, "_run_installer"), pytest.raises(ValueError, match="selected loader"):
        plan.install(tmp_path / "installer.jar", Event())


def test_cancellation_stops_library_checks(tmp_path: Path) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    _fabric_launcher(tmp_path, plan.version, "libraries/dependency.jar")
    _write_library(tmp_path / "libraries/dependency.jar")
    cancelled = Event()
    with (
        patch.object(LoaderInstall, "_run_installer"),
        patch.object(zipfile.ZipFile, "testzip", side_effect=cancelled.set) as check,
        pytest.raises(InterruptedError),
    ):
        plan.install(tmp_path / "installer.jar", cancelled)
    check.assert_called_once()


def _check_runtime_repair(
    updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch, *downloads: bytes,
) -> None:
    """Rebuild an empty library tree from the verified files alone."""
    directory = updater.app.directory
    user_args = directory / "user_jvm_args.txt"
    has_args = user_args.exists()
    if has_args:
        user_args.write_text("-XX:+UseG1GC\n")
    libraries = directory / "libraries"
    installer_only = libraries / "extra.jar"
    installer_only.unlink(missing_ok=True)
    files = [path for path in libraries.rglob("*") if path.is_file()]
    files.extend(path for path in directory.iterdir() if path.suffix in (".jar", ".xml", ".sh"))
    for path in files:
        path.unlink()
    mock_download(monkeypatch, *downloads)

    async def repair() -> None:
        await updater.check_releases(manual=False)
        await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater))

    asyncio.run(repair())
    assert all(path.is_file() for path in files)
    assert not installer_only.exists()
    if has_args:
        assert user_args.read_text() == "-XX:+UseG1GC\n"


@pytest.mark.parametrize("loader,release,version,catalog,profile,launch", [
    (MinecraftLoader.FABRIC, _DUAL_RELEASE, "0.20.1", (_FABRIC_LIST,), None, ("-jar", "fabric-server-launch.jar")),
    (MinecraftLoader.FORGE, _RELEASE, "47.0.10", (_FORGE_LIST, _FORGE_PROMOS), "1.20.1-forge-47.0.10",
     ("@user_jvm_args.txt", "@libraries/net/minecraftforge/forge/1.20.1-47.0.10/unix_args.txt")),
    (MinecraftLoader.NEOFORGE, _DUAL_RELEASE, "21.1.10", (_NEO_LIST,), "neoforge-21.1.10",
     ("@user_jvm_args.txt", "@libraries/net/neoforged/neoforge/21.1.10/unix_args.txt")),
])
@pytest.mark.parametrize("failure", [None, "checksum", "library", "classes", "server"])
def test_loader_installation(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch, loader: InstallableLoader,
    release: str, version: str, catalog: tuple[bytes, ...], profile: str | None, launch: tuple[str, ...],
    failure: Literal["checksum", "library", "classes", "server"] | None,
) -> None:
    game = _version(game=release)
    fabric = loader is MinecraftLoader.FABRIC
    installer = _forge_installer(release, profile) if profile else b"fabric"
    digest = hashlib.sha256(installer).hexdigest()
    monkeypatch.setattr(fabric_loader, "_FABRIC_INSTALLER_SHA256", digest)

    def install(plan: LoaderInstall, jar: Path, args: tuple[str, ...], cancelled: Event) -> None:
        _fake_installer(plan, jar, args, cancelled)
        if failure in ("library", "classes"):
            library = next(plan.directory.rglob("fabric-loader-*.jar" if fabric else "*-universal.jar"))
            if failure == "library":
                library.write_bytes(b"")
            else:
                _write_library(library, "Other.class" if fabric else "readme.txt")
        elif failure == "server":
            plan.server_jar.write_bytes(b"modified")

    monkeypatch.setattr(LoaderInstall, "_run_installer", install)
    mock_download(
        monkeypatch, _manifest(game, release), *catalog,
        game, *_runtime(minecraft_java_versions(release)[0]), _SERVER, *(() if fabric else (digest.encode(),)),
        b"corrupt" if failure == "checksum" else installer,
    )
    request = _modded_request(loader, version, release)
    status = asyncio.run(run_install(service, request))
    assert status.minecraft_loader is loader
    assert NodeAppInstallStatus.from_mapping(status.to_mapping()) == status
    directory = config.APP_PATH / request.subfolder
    assert not tuple(config.APP_PATH.glob(".*.install-*"))
    if failure:
        assert status.state is NodeAppInstallState.FAILED
        errors = {
            "checksum": "SHA-256", "library": "incomplete", "server": "SHA-1",
            "classes": "incomplete" if fabric else "No classes",
        }
        assert errors[failure] in (status.detail or "")
        assert not directory.exists() and not Path("apps/minecraft/instances.json").exists()
        return
    assert status.state is NodeAppInstallState.READY, status.detail
    assert status.app_name
    app = service._resolve_manager(None).apps[status.app_name]
    assert isinstance(app, Minecraft) and app.cfg.managed_modded
    assert app.cfg.max_heap_gib == 6 and isinstance(app.updater, MinecraftUpdater)
    assert app.cfg.java_major == minecraft_java_versions(release)[0]
    assert app.cfg.version == AppVersion(main=release, loader=loader, framework=version)
    assert app.mods is not None and app.mod_catalog is not None
    assert app.config_file_read_level_for_root("server") == Power_Level.root
    assert "APP_COMM_PASS" not in app._process_environment()
    assert not tuple(directory.rglob("installer.jar"))
    command = shlex.split((directory / "run.sh").read_text(), comments=True)
    assert command[0] == "exec" and Path(command[1]).is_file()
    assert command[2:] == ["-Xmx6G", *launch, "nogui"]
    (directory / "libraries/net/minecraftforge/forge/1.21.1-52.1.10").mkdir(parents=True)
    runtime = _detect_minecraft_runtime(directory=directory, server_log=None, cfg=app.cfg)
    assert runtime and runtime.version == app.cfg.version
    asyncio.run(app._matchers.match_runtime("Loading Minecraft 1.21.1 with Fabric Loader 0.16.1"))
    assert app.cfg.version == runtime.version
    stats = asyncio.run(NodeApiService().build_app_runtime_summary(app, include_storage=False, include_footprint=False))
    assert NodeAppRuntimeSummary.from_mapping(stats.to_mapping()).minecraft_loader is loader
    _check_runtime_repair(app.updater, monkeypatch, game, _SERVER, *(() if fabric else (digest.encode(),)), installer)


@pytest.fixture
def fabric_updater(service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch) -> MinecraftUpdater:
    game = _version(game=_DUAL_RELEASE)
    monkeypatch.setattr(fabric_loader, "_FABRIC_INSTALLER_SHA256", hashlib.sha256(b"fabric").hexdigest())
    monkeypatch.setattr(LoaderInstall, "_run_installer", _fake_installer)
    mock_download(monkeypatch, _manifest(game, _DUAL_RELEASE), _FABRIC_LIST, game, *_runtime(21), _SERVER, b"fabric")
    status = asyncio.run(run_install(service, _modded_request("fabric", "0.19.10")))
    assert status.app_name and status.state is NodeAppInstallState.READY
    updater = service._resolve_manager(None).apps[status.app_name].updater
    assert isinstance(updater, MinecraftUpdater)
    asyncio.run(updater.check_releases(manual=False))
    return updater


def test_app_listing_scans_kubejs_off_the_event_loop(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    asset = app.directory / "kubejs/assets/icon.png"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"icon")
    node = NodeApiService()
    owner = get_ident()
    scan = node._client_packs.kubejs_scripts

    def read_files(instance: Minecraft) -> tuple[ClientPackKubeJsScript, ...]:
        assert get_ident() != owner
        return scan(instance)

    with patch.object(node._client_packs, "kubejs_scripts", side_effect=read_files):
        entry = asyncio.run(node.build_app_entry(app))
    assert [file.relative_path for file in entry.client_pack_kubejs_scripts] == ["assets/icon.png"]


def test_detected_loader_change_invalidates_an_unmanaged_pack(tmp_path: Path) -> None:
    app = minecraft_with_mods(tmp_path)
    line = "Loading Minecraft 1.20.1 with Fabric Loader "
    asyncio.run(app._matchers.match_runtime(line + "0.16.1"))
    app.publish_client_pack("a" * 64, changelog="First release.")
    with patch.object(app, "persist_instance_config_overrides") as persist:
        asyncio.run(app._matchers.match_runtime(line + "0.16.1"))
        assert not app.has_unpublished_client_pack_changes
        asyncio.run(app._matchers.match_runtime(line + "0.16.2"))
        assert app.has_unpublished_client_pack_changes
        persist.assert_called_once_with()


def test_empty_pack_lists_replace_saved_instance_values(fabric_updater: MinecraftUpdater) -> None:
    app = fabric_updater.app
    assert isinstance(app, Minecraft)
    mod = ClientPackModSnapshot(name="example.jar", friendly="Example")
    store = AppInstanceStore(app.file_instances)
    app.cfg.client_pack_excluded_kubejs_scripts = ("client_scripts/ui.js",)
    app.publish_client_pack("a" * 64, changelog="First release.", mods=(mod,))
    saved = store.instance(app.cfg.instance_key)
    assert saved["client_pack_published_mods"] == [mod.model_dump(mode="json")]
    assert saved["client_pack_excluded_kubejs_scripts"] == ["client_scripts/ui.js"]

    app.cfg.client_pack_excluded_kubejs_scripts = ()
    app.publish_client_pack("b" * 64, changelog="Scripts only.", mods=())
    saved = store.instance(app.cfg.instance_key)
    assert saved["client_pack_published_mods"] == []
    assert saved["client_pack_excluded_kubejs_scripts"] == []


def test_mixed_prerelease_numbers_require_downgrade_consent(
    fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = fabric_updater.app
    app.cfg.version = AppVersion(main=_DUAL_RELEASE, loader="fabric", framework="0.20.2-beta10")
    mock_download(monkeypatch, b'[{"loader":{"version":"0.20.2-beta.2","stable":false}}]')
    asyncio.run(fabric_updater.refresh())
    with pytest.raises(RuntimeError, match="downgrade"):
        fabric_updater.review(AppUpdateOperationKind.UPDATE, reviewed_target(fabric_updater, "0.20.2-beta.2"))


def test_java_switch_preserves_client_pack_and_survives_loader_changes(
    fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater = fabric_updater
    app = updater.app
    assert isinstance(app, Minecraft)
    app.publish_client_pack("a" * 64, changelog="Initial release.")
    verify = AppUpdateOperationKind.VERIFY
    current = reviewed_target(updater)
    server_identity = app.check_mods("server").runtime
    client_identity = app.check_mods("client").runtime
    with pytest.raises(ValueError, match="Java 17"):
        updater.review(verify, current.model_copy(update={"java_major": 17}))
    target = current.model_copy(update={"java_major": 25})
    version = _version(game=_DUAL_RELEASE)

    async def exercise() -> None:
        mock_download(monkeypatch, version, *_runtime(25), _SERVER, b"fabric")
        original_fields = app.cfg.model_fields_set.copy()
        with patch.object(app, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with pytest.raises(RuntimeError, match="Restored"):
                await start_update(updater, verify, target)
        assert app.cfg.model_fields_set == original_fields
        script = app.directory / "run.sh"
        assert app.cfg.java_major == 21 and "temurin-21-" in script.read_text()
        assert app.check_mods("server").runtime == server_identity
        assert not app.has_unpublished_client_pack_changes
        mock_download(monkeypatch, version, _SERVER, b"fabric")
        refreshed = reviewed_target(updater)
        await start_update(updater, verify, refreshed.model_copy(update={"java_major": 25}))
        assert not app.has_unpublished_client_pack_changes
        with pytest.raises(UpdateBranchConflict):
            updater.review(verify, refreshed)
        assert json.loads(Path("apps/minecraft/instances.json").read_text())["alpha"]["java_major"] == 25
        assert app.check_mods("client").runtime == client_identity
        assert app.cfg.java_revision == 1
        mock_download(monkeypatch, version, _SERVER, b"fabric")
        await start_update(updater, verify, reviewed_target(updater).model_copy(update={"java_major": 21}))
        assert app.check_mods("server").runtime != server_identity
        assert app.check_mods("client").runtime == client_identity
        assert not app.has_unpublished_client_pack_changes
        mock_download(monkeypatch, version, _SERVER, b"fabric")
        await start_update(updater, verify, reviewed_target(updater).model_copy(update={"java_major": 25}))
        for action, branch in ((AppUpdateOperationKind.UPDATE, "0.20.1"), (verify, None)):
            mock_download(monkeypatch, version, _SERVER, b"fabric")
            await start_update(updater, action, reviewed_target(updater, branch))
            assert updater.info().settings.java_major == 25
            assert app.cfg.java_revision == 3
            assert "temurin-25-" in script.read_text()
        assert app.has_unpublished_client_pack_changes

    asyncio.run(exercise())


def test_loader_update_and_repair(fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = fabric_updater
    app = updater.app
    assert isinstance(app, Minecraft)
    app.publish_client_pack("a" * 64, changelog="First release.")
    directory = app.directory
    protected = ("world/level.dat", "mods/mod.jar", "config/mod.toml", "libraries/extra.jar", "user_jvm_args.txt")
    for name in protected:
        path = directory / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(name)
    preserved = {name: (directory / name).read_bytes() for name in (*protected, "server.properties", "eula.txt")}
    game = _version(game=_DUAL_RELEASE)
    info = updater.info()
    assert "script_stamp" not in updater.catalogue().model_dump(mode="json")["info"]
    assert info.minecraft and info.minecraft.max_heap_gib == 6 and not info.minecraft.default_heap
    assert [branch.branch_id for branch in info.branches if branch.opt_in] == ["0.20.2-beta"]
    assert [branch.branch_id for branch in info.branches if branch.confirm_downgrade] == ["0.19.9"]
    update = AppUpdateOperationKind.UPDATE
    verify = AppUpdateOperationKind.VERIFY
    with pytest.raises(RuntimeError, match="downgrade"):
        updater.review(update, reviewed_target(updater, "0.19.9"))
    with pytest.raises(RuntimeError, match="Verify"):
        updater.review(verify, reviewed_target(updater, "0.20.1"))

    async def exercise() -> None:
        stale = reviewed_target(updater)
        get = mock_download(monkeypatch, _FABRIC_LIST, game, _SERVER, b"fabric")
        await updater.refresh()
        await start_update(updater, update, reviewed_target(updater, "0.20.1"))
        assert get.call_count == 4
        assert updater.status().state is AppUpdateState.SUCCEEDED
        assert updater.info().installed_version == "0.20.1"
        assert "loader: Fabric 0.20.1" in app.manager_status_lines
        with pytest.raises(UpdateBranchConflict):
            updater.review(update, stale)
        saved = Path("apps/minecraft/instances.json").read_text()
        assert "0.20.1" in saved and _SECRET not in saved
        assert app.has_unpublished_client_pack_changes
        assert json.loads(saved)["alpha"]["client_pack_content_dirty"]
        app.publish_client_pack("b" * 64, changelog="Updated Fabric.")
        (directory / "run.sh").unlink()
        (directory / "server.jar").write_bytes(b"corrupt")
        mock_download(monkeypatch, game, _SERVER, b"fabric")
        await start_update(updater, verify, reviewed_target(updater))
        assert not app.has_unpublished_client_pack_changes
        assert (directory / "server.jar").read_bytes() == _SERVER
        assert "-Xmx6G" in (directory / "run.sh").read_text()
        mock_download(monkeypatch, game, _SERVER, b"fabric")
        await start_update(updater, update, reviewed_target(updater, "0.19.9", confirm=True))
        assert updater.info().installed_version == "0.19.9"
        assert app.has_unpublished_client_pack_changes

    asyncio.run(exercise())
    assert all((directory / name).read_bytes() == value for name, value in preserved.items())
    assert not tuple(directory.glob(".yukibot-loader-*"))
    assert not app.update_guard.required


@pytest.mark.parametrize("failure", ["download", "publish", "settings", "linked"])
def test_loader_update_rolls_back(
    fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch,
    failure: Literal["download", "publish", "settings", "linked"],
) -> None:
    updater = fabric_updater
    app = updater.app
    assert isinstance(app, Minecraft)
    app.publish_client_pack("a" * 64, changelog="First release.")
    directory = app.directory
    script = directory / "run.sh"
    if failure == "settings":
        monkeypatch.setattr(app, "persist_instance_config_overrides", Mock(side_effect=OSError("disk full")))
    elif failure == "linked":
        script.rename(directory / "original")
        script.symlink_to("original")
    elif failure == "publish":
        replace_file = Path.replace

        def fail_script(source: Path, target: Path) -> Path:
            if target == script and source.parent.name == "new":
                raise OSError("disk full")
            return replace_file(source, target)

        monkeypatch.setattr(Path, "replace", fail_script)
    original = {path: path.read_bytes() if path.is_file() else None for path in directory.rglob("*")}
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), _SERVER, b"corrupt" if failure == "download" else b"fabric")

    async def run() -> None:
        with pytest.raises((RuntimeError, ValueError), match="SHA-256|Restored"):
            await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "0.20.1"))

    asyncio.run(run())
    assert updater.status().state is AppUpdateState.FAILED
    assert updater.info().installed_version == "0.19.10"
    assert not app.has_unpublished_client_pack_changes
    assert not app.update_guard.required
    assert {path: path.read_bytes() if path.is_file() else None for path in directory.rglob("*")} == original
    assert script.is_symlink() == (failure == "linked")


def test_loader_update_preserves_a_concurrent_file(
    fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = fabric_updater.app.directory
    library = directory / "libraries/net/fabricmc/fabric-loader/0.20.1/fabric-loader-0.20.1.jar"
    mkdir = Path.mkdir

    def create_library(path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        mkdir(path, mode, parents, exist_ok)
        if path == library.parent:
            library.write_bytes(b"other writer")

    monkeypatch.setattr(Path, "mkdir", create_library)
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), _SERVER, b"fabric")

    async def run() -> None:
        with pytest.raises(RuntimeError, match="was created during installation"):
            await start_update(fabric_updater, AppUpdateOperationKind.UPDATE, reviewed_target(fabric_updater, "0.20.1"))

    asyncio.run(run())
    assert library.read_bytes() == b"other writer"
    assert fabric_updater.info().installed_version == "0.19.10"
    assert not fabric_updater.app.update_guard.required


def test_loader_review_tracks_script(fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = fabric_updater
    script = updater.app.directory / "run.sh"
    target = reviewed_target(updater, "0.20.1")
    script.write_text(script.read_text() + "# changed\n")
    with pytest.raises(UpdateBranchConflict):
        updater.review(AppUpdateOperationKind.UPDATE, target)
    with pytest.raises(UpdateBranchConflict):
        updater.review(AppUpdateOperationKind.UPDATE, reviewed_target(updater, "0.20.2-BETA"))

    def edit_script(plan: LoaderInstall, jar: Path, args: tuple[str, ...], cancelled: Event) -> None:
        _fake_installer(plan, jar, args, cancelled)
        script.write_text("# changed again\n")

    monkeypatch.setattr(LoaderInstall, "_run_installer", edit_script)
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), _SERVER, b"fabric")

    async def run() -> None:
        with pytest.raises(RuntimeError, match="launch script changed"):
            await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "0.20.1"))

    asyncio.run(run())
    assert script.read_text() == "# changed again\n"
    assert updater.info().installed_version == "0.19.10"
    assert not updater.app.update_guard.required


def test_failed_loader_restore_retains_backup(fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = fabric_updater
    directory = updater.app.directory
    script = directory / "run.sh"
    original = script.read_bytes()
    launcher = directory / "fabric-server-launch.jar"
    old_launcher = launcher.read_bytes()
    replace_file = Path.replace

    def block_replacement(source: Path, target: Path) -> Path:
        if target == script:
            raise OSError("read-only filesystem")
        return replace_file(source, target)

    monkeypatch.setattr(Path, "replace", block_replacement)
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), _SERVER, b"fabric")

    async def run() -> None:
        with pytest.raises(RuntimeError, match="Rollback failed"):
            await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "0.20.1"))

    asyncio.run(run())
    assert updater.info().recovery_required
    assert (directory / ".yukibot-update-pending").is_file()
    assert next(directory.glob(".yukibot-loader-*/previous/run.sh")).read_bytes() == original
    assert launcher.read_bytes() == old_launcher
    assert not (directory / "libraries/net/fabricmc/fabric-loader/0.20.1").exists()


def test_loader_shutdown_during_publication(fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = fabric_updater
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), _SERVER, b"fabric")
    entered, resume = Event(), Event()
    save = updater.app.persist_instance_config_overrides

    replace_file = Path.replace

    def pause_publish(source: Path, target: Path) -> Path:
        if target == updater.app.directory / "run.sh" and source.parent.name == "new":
            entered.set()
            assert resume.wait(5)
        return replace_file(source, target)

    monkeypatch.setattr(Path, "replace", pause_publish)

    async def run() -> None:
        loop = asyncio.get_running_loop()

        def commit() -> None:
            assert asyncio.get_running_loop() is loop
            save()

        monkeypatch.setattr(updater.app, "persist_instance_config_overrides", commit)
        task = start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "0.20.1"))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert updater.status().running and updater.app.update_guard.required
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert updater.status().state is AppUpdateState.SUCCEEDED
    assert updater.info().installed_version == "0.20.1"
    assert not updater.app.update_guard.required
    assert not tuple(updater.app.directory.glob(".yukibot-loader-*"))


@pytest.mark.parametrize(("binary", "heap", "expected"), [
    ("managed", "-Xmx6G", (21, 6)),
    ("managed", "-Xmx2048M", (21, None)),
    ("managed", "", (21, None)),
    ("/usr/bin/java", "-Xmx6G", (None, 6)),
    ("unknown", "-Xmx6G", (None, 6)),
])
def test_legacy_launch_settings_are_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binary: str, heap: str, expected: tuple[int | None, int | None],
) -> None:
    monkeypatch.setattr(config, "DIR_OPT", tmp_path / "shared cache")
    if binary == "managed":
        binary = str(config.DIR_OPT / "minecraft-java" / f"temurin-21-{'a' * 64}" / "bin/java")
    (tmp_path / "run.sh").write_text(f"#!/bin/bash\nexec {shlex.quote(binary)} {heap} -jar server.jar nogui\n")
    assert installation.launch_settings(tmp_path) == expected


def test_legacy_managed_heap_recovery(fabric_updater: MinecraftUpdater, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = fabric_updater
    app = updater.app
    assert isinstance(app, Minecraft)
    app.cfg.max_heap_gib = None
    app.cfg.java_major = None
    details = updater.info().minecraft
    assert details and details.max_heap_gib == 6 and not details.default_heap
    assert details.java_major == 21 and details.java_versions == (21, 25)
    target = reviewed_target(updater)
    (app.directory / "run.sh").unlink()
    with pytest.raises(UpdateBranchConflict):
        updater.review(AppUpdateOperationKind.VERIFY, target)
    details = updater.info().minecraft
    assert details and details.max_heap_gib == 4 and details.default_heap
    assert details.java_major is None
    monkeypatch.setitem(java._releases, 21, ReleaseCache())
    mock_download(monkeypatch, _version(game=_DUAL_RELEASE), *_runtime(21, heap_gib=4), _SERVER, b"fabric")

    async def repair() -> None:
        await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater))

    asyncio.run(repair())
    assert "-Xmx4G" in (app.directory / "run.sh").read_text()
    assert app.cfg.max_heap_gib == 4
    assert app.cfg.java_major == 21


@pytest.mark.parametrize("game,loader,build", [
    ("1.16.5", MinecraftLoader.FABRIC, "0.12.12"),
    ("1.16.5", MinecraftLoader.FORGE, "36.2.26"),
    ("1.12.2", MinecraftLoader.FORGE, "14.23.5.2860"),
])
def test_legacy_loader_install(
    service: NodeAppInstallerService, monkeypatch: pytest.MonkeyPatch, game: str, loader: InstallableLoader, build: str,
) -> None:
    version = _version(game=game, major=8)
    logging = (
        b'<Configuration><Appenders><Console pattern="%msg{nolookups}"/><Queue name="ServerGuiConsole"/>'
        b'</Appenders><Loggers><Root><AppenderRef ref="ServerGuiConsole"/></Root></Loggers></Configuration>'
    )
    monkeypatch.setattr(installation, "_LEGACY_LOG_BYTES", len(logging))
    monkeypatch.setattr(installation, "_LEGACY_LOG_SHA1", hashlib.sha1(logging).hexdigest())
    monkeypatch.setattr(LoaderInstall, "_run_installer", _fake_installer)
    catalog: tuple[bytes, ...]
    downloads: tuple[bytes, ...]
    if loader == MinecraftLoader.FABRIC:
        downloads = (b"fabric",)
        monkeypatch.setattr(fabric_loader, "_FABRIC_INSTALLER_SHA256", hashlib.sha256(downloads[0]).hexdigest())
        catalog = (b'[{"loader":{"version":"0.12.12","stable":true}}]',)
        launcher = "fabric-server-launch.jar"
    else:
        installer = _legacy_installer(game, build)
        downloads = (hashlib.sha256(installer).hexdigest().encode(), installer)
        catalog = (
            json.dumps({game: [f"{game}-{build}"]}).encode(),
            json.dumps({"promos": {f"{game}-recommended": build}}).encode(),
        )
        launcher = f"forge-{game}-{build}.jar"
    get = mock_download(
        monkeypatch, _manifest(version), *catalog, version, *_runtime(8, reported="1.8"), _SERVER, *downloads, logging,
    )
    request = _modded_request(loader, build, game)
    status = asyncio.run(run_install(service, request))
    assert status.state is NodeAppInstallState.READY, status.detail
    if loader == MinecraftLoader.FABRIC:
        get.assert_any_call(f"{fabric_loader._FABRIC_META}/{game}", allow_redirects=False)
    assert status.app_name
    app = service._resolve_manager(None).apps[status.app_name]
    assert app.cfg.version == AppVersion(main=game, loader=loader, framework=build)
    directory = config.APP_PATH / request.subfolder
    config_xml = (directory / installation.LEGACY_LOG_CONFIG).read_bytes()
    assert b"%msg{nolookups}" in config_xml
    assert (b"ServerGuiConsole" in config_xml) == (loader == MinecraftLoader.FABRIC)
    command = shlex.split((directory / "run.sh").read_text(), comments=True)
    assert "temurin-8-" in command[1]
    assert command[2:] == ["-Xmx6G", "-Dlog4j.configurationFile=log4j2_112-116.xml", "-jar", launcher, "nogui"]
    assert isinstance(app.updater, MinecraftUpdater)
    _check_runtime_repair(app.updater, monkeypatch, version, _SERVER, *downloads, logging)


def test_legacy_managed_vanilla_config(tmp_path: Path) -> None:
    cfg = Minecraft.cfg_cls.model_validate({
        "scope": "minecraft", "name": "minecraft_alpha", "instance_key": "alpha", "apps_dir": tmp_path,
        "directory": tmp_path, "managed_vanilla": True, "version": {"main": "1.21.1", "loader": "vanilla"},
    })
    assert cfg.managed_properties and not cfg.managed_install
    cfg.version = AppVersion(main="1.21.1", loader="fabric", framework="0.19.5")
    (tmp_path / "fabric-server-mc.1.21.1-loader.0.20.1-launcher.2.0.1.jar").touch()
    detected = _detect_minecraft_runtime(directory=tmp_path, server_log=None, cfg=cfg)
    assert detected and detected.loader_version == "0.20.1"
    assert not cfg.managed_modded


@pytest.mark.parametrize("cancel", [False, True])
def test_loader_process_stops_before_cleanup(tmp_path: Path, cancel: bool) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    cancelled = Event()
    with (
        patch("subprocess.Popen") as spawn,
        patch.object(base, "signal_app_process") as stop,
        patch.object(base, "_INSTALL_TIMEOUT_SECONDS", 0),
    ):
        process = spawn.return_value.__enter__.return_value
        process.poll.return_value = None
        if cancel:
            process.poll.side_effect = cancelled.set
        with pytest.raises(InterruptedError if cancel else TimeoutError):
            plan._run_installer(tmp_path / "installer.jar", ("server",), cancelled)
        stop.assert_called_once_with(process, group=True, force=True)
        spawn.return_value.__exit__.assert_called_once()

        if cancel:
            spawn.reset_mock()
            with pytest.raises(InterruptedError):
                plan._run_installer(tmp_path / "installer.jar", ("server",), cancelled)
            spawn.assert_not_called()


def test_installer_exit_during_final_poll_wins_over_timeout(tmp_path: Path) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    cancelled = Event()
    process = SimpleNamespace(returncode=0, poll=Mock(side_effect=iter((None, 0))))
    remaining = 0.125
    times = iter((0.0, base._INSTALL_TIMEOUT_SECONDS - remaining))
    with (
        patch("subprocess.Popen", return_value=nullcontext(process)),
        patch.object(base, "time", monotonic=Mock(side_effect=times)),
        patch.object(cancelled, "wait", return_value=False) as wait,
    ):
        plan._run_installer(tmp_path / "installer.jar", ("server",), cancelled)
        wait.assert_called_once_with(remaining)


def test_oversized_installer_does_not_reach_java(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = FabricInstall("0.20.1", _DUAL_RELEASE, tmp_path, tmp_path / "java")
    mock_download(monkeypatch, b"oversized")
    monkeypatch.setattr(base, "_MAX_INSTALLER_BYTES", 4)
    with pytest.raises(ValueError, match="size limit"):
        asyncio.run(plan.prepare(hashlib.sha1(_SERVER).hexdigest()))
    assert not tuple(tmp_path.iterdir())
