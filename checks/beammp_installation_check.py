"""BeamMP release selection, staged provisioning, repair and credential boundaries."""

import asyncio
import hashlib
import json
import tomllib
from collections.abc import AsyncIterator
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

import config
from _manager import App_Manager
from _security import Power_Level
from apps._app import AppVersionSource
from apps._config import AppVersion, App_Config
from apps._install_types import AppInstallInput, CredentialScope, INSTALL_PREFLIGHT_SECRET
from apps._instances import AppInstanceStore
from apps._platform import AppPlatform, LINUX_ARM64, LINUX_X86_64
from apps._release_cache import ReleaseCache
from apps._update_models import AppUpdateOperationKind, UpdateBranchConflict
from apps._updater import UpdateGuard
from apps.beammp import BeamMP, BeamMP_Settings
from apps.beammp.configuration import DEFAULT_PORT, SERVER_CONFIG, create_server_config, read_beammp_credentials
from apps.beammp.releases import BINARY, BeamMPRelease, BeamMPUpdater, _parse_releases
from checks.installer_helpers import STATUS, InstallerFixture, awaited_kwargs, installer as installer, submitted_request
from checks.update_helpers import reviewed_target, start_update
from node_api.app_install_models import (
    NodeAppInstallPreflight, NodeAppInstallRecipe, NodeAppInstallRequest, NodeAppInstallState, NodeAppInstallStatus,
)
from node_api.app_installer import NodeAppInstallerService
from web_dash.node_transport import NodeHttpError

KEY = AppInstallInput.BEAMMP_AUTH_KEY
SECRET = "00000000-1111-2222-3333-444444444444"
TAG = "v3.10.0"
OLDER = "v3.9.3"
HEADERS = {"x-test-level": "sudo"}
REQUEST = {
    "scope": "beammp", "instance_key": "alpha", "friendly_name": 'A "private" server',
    "subfolder": "beammp-alpha", "branch_id": TAG, "port": 30818,
}


def _binary(tag: str) -> bytes:
    return f'#!/bin/sh\ntest "$1" = "--version" || exit 1\necho "BeamMP-Server {tag}"\n'.encode()


def _release(tag: str = TAG, *, content: bytes | None = None, **changes: object) -> dict[str, object]:
    data = _binary(tag) if content is None else content
    return {
        "tag_name": tag, "draft": False, "prerelease": False,
        "assets": [
            {
                "name": f"{BINARY}.{distribution}.{arch}", "size": len(data),
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
            }
            for distribution in ("debian.13", "ubuntu.22.04", "ubuntu.24.04", "debian.12")
            for arch in ("x86_64", "arm64")
        ],
        **changes,
    }


def _available(*releases: dict[str, object]) -> tuple[BeamMPRelease, ...]:
    return _parse_releases(json.dumps(releases).encode(), LINUX_X86_64, ("debian", "12"))


@pytest.mark.parametrize("host", (LINUX_ARM64, LINUX_X86_64))
@pytest.mark.parametrize(("distro", "expected"), (
    (("ubuntu", "24.04"), "ubuntu.24.04"), (("ubuntu", "23.10"), "ubuntu.22.04"),
    (("debian", "13"), "debian.13"), (("arch", ""), "debian.12"),
))
def test_release_selection(host: AppPlatform, distro: tuple[str, str], expected: str) -> None:
    raw = json.dumps([
        _release(OLDER), _release("v4.0.0", prerelease=True), _release("v3.99.0", draft=True),
        _release("v9.8.7", assets=[{"name": f"{BINARY}.{expected}.{host.architecture.value}", "size": 99}]),
        _release("v4.0.1-rc"), _release(TAG),
    ]).encode()
    releases = _parse_releases(raw, host, distro)
    assert [item.branch_id for item in releases] == [TAG, OLDER]
    assert releases[0].asset.name == f"{BINARY}.{expected}.{host.architecture.value}"
    assert releases[0].label.startswith("Latest stable")


@pytest.mark.parametrize("asset", [
    "debuginfo.debian.12.x86_64", f"{BINARY}.debian.12.arm64", f"{BINARY}.exe",
    f"../{BINARY}.debian.12.x86_64", f"{BINARY}.debian.12.x86_64?download",
])
def test_invalid_or_incompatible_builds_are_rejected(asset: str) -> None:
    with pytest.raises(ValueError, match="No verified"):
        _available(_release(assets=[{"name": asset, "size": 1, "digest": "sha256:" + "f" * 64}]))


