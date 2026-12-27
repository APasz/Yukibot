"""Exercise the Factorio Mods routes with local archives and a simulated Mod Portal."""

import asyncio
import errno
import hashlib
import json
from collections import OrderedDict
from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_ZSTANDARD, ZipFile

import aiohttp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient, ConnectError, MockTransport, Request, Response
from modmux import Muxer
from modmux.models import ModID, Provider
from modmux.modmux_errors import NotFound, ProviderError, RateLimited

from _file import InsufficientDiskSpaceError, atomic_write_bytes
from _security import Power_Level
from apps._config import AppVersion, App_Config
from apps._mod import Mod_Manager, ModUploadRollbackError, humanise_mod_identifier
from apps._mod_workspace import FactorioModPreview, FactorioRequirement, ModCatalogue, ModResults
from apps.factorio import FACTORIO_MOD_LIST, FactorioModList, Mod_Factorio, factorio_server_settings_path
from apps.factorio.mod_portal import ModPortal, ModState, ProjectCache
from apps.factorio.portal_http import PortalRequests, portal_requests
from checks.mod_workspace_check import _node_workspace
from checks.node_api_check import _build_app
from checks.workspace_shell_check import BASE, NODE, USER
from node_auth import NodeApiScope
from web_api.mod_routes import create_mod_router
from web_dash.service import ModWebService

MODS = "/api/node/apps/factorio_lab/mods"
PORTAL = f"{MODS}/factorio"
HOST = "https://mods.factorio.com"
LINK = {"url": f"{HOST}/mod/root/downloads?from=link#versions"}


def mod_zip(
    name: str, version: str, dependencies: tuple[str, ...], game: str = "2.0", *, homepage: str | None = None,
) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("info.json", json.dumps(dict(
            name=name, version=version, homepage=homepage,
            factorio_version=game, dependencies=dependencies,
        )))
    return data.getvalue()


class Lab:
    def __init__(self, root: Path) -> None:
        self.root = root
        folder = root / "mods"
        folder.mkdir()
        (root / "data").mkdir()
        self.settings = factorio_server_settings_path(root)
        self.settings.write_text(json.dumps({"username": "test", "token": "private-token"}))
        cfg = App_Config(
            name="factorio_lab", scope="factorio", instance_key="lab", friendly_name="Lab",
            directory=root, apps_dir=root, mods_dir=folder, version=AppVersion(main="2.0.68"),
        )
        self.manager = Mod_Manager(cfg, mod_cls=Mod_Factorio, db_path=root / "mods.jsonl")
        self.app = _build_app(self.manager, cfg=cfg)
        self.manager.bind_app(self.app)
        self.actor = 42
        self.api, self.acl = _node_workspace(self.app, actor=lambda: self.actor)
        self.client = TestClient(self.api)
        self.releases: dict[str, list[dict[str, object]]] = {}
        self.archives: dict[str, bytes] = {}
        self.lookups: list[str] = []
        self.downloads: list[str] = []
        self.declare_size = False
        self.bodies_read: list[str] = []

    def start_game(self) -> None:
        assert isinstance(self.app.check_running, Mock)
        self.app.check_running.return_value = True

    def add(
        self, name: str, version: str = "1.0.0", *dependencies: str, game: str = "2.0", installed: bool = False,
        homepage: str | None = None,
    ) -> Path:
        file_name = f"{name}_{version}.zip"
        info = dict(factorio_version=game, dependencies=dependencies)
        if installed and homepage is None:
            homepage = f"{HOST}/mod/{name}"
        content = mod_zip(name, version, dependencies, game, homepage=homepage)
        path = self.manager.folder / file_name
        if installed:
            path.write_bytes(content)
        url = f"/download/{name}/{version}"
        self.archives[HOST + url] = content
        self.releases.setdefault(name, []).append(dict(
            version=version, download_url=url, file_name=file_name, sha1=hashlib.sha1(content).hexdigest(),
            info_json=info, released_at="2026-01-01T00:00:00Z",
        ))
        return path

    async def metadata(self, provider: Provider, mod_id: ModID, *, author_resolution: bool) -> SimpleNamespace:
        assert provider is Provider.WUBE and not author_resolution
        name = mod_id.id
        self.lookups.append(name)
        if name == "outage":
            raise ProviderError("unavailable")
        if name == "malformed":
            raise ValueError("Invalid upstream data")
        if name not in self.releases:
            raise NotFound(name)
        title = humanise_mod_identifier(name, split_single_camel=True)
        return SimpleNamespace(slug=name, raw=dict(name=name, title=title, releases=self.releases[name]))

    def get(self, url: str, *, params: dict[str, str], allow_redirects: bool) -> nullcontext[SimpleNamespace]:
        assert allow_redirects and params == {"username": "test", "token": "private-token"}
        self.downloads.append(url)

        async def chunks(_size: int) -> AsyncGenerator[bytes]:
            self.bodies_read.append(url)
            yield self.archives[url]

        length = len(self.archives[url]) if self.declare_size else None
        return nullcontext(SimpleNamespace(status=200, headers={}, content_length=length, content=SimpleNamespace(iter_chunked=chunks)))

    @contextmanager
    def simulate_portal(self) -> Generator[None]:
        with (
            patch("apps.factorio.portal_http._REQUEST_INTERVAL", 0),
            patch("apps.factorio.mod_portal.Muxer.get_mod", side_effect=self.metadata),
            patch("apps.factorio.mod_portal.aiohttp", SimpleNamespace(
                ClientError=aiohttp.ClientError, ClientTimeout=aiohttp.ClientTimeout,
                ClientSession=Mock(return_value=nullcontext(SimpleNamespace(get=self.get))),
            )),
        ):
            yield

    def catalogue(self) -> ModCatalogue:
        response = self.client.get(f"{MODS}/catalogue")
        assert response.status_code == 200, response.text
        return ModCatalogue.model_validate(response.json()["catalogue"])

    def stage(self, *names: str) -> dict[str, str]:
        files = []
        for name in names:
            release = self.releases[name][-1]
            files.append(("upload", (str(release["file_name"]), self.archives[HOST + str(release["download_url"])])))
        reply = self.client.post(f"{MODS}/upload/inspect", files=files)
        assert reply.status_code == 200, reply.text
        return {"upload_id": reply.json()["upload_id"]}

    def preview(self, **options: object) -> FactorioModPreview:
        data = {"revision": self.catalogue().revision, "target": LINK, **options}
        response = self.client.post(f"{PORTAL}/preview", json=data)
        assert response.status_code == 200, response.text
        assert "private-token" not in response.text and "download_url" not in response.text
        return FactorioModPreview.model_validate_json(response.content)

    def apply(self, preview: FactorioModPreview, **options: object) -> Response:
        data = {"revision": self.catalogue().revision, "preview_id": preview.preview_id, **options}
        return self.client.post(f"{PORTAL}/apply", json=data)

    def check_updates(self) -> ModResults:
        catalogue = self.catalogue()
        ids = [row.id for row in catalogue.mods]
        response = self.client.post(f"{MODS}/batch", json=dict(
            revision=catalogue.revision, ids=ids, action="check_update",
        ))
        assert response.status_code == 200, response.text
        batch = ModResults.model_validate_json(response.content)
        assert [result.id for result in batch.results] == ids
        return batch


