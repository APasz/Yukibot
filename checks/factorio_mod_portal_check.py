"""Exercise the Factorio Mods routes with local archives and a simulated Mod Portal."""

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator, Generator
from contextlib import nullcontext
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import aiohttp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from modmux.models import ModID, Provider
from modmux.modmux_errors import NotFound, ProviderError

from _file import InsufficientDiskSpaceError
from _security import Power_Level
from apps._config import AppVersion, App_Config
from apps._mod import Mod_Manager, ModUploadRollbackError
from apps._mod_workspace import FactorioModPreview, FactorioRequirement, ModCatalogue, ModResults
from apps.factorio import FACTORIO_MOD_LIST, FactorioModList, Mod_Factorio, factorio_server_settings_path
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
        api, self.acl = _node_workspace(self.app, actor=lambda: self.actor)
        self.client = TestClient(api)
        self.releases: dict[str, list[dict[str, object]]] = {}
        self.archives: dict[str, bytes] = {}
        self.lookups: list[str] = []
        self.downloads: list[str] = []
        self.declare_size = False
        self.bodies_read: list[str] = []

    def add(
        self, name: str, version: str = "1.0.0", *dependencies: str, game: str = "2.0", installed: bool = False,
    ) -> Path:
        file_name = f"{name}_{version}.zip"
        info = dict(factorio_version=game, dependencies=dependencies)
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("info.json", json.dumps(dict(
                name=name, version=version, homepage=f"{HOST}/mod/{name}" if installed else None, **info,
            )))
        content = data.getvalue()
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
        if name not in self.releases:
            raise NotFound(name)
        return SimpleNamespace(raw=dict(name=name, title=name.title(), releases=self.releases[name]))

    def get(self, url: str, *, params: dict[str, str], allow_redirects: bool) -> nullcontext[SimpleNamespace]:
        assert allow_redirects and params == {"username": "test", "token": "private-token"}
        self.downloads.append(url)

        async def chunks(_size: int) -> AsyncGenerator[bytes]:
            self.bodies_read.append(url)
            yield self.archives[url]

        length = len(self.archives[url]) if self.declare_size else None
        return nullcontext(SimpleNamespace(status=200, content_length=length, content=SimpleNamespace(iter_chunked=chunks)))

    def catalogue(self) -> ModCatalogue:
        response = self.client.get(f"{MODS}/catalogue")
        assert response.status_code == 200, response.text
        return ModCatalogue.model_validate(response.json()["catalogue"])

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
    with (
        patch("apps.factorio.mod_portal.Muxer.get_mod", side_effect=lab.metadata),
        patch("apps.factorio.mod_portal.aiohttp.ClientSession", return_value=nullcontext(SimpleNamespace(get=lab.get))),
        lab.client,
    ):
        yield lab


def test_versions_and_preview_never_choose_incompatible_releases(lab: Lab) -> None:
    lab.add("root", "9.0.0", game="1.1")
    data = dict(target=LINK, revision=lab.catalogue().revision)
    assert lab.client.post(f"{PORTAL}/versions", json=data).json()["versions"] == []
    for version in (None, "9.0.0"):
        preview = lab.preview(version=version)
        assert preview.plan.blocked and preview.preview_id is None
    lab.add("root", "1.9.0", "old")
    lab.add("root", "1.10.0")
    options = lab.client.post(f"{PORTAL}/versions", json=data).json()
    assert options["game_version"] == "2.0.68"
    assert [item["version"] for item in options["versions"]] == ["1.10.0", "1.9.0"]
    assert lab.preview().plan.root.target_version == "1.10.0"
    assert lab.preview(version="1.9.0").plan.dependencies[0].mod_id == "old"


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
    with patch("node_api.mod_workspace._PREVIEW_LIFETIME", timedelta(seconds=-1)):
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


def test_update_rollback_preserves_installation_ids_notes_and_mod_list(lab: Lab) -> None:
    old = lab.add("root", installed=True)
    dependency = lab.add("lib", installed=True)
    new = lab.add("root", "2.0.0", "lib >= 2.0.0", "extra")
    lab.add("lib", "2.0.0")
    lab.add("extra")
    first = lab.catalogue()
    row = next(m for m in first.mods if m.name == old.name)
    result = lab.client.put(f"{MODS}/edit", json=dict(
        id=row.id, revision=first.revision, change={"action": "update_notes", "notes": "retain"},
    ))
    assert result.status_code == 200
    before = lab.catalogue()
    database = lab.manager.db_path.read_bytes()
    preview = lab.preview(target={"id": row.id})
    assert [dep.action for dep in preview.plan.dependencies] == ["update", "install"]
    with patch.object(lab.manager, "save_mods", side_effect=ValueError("write failed")):
        assert lab.apply(preview).status_code == 409
    assert old.exists() and dependency.exists() and not new.exists()
    assert not (lab.manager.folder / "mod-list.json").exists()
    assert lab.manager.db_path.read_bytes() == database
    assert lab.apply(lab.preview(target={"id": row.id})).status_code == 200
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
    ("download_url", "/download/other/1.0.0"),
    ("sha1", "invalid"),
])
def test_reject_invalid_portal_release(lab: Lab, field: str, value: str) -> None:
    lab.add("root")
    lab.releases["root"][0][field] = value
    response = lab.client.post(f"{PORTAL}/preview", json=dict(target=LINK, revision=lab.catalogue().revision))
    assert response.status_code == 502 and not lab.downloads