@pytest.fixture
def publisher(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    provider = AsyncMock(return_value=_available(_release(OLDER), _release(TAG)))
    monkeypatch.setattr("apps.beammp.releases._fetch_releases", provider)
    monkeypatch.setattr("apps.beammp.releases._cache", ReleaseCache[tuple[BeamMPRelease, ...]]())
    return provider


def _download(monkeypatch: pytest.MonkeyPatch, data: bytes) -> Mock:
    async def chunks(size: int) -> AsyncIterator[bytes]:
        yield data[:size]

    response = SimpleNamespace(status=200, content_length=len(data), content=SimpleNamespace(iter_chunked=chunks))
    get = Mock(return_value=nullcontext(response))
    monkeypatch.setattr("apps._release_download.aiohttp.ClientSession", Mock(return_value=nullcontext(SimpleNamespace(get=get))))
    return get


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NodeAppInstallerService:
    monkeypatch.chdir(tmp_path)
    scope = tmp_path / "apps" / "beammp"
    scope.mkdir(parents=True)
    (scope / "__init__.py").touch()
    monkeypatch.setattr(config, "APP_PATH", tmp_path / "servers")
    monkeypatch.setattr(config, "DIR_LOG", tmp_path / "logs")
    monkeypatch.setattr(config, "ENABLED_DUMP_FILE", tmp_path / "enabled-apps.txt")
    manager = object.__new__(App_Manager)
    App_Manager.__init__(manager)
    manager.bot = Mock()
    manager.activity_manager = Mock()
    manager._bot_configuration_path = tmp_path / "configuration.json"
    return NodeAppInstallerService(
        node_name=lambda: "erin", invalidate_state_caches=Mock(),
        require_manager=lambda: manager, require_acl=lambda: Mock(perm_check=AsyncMock()),
    )


def _request(key: str = SECRET, **changes: object) -> NodeAppInstallRequest:
    return NodeAppInstallRequest.model_validate({**REQUEST, "inputs": {KEY: key}, **changes})


async def _install(service: NodeAppInstallerService, request: NodeAppInstallRequest) -> NodeAppInstallStatus:
    job = await service.start_install(actor_user_id=42, request=request)
    async with asyncio.timeout(5):
        while (status := service.install_status(job_id=job.job_id)).running:
            await asyncio.sleep(0.005)
    return status


def test_catalog_is_local_and_only_valid_requests_start(
    service: NodeAppInstallerService, publisher: AsyncMock,
) -> None:
    async def check() -> None:
        (recipe,) = (await service.build_catalog()).recipes
        publisher.assert_not_called()
        (field,) = recipe.fields
        assert field.required and field.key == KEY and field.kind == "password"
        assert field.action_url == "https://keymaster.beammp.com/"
        assert recipe.default_port == 30814
        assert recipe.default_branch_id is None and recipe.branches == ()
        assert NodeAppInstallRecipe.from_mapping(recipe.to_mapping()) == recipe
        with pytest.raises(ValueError, match="field type"):
            NodeAppInstallRecipe.from_mapping({
                **recipe.to_mapping(), "fields": [{**field.to_mapping(), "kind": "text"}],
            })
        selected = await service.build_recipe(scope=recipe.scope)
        assert selected.default_branch_id == TAG
        assert [branch.branch_id for branch in selected.branches] == [TAG, OLDER]
        await service.preflight_install(actor_user_id=42, request=_request(INSTALL_PREFLIGHT_SECRET))
        for invalid in (
            _request(""), _request("bad key"), _request(INSTALL_PREFLIGHT_SECRET),
            _request(branch_id="stable"), _request(branch_id="v0.0.0"),
            _request(public_listing=True), _request(inputs={"admin_password": SECRET}),
        ):
            with pytest.raises(ValueError) as failure:
                await service.start_install(actor_user_id=42, request=invalid)
            assert SECRET not in str(failure.value)
        assert not service.availability().blocked
        publisher.assert_awaited_once()

    asyncio.run(check())


@pytest.mark.parametrize("outcome", ["success", "checksum", "truncated", "oversized", "version", "dependencies"])
def test_install_registers_only_verified_files(
    service: NodeAppInstallerService, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    expected = _binary(TAG)
    if outcome == "version":
        expected = _binary(OLDER)
    if outcome == "dependencies":
        expected = b"#!/bin/sh\necho missing-library >&2\nexit 127\n"
    publisher.return_value = _available(_release(content=expected))
    actual = {"checksum": b"x" * len(expected), "truncated": expected[:-1], "oversized": expected + b"x"}.get(outcome, expected)
    get = _download(monkeypatch, actual)

    async def install() -> None:
        status = await _install(service, _request())
        assert SECRET not in str(status.to_mapping())
        if outcome == "success":
            assert status.state is NodeAppInstallState.READY, status.detail
            assert status.detail is None and status.app_name == "beammp_alpha"
            credentials = await service.install_credentials(actor_user_id=42, app_name=status.app_name, kind=KEY)
            assert credentials.secret == SECRET
        else:
            assert status.state is NodeAppInstallState.FAILED
            assert status.detail and {
                "checksum": "SHA-256", "truncated": "size", "oversized": "size", "version": "requested release",
                "dependencies": "missing-library",
            }[outcome] in status.detail

    asyncio.run(install())
    assert get.call_args.args[0] == f"https://github.com/BeamMP/BeamMP-Server/releases/download/{TAG}/{BINARY}.debian.12.x86_64"
    root = config.APP_PATH / "beammp-alpha"
    pointer = Path("apps/beammp/instances.json")
    assert not tuple(root.parent.glob(".*.install-*"))
    if outcome != "success":
        assert not root.exists() and not pointer.exists()
        return
    assert SECRET not in pointer.read_text()
    saved = json.loads(pointer.read_text())["alpha"]
    assert saved["version"] == {"main": TAG[1:]} and saved["join_port"] == REQUEST["port"]
    assert "steam_update" not in saved and "factorio_update" not in saved
    assert (root / BINARY).stat().st_mode & 0o111
    assert all((root / "Resources" / name).is_dir() for name in ("Client", "Server"))
    server = root / SERVER_CONFIG
    assert server.stat().st_mode & 0o777 == 0o600
    document = tomllib.loads(server.read_text())
    general = document["General"]
    assert general["Name"] == REQUEST["friendly_name"] and general["Port"] == REQUEST["port"]
    assert general["Private"] is True and general["AuthKey"] == SECRET
    assert general["Debug"] is False and general["InformationPacket"] is True and general["LogChat"] is True
    assert general["IP"] == "::" and general["Tags"] == "Freeroam" and general["ResourceFolder"] == "Resources"
    assert document["Misc"] == {"ImScaredOfUpdates": True, "UpdateReminderTime": "30s"}
    settings = BeamMP_Settings(server)
    private = settings.get_setting("Private")
    assert private is not None and private.label == "Private"
    settings.save()
    assert tomllib.loads(server.read_text()) == document
    (credential,) = read_beammp_credentials(root)
    assert credential.secret == SECRET and SECRET not in repr(credential)


def test_copying_auth_key_keeps_fresh_instance_defaults(
    service: NodeAppInstallerService, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _download(monkeypatch, _binary(TAG))
    store = AppInstanceStore(Path("apps/beammp/instances.json"))

    async def check() -> None:
        first = await _install(service, _request())
        assert first.state is NodeAppInstallState.READY and first.detail is None, first.detail
        defaults = store.instance("alpha")
        store.update("alpha", {
            "enabled": False, "notes": "Source only", "config_file_read_level_override": Power_Level.sudo.value,
            "mods_dir": "{WD}/custom", "server_log_file": "{WD}/custom.log",
        })
        source = store.instance("alpha")
        source_config = config.APP_PATH / "beammp-alpha" / SERVER_CONFIG
        public_server = f'[General]\nAuthKey = "{SECRET}"\nPrivate = false\n'
        source_config.write_text(public_server)
        key = await service.install_credentials(actor_user_id=42, app_name="beammp_alpha", kind=KEY)
        request = _request(key.secret, instance_key="beta", friendly_name="Beta", subfolder="beammp-beta", port=None)
        second = await _install(service, request)
        assert second.state is NodeAppInstallState.READY and second.detail is None, second.detail
        assert store.instance("alpha") == source
        assert source_config.read_text() == public_server
        assert store.instance("beta") == {
            **defaults, "friendly_name": "Beta", "directory": "{APPS}/beammp-beta", "join_port": DEFAULT_PORT,
        }
        general = tomllib.loads((config.APP_PATH / request.subfolder / SERVER_CONFIG).read_text())["General"]
        assert general["AuthKey"] == SECRET and general["Private"] is True
        assert general["Name"] == "Beta" and general["Port"] == DEFAULT_PORT

    asyncio.run(check())


def _updater(root: Path) -> BeamMPUpdater:
    cfg = App_Config(
        name="beammp_alpha", scope="beammp", instance_key="alpha", directory=root, apps_dir=root,
        mods_dir=root / "Resources" / "Client",
    )
    with patch.object(config, "DIR_LOG", root / "logs"):
        app = BeamMP(Mock(), Mock(), cfg)
    assert app.version_source is AppVersionSource.INSTANCE_CONFIG
    assert isinstance(app.updater, BeamMPUpdater)
    return app.updater


@pytest.mark.parametrize("linked", (True, False))
def test_invalid_executable_path_does_not_start_recovery(
    tmp_path: Path, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch, linked: bool,
) -> None:
    create_server_config(tmp_path, name="Existing server", port=None, auth_key=SECRET)
    binary = tmp_path / BINARY
    if linked:
        binary.symlink_to(tmp_path / "missing")
    else:
        binary.mkdir()
    updater = _updater(tmp_path)
    get = _download(monkeypatch, _binary(TAG))

    async def check() -> None:
        await updater.refresh()
        with pytest.raises(ValueError, match="regular file"):
            await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, TAG))

    with patch.object(BeamMP, "check_running", return_value=False):
        asyncio.run(check())
    get.assert_not_called()
    assert not updater.app.update_guard.required
    assert binary.is_symlink() if linked else binary.is_dir()


@pytest.fixture
def existing_server(tmp_path: Path, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> BeamMPUpdater:
    create_server_config(tmp_path, name="Existing server", port=None, auth_key=SECRET)
    (tmp_path / BINARY).write_bytes(_binary(OLDER))
    monkeypatch.setattr(BeamMP, "check_running", lambda self: False)
    return _updater(tmp_path)


async def _update(updater: BeamMPUpdater) -> None:
    await updater.refresh()
    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, TAG))