@pytest.fixture
def lab(tmp_path: Path) -> Generator[Lab]:
    lab = Lab(tmp_path)
    with lab.simulate_portal(), lab.client:
        yield lab


def test_modmux_retries_connection_errors_with_the_portal_timeout() -> None:
    attempts = 0

    def send(request: Request) -> Response:
        nonlocal attempts
        attempts += 1
        assert request.extensions["timeout"] == http.timeout.as_dict()
        if attempts == 1:
            raise ConnectError("offline", request=request)
        return Response(404)

    http = PortalRequests().client(transport=MockTransport(send))

    async def exercise() -> None:
        async with http, Muxer(http=http) as muxer:
            with pytest.raises(NotFound):
                await muxer.get_mod(Provider.WUBE, ModID(provider=Provider.WUBE, id="root"), author_resolution=False)

    with patch("apps.factorio.portal_http._REQUEST_INTERVAL", 0), patch("asyncio.sleep"):
        asyncio.run(exercise())
    assert attempts == 2


def test_portal_honours_explicitly_disabled_request_timeout() -> None:
    def send(request: Request) -> Response:
        assert all(value is None for value in request.extensions["timeout"].values())
        return Response(200)

    async def exercise() -> None:
        async with PortalRequests().client(transport=MockTransport(send)) as http:
            await http.get(HOST, timeout=None)

    asyncio.run(exercise())


def test_portal_paces_clients_and_honours_shared_retry_after() -> None:
    requests = PortalRequests()
    starts: list[float] = []
    now = 0.0

    def send(request: Request) -> Response:
        assert "Yukibot" in request.headers["User-Agent"]
        starts.append(now)
        return Response(429, headers={"Retry-After": "90"}) if len(starts) == 2 else Response(200)

    async def advance(delay: float) -> None:
        nonlocal now
        now += delay

    async def exercise() -> None:
        async with (
            requests.client(transport=MockTransport(send)) as first,
            requests.client(transport=MockTransport(send)) as second,
        ):
            await first.get(HOST)
            with pytest.raises(RateLimited):
                await second.get(HOST)
            assert starts == [0.0, 0.5]
            await advance(89)
            with pytest.raises(RateLimited):
                await first.get(HOST)
            await advance(1)
            await first.get(HOST)
            assert starts == [0.0, 0.5, 90.5]

    with patch("apps.factorio.portal_http.monotonic", side_effect=lambda: now), patch("asyncio.sleep", advance):
        asyncio.run(exercise())


def test_portal_backs_off_on_repeated_overload_and_accepts_http_dates() -> None:
    requests = PortalRequests()
    with patch("apps.factorio.portal_http.monotonic", return_value=0.0) as now:
        with pytest.raises(RateLimited):
            requests.observe(503, None)
        now.return_value = 30.0
        asyncio.run(requests.acquire())
        with pytest.raises(RateLimited):
            requests.observe(503, "unknown")
        now.return_value = 89.0
        with pytest.raises(RateLimited):
            asyncio.run(requests.acquire())
        now.return_value = 90.0
        asyncio.run(requests.acquire())
        requests.observe(200, None)
        with patch("apps.factorio.portal_http.time", return_value=0.0), pytest.raises(RateLimited):
            requests.observe(429, "Thu, 01 Jan 1970 00:00:45 GMT")
        now.return_value = 134.0
        with pytest.raises(RateLimited):
            asyncio.run(requests.acquire())
        now.return_value = 135.0
        asyncio.run(requests.acquire())


def test_download_backoff_stops_metadata_lookups_before_they_reach_the_portal(lab: Lab) -> None:
    requests = PortalRequests()
    lab.add("root")
    preview = lab.preview()
    busy = SimpleNamespace(status=429, headers={"Retry-After": "90"})
    session = SimpleNamespace(get=Mock(return_value=nullcontext(busy)))
    with (
        patch("apps.factorio.mod_portal.portal_requests", requests),
        patch("apps.factorio.mod_portal.aiohttp.ClientSession", return_value=nullcontext(session)),
    ):
        response = lab.apply(preview)
    assert response.status_code == 502 and not lab.bodies_read
    assert "private-token" not in response.text

    async def exercise() -> None:
        send = Mock(return_value=Response(200))
        async with requests.client(transport=MockTransport(send)) as http:
            with pytest.raises(RateLimited):
                await http.get(HOST)
        send.assert_not_called()

    asyncio.run(exercise())


def test_portal_access_does_not_require_an_installed_mod_or_a_stopped_game(lab: Lab) -> None:
    lab.start_game()
    lab.acl.level_of.return_value = Power_Level.visitor
    assert not lab.catalogue().can_use_mod_portal
    lab.acl.level_of.return_value = Power_Level.user
    catalogue = lab.catalogue()
    assert catalogue.can_use_mod_portal and not catalogue.mods


def test_link_picker_compares_compatible_releases_with_the_installed_mod(lab: Lab) -> None:
    lab.add("root", "1.10.0", installed=True)
    lab.add("root", "1.9.0")
    lab.add("root", "1.11.0")
    versions = lab.client.post(f"{PORTAL}/versions", json=dict(target=LINK, revision=lab.catalogue().revision)).json()
    assert versions["title"] == "Root" and versions["installed_version"] == "1.10.0"
    assert [release["action"] for release in versions["versions"]] == ["update", "keep", "downgrade"]


@patch("apps.factorio.mod_portal.monotonic", return_value=0.0)
def test_versions_and_preview_never_choose_incompatible_releases(now: Mock, lab: Lab) -> None:
    lab.add("root", "9.0.0", game="1.1")
    data = dict(target=LINK, revision=lab.catalogue().revision)
    assert lab.client.post(f"{PORTAL}/versions", json=data).json()["versions"] == []
    for version in (None, "9.0.0"):
        preview = lab.preview(version=version)
        assert preview.plan.blocked and preview.preview_id is None
    lab.add("root", "1.9.0", "old")
    lab.add("root", "1.10.0")
    assert lab.lookups == ["root"]
    now.return_value = 60.0
    options = lab.client.post(f"{PORTAL}/versions", json=data).json()
    assert options["game_version"] == "2.0.68"
    assert options["installed_version"] is None and options["versions"][0]["action"] == "install"
    assert [item["version"] for item in options["versions"]] == ["1.10.0", "1.9.0"]
    assert lab.preview().plan.root.target_version == "1.10.0"
    assert lab.preview(version="1.9.0").plan.dependencies[0].mod_id == "old"
    assert lab.lookups == ["root", "root", "old"]