def test_reject_oversized_metadata_before_reading_archive(lab: Lab) -> None:
    root = lab.add("root")
    preview = lab.preview()
    with patch("apps.factorio._FACTORIO_MOD_METADATA_MAX_BYTES", 1), patch.object(ZipFile, "read") as read:
        response = lab.apply(preview)
    read.assert_not_called()
    assert response.status_code == 502 and not root.exists()


@pytest.mark.parametrize("declare_size", [True, False])
def test_download_limit_is_cumulative_and_checked_before_reading_declared_content(lab: Lab, declare_size: bool) -> None:
    lab.declare_size = declare_size
    root = lab.add("root", "1.0.0", "lib")
    lib = lab.add("lib")
    preview = lab.preview()
    with patch("config.NODE_API_MOD_UPLOAD_MAX_BYTES", sum(map(len, lab.archives.values())) - 1):
        response = lab.apply(preview)
    assert response.status_code == 502 and "limit" in response.text
    assert len(lab.downloads) == 2 and not root.exists() and not lib.exists()
    assert lab.bodies_read == (lab.downloads[:1] if declare_size else lab.downloads)
    assert not list((lab.root / ".yukibot/mod-uploads").iterdir())


def test_not_enough_space_stops_before_installation(lab: Lab) -> None:
    lab.add("root")
    preview = lab.preview()
    with patch("apps.factorio.mod_portal.require_free_disk_space", side_effect=InsufficientDiskSpaceError):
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


def test_concurrent_checks_bound_requests_and_share_failures(lab: Lab) -> None:
    for index in range(10):
        lab.add(f"mod-{index}", installed=True)
        lab.add(f"mod-{index}", "2.0.0", "outage")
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
    assert lab.lookups.count("outage") == 1
    assert all(item.update and item.update.blocked for item in results)


def test_current_root_still_reports_missing_dependencies(lab: Lab) -> None:
    lab.add("root", "1.0.0", "lib", installed=True)
    lab.add("lib")
    result, = lab.check_updates().results
    assert result.success and "dependencies" in result.message
    assert result.update and result.update.dependencies[0].action == "install"
    assert lab.apply(lab.preview()).status_code == 200
    assert lab.downloads == [f"{HOST}/download/lib/1.0.0"]


def test_new_conflicts_require_separate_confirmation_from_skips(lab: Lab) -> None:
    old = lab.add("root", installed=True)
    new = lab.add("root", "2.0.0", "missing", "lib")
    lab.add("lib")
    lab.add("consumer", "1.0.0", "root < 2.0.0", "! lib", installed=True)
    lab.add("optional", "1.0.0", "? lib >= 2.0.0", installed=True)
    lab.add("already-broken", "1.0.0", "root > 3.0.0", installed=True)
    lab.add("disabled", "1.0.0", "! lib", installed=True)
    (lab.manager.folder / "mod-list.json").write_text('{"mods":[{"name":"disabled","enabled":false}]}')
    preview = lab.preview(skip=["missing"])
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
            assert remote.await_args.kwargs["scopes"] == (
                NodeApiScope.MODS_WRITE if route == "apply" else NodeApiScope.MODS_READ,
            )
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
def test_coremod_replacement_requires_sudo(lab: Lab, dependency: bool) -> None:
    core = lab.add("core", installed=True)
    updated = lab.add("core", "2.0.0")
    if dependency:
        lab.add("root", "1.0.0", "core >= 2.0.0")
    target = LINK if dependency else {"url": f"{HOST}/mod/core"}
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
                lab.app.check_running.return_value = True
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
    lab.app.check_running.return_value = True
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
    assert lab.preview().preview_id
    lab.add("root", "1.0.0", "(?) Old Mod >= 2.0.0")
    assert "Old Mod >= 2.0.0" in (lab.preview().plan.blocked or "")
    lab.add("Old Mod", "2.0.0")
    lab.add("root", "1.1.0", "? Old Mod >= 2.0.0", "Old Mod >= 2.0.0")
    assert lab.preview().preview_id