@pytest.mark.parametrize("recovering", (False, True))
def test_failed_replace_preserves_recovery_state(
    existing_server: BeamMPUpdater, monkeypatch: pytest.MonkeyPatch, recovering: bool,
) -> None:
    app = existing_server.app
    binary = app.directory / BINARY
    if recovering:
        app.update_guard.begin()
    _download(monkeypatch, _binary(TAG))
    replace_file = Path.replace

    def blocked(path: Path, target: Path) -> Path:
        if target == binary:
            raise PermissionError("Cannot replace executable")
        return replace_file(path, target)

    monkeypatch.setattr(Path, "replace", blocked)
    with pytest.raises(PermissionError, match="Cannot replace"):
        asyncio.run(_update(existing_server))
    assert binary.read_bytes() == _binary(OLDER)
    assert app.update_guard.required is recovering
    assert UpdateGuard(app.directory).required is recovering
    assert not tuple(app.directory.glob(".beammp-update-*"))


def test_update_preserves_executable_changed_during_download(
    existing_server: BeamMPUpdater, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = existing_server.app
    binary = app.directory / BINARY
    get = _download(monkeypatch, _binary(TAG))

    def change_executable(*args: object, **kwargs: object) -> object:
        binary.write_bytes(b"manual update")
        return get.return_value

    get.side_effect = change_executable
    with pytest.raises(UpdateBranchConflict, match="changed"):
        asyncio.run(_update(existing_server))
    assert binary.read_bytes() == b"manual update"
    assert not app.update_guard.required


def test_failed_save_after_replace_requires_recovery(
    existing_server: BeamMPUpdater, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = existing_server.app
    _download(monkeypatch, _binary(TAG))
    with (
        patch.object(BeamMP, "persist_instance_config_overrides", side_effect=OSError),
        pytest.raises(RuntimeError, match="could not be saved"),
    ):
        asyncio.run(_update(existing_server))
    assert (app.directory / BINARY).read_bytes() == _binary(TAG)
    assert app.update_guard.required and UpdateGuard(app.directory).required


def test_verify_recognises_a_manual_install_of_another_linux_build(
    tmp_path: Path, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = f"{BINARY}.ubuntu.24.04.x86_64"
    installed = _binary(TAG) + b"# ubuntu\n"
    (tmp_path / BINARY).write_bytes(installed)
    create_server_config(tmp_path, name="Existing server", port=None, auth_key=SECRET)
    assets = [
        {"name": f"{BINARY}.debian.12.x86_64", "size": len(installed), "digest": "sha256:" + "0" * 64},
        {"name": name, "size": len(installed), "digest": f"sha256:{hashlib.sha256(installed).hexdigest()}"},
    ]
    publisher.return_value = _available(_release(assets=assets))
    get = _download(monkeypatch, installed)
    updater = _updater(tmp_path)

    async def check() -> None:
        await updater.refresh()
        assert updater.info().installed_branch_id == TAG
        reviewed = reviewed_target(updater)
        other = {**assets[0], "digest": "sha256:" + "1" * 64}
        publisher.return_value = _available(_release(assets=[other, assets[1]]))
        await updater.refresh()
        await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed)

    with patch.object(BeamMP, "check_running", return_value=False), patch.object(BeamMP, "persist_instance_config_overrides"):
        asyncio.run(check())
    assert get.call_args.args[0].endswith(f"/{TAG}/{name}")
    assert (tmp_path / BINARY).read_bytes() == installed


def test_update_and_verify_use_reviewed_versions_and_preserve_server_data(
    tmp_path: Path, publisher: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = tmp_path / BINARY
    binary.write_bytes(_binary(OLDER))
    config_path = tmp_path / SERVER_CONFIG
    original = f'[General]\nAuthKey = "{SECRET}"\nPrivate = true\n'
    config_path.write_text(original)
    mod = tmp_path / "Resources" / "Client" / "mod.zip"
    mod.parent.mkdir(parents=True)
    mod.write_text("keep mods")
    updater = _updater(tmp_path)
    get = _download(monkeypatch, _binary(TAG))

    async def check() -> None:
        await updater.refresh()
        assert updater.info().installed_branch_id == OLDER
        with pytest.raises(RuntimeError, match="Verify cannot change"):
            updater.review(AppUpdateOperationKind.VERIFY, reviewed_target(updater, TAG))
        await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, TAG))
        assert updater.app.cfg.version == AppVersion(main=TAG[1:])
        assert updater.info().installed_branch_id == TAG
        with pytest.raises(RuntimeError, match="downgrade"):
            updater.review(AppUpdateOperationKind.UPDATE, reviewed_target(updater, OLDER))
        reviewed = reviewed_target(updater)
        binary.write_bytes(b"broken")
        await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed)
        assert binary.read_bytes() == _binary(TAG)
        assert get.call_count == 2 and not updater.app.update_guard.required
        reviewed = reviewed_target(updater)
        publisher.return_value = _available(_release(OLDER), _release(content=b"changed"))
        await updater.refresh()
        with pytest.raises(UpdateBranchConflict):
            updater.review(AppUpdateOperationKind.UPDATE, reviewed)
        with pytest.raises(ValueError, match="size"):
            await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
        assert not updater.app.update_guard.required
        assert binary.read_bytes() == _binary(TAG)

    with patch.object(BeamMP, "check_running", return_value=False), patch.object(BeamMP, "persist_instance_config_overrides"):
        asyncio.run(check())
    assert config_path.read_text() == original and mod.read_text() == "keep mods"
    assert not tuple(tmp_path.glob(".beammp-update-*"))