def test_concurrent_reviews_share_one_lookup_but_filter_releases_per_game(lab: Lab) -> None:
    lab.add("root", "1.0.0", game="1.1")
    lab.add("root", "2.0.0")
    cache: ProjectCache = OrderedDict()

    async def slow(provider: Provider, mod_id: ModID, *, author_resolution: bool) -> SimpleNamespace:
        await asyncio.sleep(0)
        return await lab.metadata(provider, mod_id, author_resolution=author_resolution)

    async def versions(game: str) -> list[str]:
        async with ModPortal.open(ModState(game, {}, False), cache) as portal:
            return [option.version for option in (await portal.versions("root")).versions]

    async def exercise() -> None:
        old, new = await asyncio.gather(versions("1.1.110"), versions("2.0.68"))
        assert old == ["1.0.0"] and new == ["2.0.0"]
        assert await versions("2.0.72") == new

    with (
        patch.object(Muxer, "get_mod", side_effect=slow),
        patch.object(portal_requests, "client", wraps=portal_requests.client) as client,
    ):
        asyncio.run(exercise())
    assert lab.lookups == ["root"]
    client.assert_called_once()


def test_zip_batch_is_pinned_and_applied_together_without_portal_credentials(lab: Lab) -> None:
    root = lab.add("root", "2.0.0", "lib >= 1.0.0")
    lib = lab.add("lib", "1.1.0", "root")
    lab.settings.unlink()
    mod_list = lab.manager.folder / FACTORIO_MOD_LIST
    mod_list.write_text(json.dumps(dict(extra=42, mods=[
        dict(name="root", enabled=False, version="2.0.0"), dict(name="other", enabled=False),
    ])))
    assert lab.catalogue().inspect_uploads
    target = lab.stage("root", "lib")
    preview = lab.preview(target=target)
    assert preview.preview_id and not root.exists() and not lib.exists()
    assert preview.plan.root.mod_id == "root" and not preview.plan.dependencies
    assert preview.plan.additional_roots[0].mod_id == "lib"
    assert not lab.lookups
    assert lab.client.post(f"{MODS}/upload/{target['upload_id']}/apply", json={"names": [root.name]}).status_code == 409
    with patch("apps.factorio.atomic_write_bytes", wraps=atomic_write_bytes) as save:
        response = lab.apply(preview)
    assert response.status_code == 200, response.text
    save.assert_called_once()
    assert json.loads(mod_list.read_bytes()) == dict(extra=42, mods=[
        dict(name="root", enabled=True, version="2.0.0"), dict(name="other", enabled=False),
        dict(name="lib", enabled=True),
    ])
    assert all(mod.cfg.enabled for mod in lab.manager.index.values())
    assert root.exists() and lib.exists() and not lab.downloads
    assert lab.apply(preview).status_code == 412
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_staged_zip_belongs_to_one_operator_and_can_be_discarded(lab: Lab) -> None:
    root = lab.add("root")
    target = lab.stage("root")
    preview = lab.preview(target=target)
    discard = f"{MODS}/upload/{target['upload_id']}/discard"
    lab.actor += 1
    data = dict(revision=lab.catalogue().revision, target=target)
    assert lab.client.post(f"{PORTAL}/preview", json=data).status_code == 404
    assert lab.client.post(discard).status_code == 404
    assert lab.apply(preview).status_code == 412
    lab.actor -= 1
    assert lab.client.post(discard).is_success
    assert lab.apply(preview).status_code == 404
    assert not root.exists() and not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_zip_plan_does_not_outlive_its_files(lab: Lab) -> None:
    lab.add("root")
    with patch("node_api.mod_service._MOD_UPLOAD_PREVIEW_TTL_SECONDS", 30):
        target = lab.stage("root")
    preview = lab.preview(target=target)
    assert preview.expires_at and preview.expires_at <= datetime.now(UTC) + timedelta(seconds=30)


def test_modified_zip_aborts_the_entire_install(lab: Lab) -> None:
    root = lab.add("root")
    other = lab.add("other")
    preview = lab.preview(target=lab.stage("root", "other"))
    staged, = (lab.root / ".yukibot/mod-uploads").iterdir()
    (staged / other.name).write_bytes(b"changed")
    assert lab.apply(preview).status_code == 412
    assert not root.exists() and not other.exists() and not staged.exists()


def test_uploaded_mod_and_portal_dependency_share_the_same_review(lab: Lab) -> None:
    root = lab.add("root", "1.0.0", "library", "missing")
    library = lab.add("library")
    target = lab.stage("root")
    assert not lab.preview(target=target).preview_id
    preview = lab.preview(target=target, skip=["missing"])
    assert preview.plan.skipped == ("missing",)
    assert lab.apply(preview).status_code == 409
    assert not root.exists() and not lab.downloads
    assert lab.apply(preview, acknowledge_skipped=True).status_code == 200
    assert root.exists() and library.exists()
    assert lab.downloads == [f"{HOST}/download/library/1.0.0"]


@pytest.mark.parametrize(("version", "action"), [("1.0.0", "downgrade"), ("2.0.0", "replace"), ("3.0.0", "update")])
def test_zip_replacement_is_explicit(lab: Lab, version: str, action: str) -> None:
    previous = lab.add("root", "2.0.0", installed=True)
    old = previous.read_bytes()
    selected = lab.add("root", version, "base")
    preview = lab.preview(target=lab.stage("root"))
    assert preview.preview_id and preview.plan.root.action == action
    assert previous.read_bytes() == old
    response = lab.apply(preview)
    assert response.status_code == 200, response.text
    assert selected.read_bytes() == lab.archives[f"{HOST}/download/root/{version}"]
    assert selected == previous or not previous.exists()