def test_source_key_is_read_at_start_with_source_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pointer = tmp_path / SERVER_CONFIG
    pointer.write_text(f'[General]\nAuthKey = "{SECRET}"')
    app = SimpleNamespace(
        scope="beammp", name="beammp_alpha", friendly="Alpha", directory=tmp_path,
        config_file_read_level_for_root=Mock(return_value=Power_Level.root),
    )
    acl = Mock(perm_check=AsyncMock(), can=Mock(return_value=True))
    manager = Mock(apps={app.name: app}, get=Mock(return_value=app))
    service = NodeAppInstallerService(
        node_name=lambda: "erin", invalidate_state_caches=Mock(), require_manager=lambda: manager, require_acl=lambda: acl,
    )
    monkeypatch.setattr(config, "BEAMMP_ALLOW_SUDO_CREDENTIAL_COPY", False)
    with pytest.raises(LookupError):
        asyncio.run(service.install_credentials(actor_user_id=42, app_name=app.friendly, kind=KEY))
    sources = asyncio.run(service.credential_sources(actor_user_id=42, scope=CredentialScope.BEAMMP))
    assert SECRET not in sources.model_dump_json()
    assert sources.sources[0].credential_kinds == (KEY,) and sources.sources[0].username is None
    pointer.write_text('[General]\nAuthKey = "rotated-key"')
    result = asyncio.run(service.install_credentials(actor_user_id=42, app_name=app.name, kind=KEY))
    assert result.secret == "rotated-key"
    acl.perm_check.assert_awaited_with(42, Power_Level.root)
    acl.can.return_value = False
    sources = asyncio.run(service.credential_sources(actor_user_id=42, scope=CredentialScope.BEAMMP))
    assert sources.sources[0].unavailable_reason and not sources.sources[0].credential_kinds
    acl.perm_check.side_effect = [None, PermissionError]
    with pytest.raises(PermissionError):
        asyncio.run(service.install_credentials(actor_user_id=42, app_name=app.name, kind=KEY))