def test_zip_selection_rejects_incompatible_and_duplicate_roots(lab: Lab) -> None:
    lab.add("root", "1.0.0", "library >= 2.0.0")
    lab.add("library", "1.0.0")
    target = lab.stage("root", "library")
    preview = lab.preview(target=target)
    assert preview.plan.blocked and not preview.preview_id and not lab.lookups
    data = dict(revision=lab.catalogue().revision, target=target)
    assert lab.client.post(f"{PORTAL}/preview", json=dict(data, skip=["library"])).status_code == 409
    assert lab.client.post(f"{PORTAL}/preview", json=dict(data, version="1.0.0")).status_code == 422
    raw = lab.archives[f"{HOST}/download/root/1.0.0"]
    for files in ([("a.zip", raw), ("b.zip", raw)], [("bad.zip", b"bad")], [("a.txt", raw)], [("../a.zip", raw)]):
        reply = lab.client.post(f"{MODS}/upload/inspect", files=[("upload", item) for item in files])
        assert reply.status_code == 400, reply.text
    assert lab.client.post(f"{MODS}/upload", files={"upload": ("root.zip", raw)}).status_code == 409
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_zip_staging_validates_size_before_copy(lab: Lab) -> None:
    root = lab.add("root")
    other = lab.add("other")
    files = [("upload", (path.name, data)) for path, data in zip((root, other), lab.archives.values(), strict=True)]
    total = sum(map(len, lab.archives.values()))
    with patch("config.NODE_API_MOD_UPLOAD_MAX_BYTES", total - 1), patch("node_api.mod_service.shutil.copyfileobj") as copy:
        assert lab.client.post(f"{MODS}/upload/inspect", files=files).status_code == 413
        copy.assert_not_called()
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


@pytest.mark.parametrize("compression", [ZIP_DEFLATED, ZIP_BZIP2, ZIP_ZSTANDARD])
def test_zip_staging_cleans_up_invalid_compressed_metadata(lab: Lab, compression: int) -> None:
    data = BytesIO()
    with ZipFile(data, "w", compression=compression) as archive:
        archive.writestr("info.json", '{"name":"root","version":"1.0.0"}')
    # Damage only the compressed stream, leaving the directory readable.
    raw = bytearray(data.getvalue())
    raw[raw.index(b"info.json") + len(b"info.json")] ^= 0xFF
    response = lab.client.post(f"{MODS}/upload/inspect", files={"upload": ("root.zip", bytes(raw))})
    assert response.status_code == 400 and "Invalid Factorio ZIP" in response.text
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_incompatible_upload_does_not_request_its_dependencies(lab: Lab) -> None:
    lab.add("root", "1.0.0", "library", game="1.1")
    preview = lab.preview(target=lab.stage("root"))
    assert not preview.preview_id and "requires Factorio 1.1" in (preview.plan.blocked or "")
    assert not lab.lookups


@pytest.mark.parametrize("upload", [False, True])
def test_review_rejects_case_collisions_with_installed_identities(lab: Lab, upload: bool) -> None:
    installed = lab.add("Core", installed=True)
    lab.add("core", "2.0.0")
    lab.add("root", "1.0.0", "core")
    lab.catalogue()
    target = lab.stage("core") if upload else LINK
    preview = lab.preview(target=target)
    assert not preview.preview_id and "Core" in (preview.plan.blocked or "")
    assert installed.exists() and "core" not in lab.lookups
    if not upload:
        assert lab.preview(skip=["core"]).plan.skipped == ("core",)


def test_dependency_must_not_collide_with_another_selected_zip(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib")
    lab.add("Lib", "2.0.0")
    lab.add("lib", "1.0.0")
    target = lab.stage("root", "Lib")
    preview = lab.preview(target=target)
    assert not preview.preview_id and "Lib" in (preview.plan.blocked or "")
    assert not lab.lookups
    assert lab.preview(target=target, skip=["lib"]).preview_id


def test_preview_catches_filename_conflicts_before_downloading(lab: Lab) -> None:
    other = lab.add("other", installed=True)
    lab.add("root")
    lab.releases["root"][0]["file_name"] = other.name.upper()
    preview = lab.preview()
    assert not preview.preview_id and other.name in (preview.plan.blocked or "")
    assert not lab.downloads


@pytest.mark.parametrize("homepage", ["https://[bad", f"{HOST}/mod/Old%20Mod"])
def test_archive_homepage_is_optional_and_encoded_once(lab: Lab, homepage: str) -> None:
    lab.add("Old Mod", installed=True, homepage=homepage)
    row, = lab.catalogue().mods
    assert [page.url for page in row.mod_pages] == [f"{HOST}/mod/Old%20Mod"]
    assert lab.lookups == ([] if homepage.startswith(HOST) else ["Old Mod"])


def test_zip_fork_does_not_share_the_original_mods_metadata(lab: Lab) -> None:
    lab.add("original", installed=True)
    fork = lab.add("fork", homepage=f"{HOST}/mod/original")
    assert lab.apply(lab.preview(target=lab.stage("fork"))).status_code == 200
    row = next(mod for mod in lab.catalogue().mods if mod.name == fork.name)
    assert [page.url for page in row.mod_pages] == [f"{HOST}/mod/fork"]


def test_link_install_uses_exact_reviewed_archives_and_is_single_use(lab: Lab) -> None:
    lab.acl.level_of.return_value = Power_Level.user
    root = lab.add("root", "1.0.0", "library", "~library >= 1.0.0", "? opt", "(?) hidden", "+ suggested", "! no")
    library = lab.add("library")
    preview = lab.preview()
    assert preview.preview_id and preview.expires_at
    assert [r.mod_id for r in preview.plan.dependencies] == ["library"]
    lab.add("root", "1.1.0", "another")
    lab.add("library", "2.0.0")
    result = lab.apply(preview)
    assert result.status_code == 200, result.text
    assert {row.mod_pages[0].url for row in lab.catalogue().mods} == {f"{HOST}/mod/{name}" for name in ("root", "library")}
    assert lab.lookups == ["root", "library"]
    assert root.exists() and library.exists()
    assert lab.apply(preview).status_code == 412
    assert len(lab.downloads) == 2


def test_expired_preview_never_downloads(lab: Lab) -> None:
    lab.add("root")
    with patch("node_api.mod_previews._PREVIEW_LIFETIME", timedelta(seconds=-1)):
        preview = lab.preview()
    assert preview.preview_id and lab.apply(preview).status_code == 412
    assert not lab.downloads


def test_another_operator_cannot_use_or_consume_a_preview(lab: Lab) -> None:
    lab.add("root")
    preview = lab.preview()
    lab.actor = 91
    assert lab.apply(preview).status_code == 412
    assert not lab.downloads
    lab.actor = 42
    assert lab.apply(preview).status_code == 200


def test_maintenance_blocks_download(lab: Lab) -> None:
    lab.add("root")
    preview = lab.preview()
    lab.app.updater = Mock()
    lab.app.updater.reserve_save_storage.side_effect = RuntimeError("busy")
    assert lab.apply(preview).status_code == 409
    assert not lab.downloads


@pytest.mark.parametrize("update", [True, False])
def test_unavailable_dependency_requires_review_and_acknowledgement(lab: Lab, update: bool) -> None:
    if update:
        lab.add("root", installed=True)
    root = lab.add("root", "2.0.0", "missing>=2.0.0")
    blocked = lab.preview()
    assert blocked.plan.blocked and not blocked.preview_id
    assert blocked.plan.dependencies[0].action == "blocked"
    preview = lab.preview(skip=["missing"])
    assert preview.plan.warning and "missing" in preview.plan.warning
    assert preview.plan.dependencies[0].action == "skip"
    assert lab.apply(preview).status_code == 409
    assert not lab.downloads
    assert lab.apply(preview, acknowledge_skipped=True).status_code == 200
    assert root.exists() and len(lab.downloads) == 1


def test_shared_constraints_select_compatible_release_and_remove_old_branch(lab: Lab) -> None:
    lab.add("root", "1.0.0", "library >= 1.0.0", "other", "base >= 2.0.50")
    lab.add("library", "1.0.0", "kept")
    lab.add("library", "2.0.0", "obsolete")
    lab.add("obsolete", "1.0.0", "cycle")
    lab.add("cycle", "1.0.0", "obsolete")
    lab.add("other", "1.0.0", "library < 2.0.0")
    lab.add("kept")
    preview = lab.preview()
    deps = {d.mod_id: d for d in preview.plan.dependencies}
    assert not preview.plan.blocked and set(deps) == {"other", "library", "base", "kept"}
    assert deps["base"].action == "keep"
    assert deps["library"].target_version == "1.0.0"
    assert {r.parent for r in deps["library"].required_by} == {"root", "other"}
    assert lab.lookups.count("library") == 1
    assert "obsolete" not in lab.lookups


def test_revised_preview_prunes_skips_after_a_shared_dependency_changes_version(lab: Lab) -> None:
    lab.add("root", "1.0.0", "library", "other", "shared")
    lab.add("other", "1.0.0", "library < 2.0.0", "shared")
    lab.add("library", "1.0.0", "obsolete")
    lab.add("library", "2.0.0")
    first = lab.preview(skip=["obsolete", "shared"])
    assert set(first.plan.skipped) == {"obsolete", "shared"}
    revised = lab.preview(skip=[*first.plan.skipped, "other"], prune_skips=True)
    assert set(revised.plan.skipped) == {"other", "shared"}
    assert revised.plan.warning and "obsolete" not in revised.plan.warning
    assert next(dep for dep in revised.plan.dependencies if dep.mod_id == "library").target_version == "2.0.0"
    assert lab.apply(revised).status_code == 409 and not lab.downloads


def test_revised_preview_drops_last_skip_when_branch_disappears(lab: Lab) -> None:
    lab.add("root", "1.0.0", "library", "other")
    lab.add("other", "1.0.0", "library < 2.0.0")
    lab.add("library", "1.0.0")
    lab.add("library", "2.0.0", "obsolete")
    first = lab.preview(skip=["other", "obsolete"])
    assert first.plan.warning and first.preview_id
    revised = lab.preview(skip=["obsolete"], prune_skips=True)
    assert not revised.plan.skipped and not revised.plan.warning
    assert lab.apply(revised).status_code == 200


def test_malformed_dependency_metadata_can_be_skipped_with_a_warning(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib")
    lab.add("lib", "1.0.0", "invalid >=")
    preview = lab.preview()
    assert not preview.preview_id and preview.plan.dependencies[0].action == "blocked"
    skipped = lab.preview(skip=["lib"])
    assert skipped.plan.warning and skipped.preview_id
    assert lab.apply(skipped, acknowledge_skipped=True).status_code == 200


def test_keep_satisfying_dependency_uses_its_installed_requirements(lab: Lab) -> None:
    lab.add("root", "2.0.0", "lib>=1.0.0", "space-age")
    lab.add("lib", "1.0.0", "nested", installed=True)
    lab.add("lib", "2.0.0", "wrong")
    lab.add("nested")
    vanilla = lab.root / "data/space-age"
    vanilla.mkdir()
    (vanilla / "info.json").write_text('{"name":"space-age","title":"Space Age","version":"2.0.68"}')
    preview = lab.preview()
    assert {d.mod_id: d.action for d in preview.plan.dependencies} == {
        "lib": "keep", "space-age": "keep", "nested": "install",
    }
    assert lab.lookups == ["root", "nested"]


def test_disabled_mod_is_never_silently_enabled(lab: Lab) -> None:
    lab.add("root", "2.0.0", "lib")
    lab.add("lib", installed=True)
    (lab.manager.folder / "mod-list.json").write_text('{"mods":[{"name":"lib","enabled":false}]}')
    assert "disabled" in (lab.preview().plan.blocked or "")
    assert lab.preview(skip=["lib"]).plan.warning
    assert lab.preview(target={"url": f"{HOST}/mod/lib"}).preview_id is None


def test_mod_list_is_indexed_once_per_file_revision_and_keeps_settings(lab: Lab) -> None:
    path = lab.manager.folder / FACTORIO_MOD_LIST
    payload = {"custom": 42, "mods": [{"name": "lib", "enabled": False, "custom": "retain"}]}
    path.write_text(json.dumps(payload))
    before = FactorioModList.load(path)
    assert before.state_for("lib") is False
    assert FactorioModList.load(path) is before
    before.set_enabled("lib", True).save(path)
    after = FactorioModList.load(path)
    assert after.state_for("lib") is True and before.state_for("lib") is False
    assert after.set_enabled("lib", True) is after
    assert json.loads(path.read_text()) == {"custom": 42, "mods": [{"name": "lib", "enabled": True, "custom": "retain"}]}
    path.write_text(json.dumps(payload))
    assert FactorioModList.load(path).state_for("lib") is False


def test_duplicate_mod_list_entries_fail_before_planning(lab: Lab) -> None:
    path = lab.manager.folder / FACTORIO_MOD_LIST
    path.write_text('{"mods":[{"name":"lib","enabled":false},{"name":"lib","enabled":true}]}')
    with pytest.raises(ValueError, match="Duplicate mod-list entry"):
        FactorioModList.load(path)


def test_explicit_downgrade_and_no_implicit_downgrades(lab: Lab) -> None:
    old = lab.add("root", "2.0.0", installed=True)
    lab.releases.clear()
    target = lab.add("root", "1.0.0")
    row = lab.catalogue().mods[0]
    assert lab.preview(target={"id": row.id}).plan.root.action == "keep"
    preview = lab.preview(target={"id": row.id}, version="1.0.0")
    assert preview.plan.root.action == "downgrade"
    assert lab.apply(preview).status_code == 200
    assert target.exists() and not old.exists()
    assert lab.catalogue().mods[0].id == row.id


def test_dependency_downgrade_requires_separate_selection(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib < 2.0.0")
    lab.add("lib", "2.0.0", installed=True)
    lab.add("lib", "1.0.0")
    assert "downgrade" in (lab.preview().plan.blocked or "")
    assert lab.preview(skip=["lib"]).plan.warning


@pytest.mark.parametrize("upload", [False, True])
def test_update_rollback_preserves_installation_ids_notes_and_mod_list(lab: Lab, upload: bool) -> None:
    old = lab.add("root", installed=True)
    dependency = lab.add("lib", installed=True)
    new = lab.add("root", "2.0.0", "lib >= 2.0.0", "extra")
    lab.add("lib", "2.0.0")
    lab.add("extra")
    mod_list = lab.manager.folder / FACTORIO_MOD_LIST
    original = b'{"mods":[{"name":"extra","enabled":false}],"extra":123}'
    if upload:
        mod_list.write_bytes(original)
    first = lab.catalogue()
    row = next(m for m in first.mods if m.name == old.name)
    result = lab.client.put(f"{MODS}/edit", json=dict(
        id=row.id, revision=first.revision, change={"action": "update_notes", "notes": "retain"},
    ))
    assert result.status_code == 200
    before = lab.catalogue()
    database = lab.manager.db_path.read_bytes()
    preview = lab.preview(target=lab.stage("root") if upload else {"id": row.id})
    assert [dep.action for dep in preview.plan.dependencies] == ["update", "install"]
    with patch.object(lab.manager, "save_mods", side_effect=ValueError("write failed")):
        assert lab.apply(preview).status_code == 409
    assert old.exists() and dependency.exists() and not new.exists()
    if upload:
        assert mod_list.read_bytes() == original
    else:
        assert not mod_list.exists()
    assert lab.manager.db_path.read_bytes() == database
    assert lab.apply(lab.preview(target=lab.stage("root") if upload else {"id": row.id})).status_code == 200
    assert not old.exists() and not dependency.exists() and new.exists()
    after = lab.catalogue()
    assert {m.id for m in before.mods} < {m.id for m in after.mods}
    assert next(m for m in after.mods if m.id == row.id).notes == "retain"


def test_failed_rollback_preserves_recovery_files(lab: Lab) -> None:
    root = lab.add("root")
    preview = lab.preview()
    with patch.object(lab.manager, "add_batch", side_effect=ModUploadRollbackError("rollback failed")):
        response = lab.apply(preview)
    assert response.status_code == 500 and "Rollback failed" in response.text
    recovery, = (lab.root / ".yukibot/mod-uploads").glob("recovery-*")
    assert (recovery / root.name).is_file()


@pytest.mark.parametrize("damage", ["checksum", "identity", "version", "dependencies", "ambiguous"])
def test_reject_invalid_download_before_mutation(lab: Lab, damage: str) -> None:
    root = lab.add("root", "1.0.0", "unexpected")
    lab.add("unexpected")
    lab.add("other")
    url = f"{HOST}/download/root/1.0.0"
    if damage == "dependencies":
        lab.releases["root"][0]["info_json"] = dict(factorio_version="2.0", dependencies=[])
    elif damage == "ambiguous":
        data = BytesIO(lab.archives[url])
        with ZipFile(data, "a") as archive:
            archive.writestr("other/info.json", "{}")
        lab.archives[url] = data.getvalue()
    elif damage == "version":
        lab.add("root", "0.9.0")
        lab.archives[url] = lab.archives[f"{HOST}/download/root/0.9.0"]
    else:
        lab.archives[url] = lab.archives[f"{HOST}/download/other/1.0.0"]
    if damage != "checksum":
        lab.releases["root"][0]["sha1"] = hashlib.sha1(lab.archives[url]).hexdigest()
    response = lab.apply(lab.preview())
    assert response.status_code == 502
    assert not root.exists() and not list((lab.root / ".yukibot/mod-uploads").iterdir())


@pytest.mark.parametrize(("field", "value"), [
    ("file_name", "../root.zip"),
    ("download_url", "https://example.org/download/root"),
    ("download_url", "/download/../root"),
    ("download_url", "/download/root/%2e%2e"),
    ("download_url", "%2Fdownload/root/1.0.0"),
    ("download_url", "/download/root%2F1.0.0"),
    ("download_url", "/download/other/1.0.0"),
    ("sha1", "invalid"),
])
def test_reject_invalid_portal_release(lab: Lab, field: str, value: str) -> None:
    lab.add("root")
    lab.releases["root"][0][field] = value
    response = lab.client.post(f"{PORTAL}/preview", json=dict(target=LINK, revision=lab.catalogue().revision))
    assert response.status_code == 502 and not lab.downloads


def test_reject_ambiguous_release_selection(lab: Lab) -> None:
    lab.add("root", "1.0.0")
    lab.add("root", "1.0.0", "different")
    data = dict(target=LINK, revision=lab.catalogue().revision)
    assert lab.client.post(f"{PORTAL}/versions", json=data).status_code == 502
    assert lab.client.post(f"{PORTAL}/preview", json=data).status_code == 502
    assert not lab.downloads


def test_reject_oversized_metadata_before_reading_archive(lab: Lab) -> None:
    root = lab.add("root")
    preview = lab.preview()
    with patch("apps.factorio._FACTORIO_MOD_METADATA_MAX_BYTES", 1), patch.object(ZipFile, "read") as read:
        response = lab.apply(preview)
    read.assert_not_called()
    assert response.status_code == 502 and not root.exists()


@pytest.mark.parametrize("declare_size", [True, False])
@pytest.mark.parametrize("upload", [True, False])
def test_download_limit_is_cumulative_and_checked_before_reading_declared_content(
    lab: Lab, declare_size: bool, upload: bool,
) -> None:
    lab.declare_size = declare_size
    root = lab.add("root", "1.0.0", "lib")
    lib = lab.add("lib")
    preview = lab.preview(target=lab.stage("root") if upload else LINK)
    with patch("config.NODE_API_MOD_UPLOAD_MAX_BYTES", sum(map(len, lab.archives.values())) - 1):
        response = lab.apply(preview)
    assert response.status_code == 502 and "limit" in response.text
    assert len(lab.downloads) == (1 if upload else 2) and not root.exists() and not lib.exists()
    assert lab.bodies_read == (lab.downloads[:-1] if declare_size else lab.downloads)
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


@pytest.mark.parametrize("error", [InsufficientDiskSpaceError(), OSError(errno.ENOSPC, "disk full")])
def test_not_enough_space_stops_before_installation(lab: Lab, error: Exception) -> None:
    lab.add("root")
    preview = lab.preview()
    with patch("apps.factorio.mod_portal.require_free_disk_space", side_effect=error):
        response = lab.apply(preview)
    assert response.status_code == 507 and "disk space" in response.text
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_batch_has_structured_results_shared_lookups_and_independent_failures(lab: Lab) -> None:
    for name in ("alpha", "beta", "outage"):
        lab.add(name, installed=True)
        lab.add(name, "2.0.0", "lib")
    lab.add("lib")
    results = lab.check_updates().results
    assert len(results) == 3 and sum(r.success for r in results) == 2
    for result in results:
        if result.success:
            assert result.available_version == "2.0.0" and result.update
            assert result.update.dependencies[0].action == "install"
    assert lab.lookups.count("lib") == 1


def test_progress_names_a_check_still_running_after_out_of_order_completion(lab: Lab) -> None:
    lab.add("alpha", installed=True)
    lab.add("beta", installed=True)

    async def exercise() -> None:
        release = asyncio.Event()
        started = asyncio.Event()

        async def slow(provider: Provider, mod_id: ModID, *, author_resolution: bool) -> SimpleNamespace:
            if mod_id.id == "alpha":
                started.set()
                await release.wait()
            return await lab.metadata(provider, mod_id, author_resolution=author_resolution)

        async with (
            asyncio.timeout(5),
            AsyncClient(transport=ASGITransport(app=lab.api), base_url="http://testserver") as client,
        ):
            catalogue = (await client.get(f"{MODS}/catalogue")).json()["catalogue"]
            payload = dict(action="check_update", revision=catalogue["revision"], ids=[row["id"] for row in catalogue["mods"]])
            with patch("apps.factorio.mod_portal.Muxer.get_mod", side_effect=slow):
                batch = asyncio.create_task(client.post(f"{MODS}/batch", json=payload))
                try:
                    await started.wait()
                    while True:
                        progress = (await client.get(f"{MODS}/catalogue")).json()["progress"]
                        if progress["completed"] == 1:
                            break
                        await asyncio.sleep(0)
                    assert progress == {"action": "check_update", "completed": 1, "total": 2, "current_name": "Alpha"}
                finally:
                    release.set()
                    response = await batch
                assert response.status_code == 200
                assert (await client.get(f"{MODS}/catalogue")).json()["progress"] is None

    asyncio.run(exercise())


@pytest.mark.parametrize("dependency", ["outage", "malformed"])
def test_concurrent_checks_bound_requests_and_share_failures(lab: Lab, dependency: str) -> None:
    for index in range(10):
        lab.add(f"mod-{index}", installed=True)
        lab.add(f"mod-{index}", "2.0.0", dependency)
    active = peak = 0

    async def slow(provider: Provider, mod_id: ModID, *, author_resolution: bool) -> SimpleNamespace:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.01 if mod_id.id == "mod-0" else 0)
            return await lab.metadata(provider, mod_id, author_resolution=author_resolution)
        finally:
            active -= 1

    with patch("apps.factorio.mod_portal.Muxer.get_mod", side_effect=slow):
        results = lab.check_updates().results
    assert 1 < peak <= 4
    assert lab.lookups.count(dependency) == 1
    assert all(item.update and item.update.blocked for item in results)


def test_current_root_still_reports_missing_dependencies(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib", installed=True)
    lab.add("lib")
    result, = lab.check_updates().results
    assert result.success and "dependencies" in result.message
    assert result.update and result.update.dependencies[0].action == "install"
    assert lab.apply(lab.preview()).status_code == 200
    assert lab.downloads == [f"{HOST}/download/lib/1.0.0"]


@pytest.mark.parametrize("upload", [False, True])
def test_new_conflicts_require_separate_confirmation_from_skips(lab: Lab, upload: bool) -> None:
    old = lab.add("root", installed=True)
    new = lab.add("root", "2.0.0", "missing", "lib")
    lab.add("lib")
    lab.add("consumer", "1.0.0", "root < 2.0.0", "! lib", installed=True)
    lab.add("optional", "1.0.0", "? lib >= 2.0.0", installed=True)
    lab.add("already-broken", "1.0.0", "root > 3.0.0", installed=True)
    lab.add("disabled", "1.0.0", "! lib", installed=True)
    (lab.manager.folder / "mod-list.json").write_text('{"mods":[{"name":"disabled","enabled":false}]}')
    preview = lab.preview(target=lab.stage("root", "lib") if upload else LINK, skip=["missing"])
    assert preview.preview_id and preview.plan.warning and "consumer" in preview.plan.warning
    assert {(item.mod_id, item.requirement.parent, item.requirement.kind) for item in preview.plan.conflicts} == {
        ("root", "consumer", "required"), ("lib", "consumer", "incompatible"), ("lib", "optional", "optional"),
    }
    assert lab.apply(preview, acknowledge_skipped=True).status_code == 409
    assert lab.apply(preview, acknowledge_conflicts=True).status_code == 409
    assert not lab.downloads and old.exists()
    assert lab.apply(preview, acknowledge_skipped=True, acknowledge_conflicts=True).status_code == 200
    assert new.exists() and not old.exists()


def test_explicit_downgrade_warns_when_another_mod_needs_current_version(lab: Lab) -> None:
    lab.add("root", "2.0.0", installed=True)
    lab.add("root", "1.0.0")
    lab.add("consumer", "1.0.0", "root >= 2.0.0", installed=True)
    preview = lab.preview(version="1.0.0")
    assert preview.plan.warning and "consumer requires root >= 2.0.0" in preview.plan.warning
    assert lab.apply(preview).status_code == 409
    assert not lab.downloads
    assert lab.apply(preview, acknowledge_conflicts=True).status_code == 200


def test_optional_constraints_participate_in_shared_release_selection(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib", "other")
    lab.add("other", "1.0.0", "? lib < 2.0.0")
    lab.add("lib", "1.0.0")
    lab.add("lib", "2.0.0")
    preview = lab.preview()
    assert preview.preview_id and not preview.plan.blocked
    lib = next(item for item in preview.plan.dependencies if item.mod_id == "lib")
    assert lib.target_version == "1.0.0"
    assert {req.kind for req in lib.required_by} == {"required", "optional"}


def test_web_routes_validate_origin_identity_and_scopes(lab: Lab) -> None:
    lab.add("root")
    api = FastAPI()
    service = ModWebService()
    api.include_router(create_mod_router(service))
    data = dict(target=LINK, revision=lab.catalogue().revision)
    with (
        TestClient(api) as client,
        patch.object(service, "workspace_access", return_value=(USER, NODE)) as access,
        patch.object(service, "_remote_json_async") as remote,
    ):
        path = f"{BASE}/mods/factorio"
        assert client.post(f"{path}/preview", json=data, headers={"origin": "https://other.test"}).status_code == 403
        for target in ({"url": "https://example.org/mod/test"}, {"id": "root.zip"}, {"id": "x", **LINK}):
            assert client.post(f"{path}/preview", json={**data, "target": target}).status_code == 422
        remote.assert_not_awaited()
        for route in ("versions", "preview", "apply"):
            remote.return_value = lab.client.post(f"{PORTAL}/{route}", json=data).json()
            response = client.post(f"{path}/{route}", json=data)
            assert response.status_code == 200, response.text
            assert remote.await_args is not None
            assert remote.await_args.kwargs["scopes"] == (
                NodeApiScope.MODS_WRITE if route == "apply" else NodeApiScope.MODS_READ,
            )
            assert access.await_args is not None
            assert access.await_args.kwargs["level"] == Power_Level.user
            if route == "preview":
                data = dict(revision=data["revision"], preview_id=response.json()["preview_id"])


def test_stale_catalogue_and_unauthorised_requests_do_not_download(lab: Lab) -> None:
    lab.add("root")
    preview = lab.preview()
    lab.acl.level_of.return_value = Power_Level.visitor
    assert lab.apply(preview).status_code == 403
    lab.acl.level_of.return_value = Power_Level.sudo
    revision = lab.catalogue().revision
    lab.add("another", installed=True)
    assert lab.apply(preview, revision=revision).status_code == 412
    assert not lab.downloads
    for skip in (["root"], ["unknown"], ["lib", "lib"]):
        response = lab.client.post(f"{PORTAL}/preview", json=dict(target=LINK, revision=lab.catalogue().revision, skip=skip))
        assert response.status_code in (409, 422)


@pytest.mark.parametrize("dependency", [True, False])
@pytest.mark.parametrize("upload", [False, True])
def test_coremod_replacement_requires_sudo(lab: Lab, dependency: bool, upload: bool) -> None:
    core = lab.add("core", installed=True)
    updated = lab.add("core", "2.0.0")
    if dependency:
        lab.add("root", "1.0.0", "core >= 2.0.0")
    name = "root" if dependency else "core"
    target = lab.stage(name) if upload else {"url": f"{HOST}/mod/{name}"}
    catalogue = lab.catalogue()
    row = next(row for row in catalogue.mods if row.name == core.name)
    result = lab.client.put(f"{MODS}/edit", json=dict(
        revision=catalogue.revision, id=row.id,
        change=dict(action="update_properties", mod_type="coremod", download_block_reason=None, metadata_overrides={}),
    ))
    assert result.status_code == 200, result.text
    lab.acl.level_of.return_value = Power_Level.admin
    blocked = lab.preview(target=target)
    assert not blocked.preview_id and "Sudo" in (blocked.plan.blocked or "")
    assert not lab.downloads
    lab.acl.level_of.return_value = Power_Level.sudo
    preview = lab.preview(target=target)
    assert lab.apply(preview).status_code == 200
    assert lab.manager.get(updated.name).is_coremod_type


@pytest.mark.parametrize("event", ["running", "changed", "revoked", "game_version"])
def test_apply_rechecks_local_state_after_download(lab: Lab, event: str) -> None:
    root = lab.add("root")
    preview = lab.preview()
    original = lab.get

    def change(url: str, *, params: dict[str, str], allow_redirects: bool) -> nullcontext[SimpleNamespace]:
        match event:
            case "running":
                lab.start_game()
            case "changed":
                lab.add("new", installed=True)
            case "revoked":
                lab.acl.level_of.return_value = Power_Level.visitor
            case "game_version":
                lab.app.cfg.version = AppVersion(main="2.1.1")
        return original(url, params=params, allow_redirects=allow_redirects)

    with patch("apps.factorio.mod_portal.aiohttp.ClientSession", return_value=nullcontext(SimpleNamespace(get=change))):
        response = lab.apply(preview)
    assert response.status_code == (403 if event == "revoked" else 412)
    assert not root.exists() and len(lab.downloads) == 1


def test_credential_errors_never_reach_the_browser(lab: Lab) -> None:
    lab.add("root")
    lab.settings.write_text('{"username":"test","password":"private-password"}')
    response = lab.apply(lab.preview())
    assert response.status_code == 409 and "private-password" not in response.text
    assert not lab.downloads
    lab.settings.write_text('{"username":"test","token":"private-token"}')
    with patch("apps.factorio.mod_portal.aiohttp.ClientSession", return_value=nullcontext(
        SimpleNamespace(get=Mock(side_effect=aiohttp.ClientError("private-token"))),
    )):
        response = lab.apply(lab.preview())
    assert response.status_code == 502 and "private-token" not in response.text


def test_invalid_version_constraints_are_rejected() -> None:
    with pytest.raises(ValueError, match="together"):
        FactorioRequirement(parent="root", version="1.0")
    with pytest.raises(ValueError, match="together"):
        FactorioRequirement.model_validate(dict(parent="root", operator="="))
    with pytest.raises(ValueError, match="all versions"):
        FactorioRequirement.model_validate(dict(parent="root", kind="incompatible", operator="=", version="1.0"))


def test_inconsistent_cycle_can_be_reviewed_and_skipped(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib")
    lab.add("lib", "1.0.0", "root >= 2.0.0")
    preview = lab.preview()
    assert not preview.preview_id and "root" in (preview.plan.blocked or "")
    assert preview.plan.root.required_by[0].parent == "lib"
    assert preview.plan.dependencies[0].mod_id == "lib"
    assert lab.lookups == ["root", "lib"]
    skipped = lab.preview(skip=["lib"])
    assert skipped.preview_id and skipped.plan.warning
    assert lab.apply(skipped).status_code == 409
    assert lab.apply(skipped, acknowledge_skipped=True).status_code == 200
    assert len(lab.downloads) == 1


def test_conflicts_and_cycles_do_not_repeat_lookups(lab: Lab) -> None:
    lab.add("root", "1.0.0", "a", "! conflict")
    lab.add("a", "1.0.0", "~ root")
    lab.add("conflict", installed=True)
    result = lab.preview()
    assert result.plan.blocked and "conflict" in result.plan.blocked
    assert lab.lookups == ["root", "a"]


def test_running_instance_allows_checks_only(lab: Lab) -> None:
    lab.add("root")
    lab.start_game()
    preview = lab.preview()
    assert preview.plan.root.action == "install" and preview.preview_id is None
    assert not lab.downloads


def test_incompatibility_ignores_version_and_supports_legacy_names(lab: Lab) -> None:
    lab.add("root", "1.0.0", "! Old Mod < 2.0.0")
    lab.add("Old Mod", "2.0.0", installed=True)
    assert "cannot run" in (lab.preview().plan.blocked or "")


def test_optional_constraints_check_only_enabled_or_selected_releases(lab: Lab) -> None:
    lab.add("Old Mod", installed=True)
    lab.add("root", "0.9.0", "(?) Missing >= 2.0.0")
    lab.add("root", "1.0.0", "(?) Old Mod >= 2.0.0")
    lab.add("Old Mod", "2.0.0")
    lab.add("root", "1.1.0", "? Old Mod >= 2.0.0", "Old Mod >= 2.0.0")
    assert lab.preview(version="0.9.0").preview_id
    assert "Old Mod >= 2.0.0" in (lab.preview(version="1.0.0").plan.blocked or "")
    assert lab.preview(version="1.1.0").preview_id