def test_portal_copies_only_the_selected_key_after_preflight(installer: InstallerFixture) -> None:
    client, portal = installer
    source = {"node_name": "nova", "app_name": "beammp_other", "kind": KEY.value}
    payload = {**REQUEST, "credential_source": source}
    metadata = {"node": "nova", "sources": [{"app_name": source["app_name"], "label": "Other", "credential_kinds": [KEY.value]}]}
    erin = portal._installer_node("erin")
    nova = replace(erin, node_name="nova", label="Nova")
    preflight = AsyncMock(return_value=NodeAppInstallPreflight(node="erin", scope="beammp", message="Ready"))
    start = AsyncMock(return_value=replace(STATUS, scope="beammp"))
    with (
        patch.object(portal, "_node_links", return_value=(erin, nova)),
        patch.object(portal, "_remote_json_async", new=AsyncMock(return_value=metadata)) as remote,
        patch.object(portal, "_preflight_app_install", new=preflight),
        patch.object(portal, "_start_app_install", new=start),
    ):
        path = "/api/app-installer/nodes/erin"
        response = client.post(f"{path}/preflight", headers=HEADERS, json=payload)
        assert response.status_code == 200, response.text
        assert submitted_request(preflight).inputs == {KEY: INSTALL_PREFLIGHT_SECRET}
        assert awaited_kwargs(remote)["path"] == "/app-installer/beammp/credential-sources"
        remote.return_value = {KEY.value: SECRET}
        response = client.post(f"{path}/jobs", headers=HEADERS, json=payload)
        assert response.status_code == 200 and SECRET not in response.text
        assert awaited_kwargs(remote)["path"] == f"/app-installer/beammp/credentials/beammp_other?kind={KEY.value}"
        assert submitted_request(start).inputs == {KEY: SECRET}
        for invalid in (INSTALL_PREFLIGHT_SECRET, f"invalid {SECRET}", ""):
            remote.return_value = {KEY.value: invalid}
            response = client.post(f"{path}/jobs", headers=HEADERS, json=payload)
            assert response.status_code == 400 and SECRET not in response.text
        remote.side_effect = NodeHttpError(url="https://nova.invalid", status_code=403, detail=SECRET)
        for endpoint in ("preflight", "jobs"):
            response = client.post(f"{path}/{endpoint}", headers=HEADERS, json=payload)
            assert response.status_code == 403 and SECRET not in response.text
        for changes in ({"inputs": {KEY.value: SECRET}}, {"public_listing": True}, {"scope": "factorio"}):
            response = client.post(f"{path}/jobs", headers=HEADERS, json={**payload, **changes})
            assert response.status_code == 422 and SECRET not in response.text
        start.assert_awaited_once()
