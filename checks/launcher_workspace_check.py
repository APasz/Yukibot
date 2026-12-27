"""Exercise Minecraft metadata review against real temporary installations and both HTTP boundaries."""

import asyncio
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from modmux.models import Provider

from _security import Power_Level
from apps import _launcher_metadata as launcher
from apps._launcher_models import (
    BulkLauncherMetadataDiscovery,
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    CurseForgeModMetadata,
    LauncherMetadataCandidate,
    LauncherMetadataMatchReason,
    LauncherMetadataProviderCandidates,
    LauncherPreview,
    MetadataApplied,
    MetadataJobResponse,
    MetadataJobStatus,
    MetadataPath,
    MetadataReview,
    MetadataState,
    ModPageCandidate,
    ModPageMatchConfidence,
    ModPageMatchReason,
    ModPageProviderCandidates,
    ModPlatformMetadata,
    ModrinthModMetadata,
)
from apps._mod import Mod, Mod_Manager
from apps._mod_models import ModAction, ModPageLink, ModType
from apps._mod_workspace import ModCatalogue, ModEdit, ModPropertiesEdit
from checks.mod_workspace_check import MODS, local_workspace
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.mod_service import NodeModService
from node_auth import NodeApiScope
from web_api.mod_routes import create_mod_router
from web_dash.service import ModWebService

ROOT = f"{MODS}/minecraft/metadata"
PROJECT = "https://modrinth.com/mod/alpha"
FILE = f"{PROJECT}/version/release"
CURSEFORGE = "https://www.curseforge.com/minecraft/mc-mods/alpha/files/123"


def modrinth(project: str) -> ModrinthModMetadata:
    return ModrinthModMetadata(
        project_id=project,
        version_id="release",
        page_url=f"https://modrinth.com/mod/{project}/version/release",
        download_url=f"https://cdn.modrinth.com/private/{project}.jar",
        sha1="1" * 40,
    )


async def matches(*, scope: str, targets: tuple[launcher.LauncherMetadataTarget, ...]) -> BulkLauncherMetadataDiscovery:
    assert scope == "minecraft"
    return BulkLauncherMetadataDiscovery(
        entries=tuple(
            BulkLauncherMetadataEntry(
                mod_name=target.mod_name,
                friendly_name=target.friendly_name,
                status=BulkLauncherMetadataStatus.EXACT,
                mod_pages=(ModPageLink(name="Modrinth", url=f"https://modrinth.com/mod/{target.local_path.stem}"),),
                platforms=ModPlatformMetadata(modrinth=modrinth(target.local_path.stem)),
                suggested_mod_type=ModType.CLIENT,
                matched_providers=(Provider.MODRINTH,),
            )
            if target.mod_name != "gamma.jar"
            else BulkLauncherMetadataEntry(
                mod_name=target.mod_name,
                friendly_name=target.friendly_name,
                status=BulkLauncherMetadataStatus.UNMATCHED,
            )
            for target in targets
        )
    )


class Workspace:
    def __init__(self, client: TestClient, manager: Mod_Manager, acl: Mock, actor: Mock) -> None:
        self.client = client
        self.manager = manager
        self.acl = acl
        self.actor = actor
        self.catalogue = self.reload()
        self.first, self.second, self.unmatched = self.catalogue.mods

    def reload(self) -> ModCatalogue:
        return ModCatalogue.model_validate(self.client.get(f"{MODS}/catalogue").json()["catalogue"])

    def preview(self, **options: object) -> LauncherPreview:
        response = self.client.post(
            f"{ROOT}/preview",
            json={
                "id": self.first.id,
                "revision": self.catalogue.revision,
                **options,
            },
        )
        assert response.status_code == 200, response.text
        assert "download_url" not in response.text and "cdn.modrinth.com" not in response.text
        return LauncherPreview.model_validate_json(response.content)

    def save(self, preview_id: str | None = None, **options: object) -> httpx2.Response:
        change = ModPropertiesEdit(
            action=ModAction.UPDATE_PROPERTIES,
            mod_type=self.first.mod_type,
            download_block_reason=None,
            metadata_overrides=self.first.metadata_overrides,
            launcher_preview_id=preview_id,
        )
        edit = ModEdit(id=self.first.id, revision=self.catalogue.revision, change=change)
        data = edit.model_dump(mode="json")
        data["change"].update(options)
        return self.client.put(f"{MODS}/edit", json=data)

    def status(self, job_id: str | None = None) -> MetadataJobStatus | None:
        response = self.client.post(f"{ROOT}/job", json={"job_id": job_id})
        assert response.status_code == 200, response.text
        assert "download_url" not in response.text and "private/" not in response.text
        return MetadataJobResponse.model_validate_json(response.content).job

    def finish(self, job_id: str, expected: MetadataState = MetadataState.SUCCEEDED) -> MetadataJobStatus:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = self.status(job_id)
            assert status is not None
            if status.state not in (MetadataState.RUNNING, MetadataState.CANCEL_REQUESTED):
                assert status.state is expected, status
                return status
            time.sleep(0.005)
        pytest.fail("Metadata operation did not finish")

    def scan(self, **options: object) -> str:
        response = self.client.post(f"{ROOT}/discover", json={"revision": self.catalogue.revision, **options})
        assert response.status_code == 200, response.text
        return MetadataJobStatus.model_validate_json(response.content).job_id

    def apply(self, discovery_id: str, **options: object) -> httpx2.Response:
        return self.client.post(
            f"{ROOT}/apply",
            json={
                "revision": self.catalogue.revision,
                "discovery_id": discovery_id,
                "ids": [self.first.id, self.second.id],
                "type_ids": [self.first.id],
                **options,
            },
        )


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Workspace]:
    actor = Mock(return_value=42)
    api, manager, acl = local_workspace(tmp_path, actor=actor)
    with TestClient(api) as client, patch("node_api.launcher_metadata.discover_bulk_launcher_metadata", new=matches):
        yield Workspace(client, manager, acl, actor)


def test_bulk_review_is_shared_and_only_accepts_exact_reviewed_installations(workspace: Workspace) -> None:
    w = workspace
    assert w.status() is None
    scan = w.scan()
    review = w.finish(scan)
    assert isinstance(review.result, MetadataReview)
    assert len(review.result.entries) == review.total == 3
    assert review.result.entries[0].launcher_urls.modrinth == FILE
    assert review.result.entries[0].can_apply_type and not review.result.entries[-1].can_apply_type
    assert all(mod.cfg.platforms.modrinth is None for mod in w.manager.list_mods())
    assert w.apply(scan, ids=[w.unmatched.id], type_ids=[]).status_code == 409
    for invalid in ([], [w.first.id, w.first.id], w.first.id, ["alpha.jar"]):
        assert w.apply(scan, ids=invalid).status_code == 422
    assert w.apply(scan, type_ids=[w.unmatched.id]).status_code == 422
    assert w.apply(scan, type_ids=[w.first.id, w.first.id]).status_code == 422
    assert w.apply("0" * 32).status_code == 412
    w.actor.return_value = 43
    w.acl.level_of.return_value = Power_Level.root
    assert w.status() == review
    with (
        patch("node_api.launcher_metadata.discover_bulk_launcher_metadata", side_effect=AssertionError),
        patch.object(w.manager, "_write_mods", wraps=w.manager._write_mods) as write,
    ):
        response = w.apply(scan, revision=w.reload().revision)
        assert response.status_code == 200, response.text
        result = w.finish(response.json()["job_id"])
        write.assert_called_once()
    assert result.result == MetadataApplied(ids=(w.first.id, w.second.id), type_ids=(w.first.id,))
    assert w.status(scan) == review
    assert w.manager.get(w.first.name).client_path.is_file()
    assert w.manager.get(w.second.name).enabled_path.is_file()
    assert w.manager.get(w.second.name).cfg.platforms.modrinth == modrinth(Path(w.second.name).stem)
    assert w.manager.get(w.unmatched.name).cfg.platforms.modrinth is None


def test_replace_under_same_name_rejects_both_old_and_refreshed_revisions(workspace: Workspace) -> None:
    w = workspace
    scan = w.scan(ids=[w.first.id])
    review = w.finish(scan)
    assert isinstance(review.result, MetadataReview) and len(review.result.entries) == 1
    w.manager.get(w.first.name).storage_path.write_bytes(b"new jar under same filename")
    assert w.apply(scan, ids=[w.first.id]).status_code == 412
    fresh = w.reload()
    assert fresh.revision != w.catalogue.revision
    assert w.apply(scan, ids=[w.first.id], revision=fresh.revision).status_code == 412
    assert w.manager.get(w.first.name).cfg.platforms.modrinth is None


@pytest.mark.parametrize("cancel", [False, True])
def test_batch_rolls_back_all_placements_and_metadata_on_failure_or_cancel(workspace: Workspace, cancel: bool) -> None:
    w = workspace
    scan = w.scan()
    w.finish(scan)
    manager = w.manager
    before = manager.db_path.read_bytes()
    snapshot = manager.shared_metadata.snapshot()
    written = Event()
    release = Event()
    original = manager._write_mods

    def commit(mods: tuple[Mod, ...], **kwargs: bytes) -> bytes | None:
        assert manager.get(w.first.name).client_path.exists()
        assert manager.get(w.second.name).client_path.exists()
        if not cancel:
            raise OSError("Private node path")
        result = original(mods, **kwargs)
        written.set()
        assert release.wait(5)
        return result

    with patch.object(manager, "_write_mods", side_effect=commit):
        job_id = w.apply(scan, type_ids=[w.first.id, w.second.id]).json()["job_id"]
        if cancel:
            try:
                assert written.wait(5)
                pending = w.status(job_id)
                assert pending and pending.staged == pending.total == 2
                assert w.client.post(f"{ROOT}/discover", json={"revision": w.catalogue.revision}).status_code == 409
                response = w.client.post(f"{ROOT}/cancel", json={"job_id": job_id})
                assert response.json()["state"] == "cancel_requested"
            finally:
                release.set()
        status = w.finish(job_id, MetadataState.CANCELLED if cancel else MetadataState.FAILED)
        assert "Private node path" not in (status.detail or "")
    assert manager.db_path.read_bytes() == before
    assert manager.shared_metadata.snapshot() == snapshot
    for mod in manager.list_mods():
        assert mod.enabled_path.read_bytes() == b"original" and not mod.client_path.exists()
        assert mod.cfg.platforms.modrinth is None and not mod.cfg.mod_pages


def test_client_pack_invalidation_failure_rolls_back_written_databases(workspace: Workspace) -> None:
    w = workspace
    scan = w.scan()
    w.finish(scan)
    database = w.manager.db_path.read_bytes()
    shared = w.manager.shared_metadata.snapshot()
    with patch.object(NodeModService, "invalidate_mod_content", side_effect=OSError("Cannot persist pack status")):
        w.finish(w.apply(scan).json()["job_id"], MetadataState.FAILED)
    assert w.manager.db_path.read_bytes() == database
    assert w.manager.shared_metadata.snapshot() == shared
    assert all(mod.enabled_path.is_file() and mod.cfg.platforms.modrinth is None for mod in w.manager.list_mods())


def test_expired_reviews_require_a_new_scan_or_preview(workspace: Workspace) -> None:
    w = workspace
    expired = timedelta(seconds=-1)
    with (
        patch("node_api.mod_previews._PREVIEW_LIFETIME", expired),
        patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), None)),
    ):
        preview = w.preview(mode="fetch", launcher_urls={"modrinth": FILE})
    assert preview.preview_id and w.save(preview.preview_id).status_code == 412
    with patch("node_api.launcher_metadata._REVIEW_LIFETIME", expired):
        scan = w.scan()
        deadline = time.monotonic() + 5
        while w.status() is not None:
            assert time.monotonic() < deadline
            time.sleep(0.005)
    assert w.apply(scan).status_code == 412
    assert w.client.post(f"{ROOT}/job", json={"job_id": scan}).status_code == 404
    assert w.manager.get(w.first.name).cfg.platforms == ModPlatformMetadata()


def test_job_lifetime_and_permissions(workspace: Workspace) -> None:
    w = workspace

    async def blocked(**_: object) -> BulkLauncherMetadataDiscovery:
        await asyncio.Event().wait()
        raise AssertionError

    with patch("node_api.launcher_metadata.discover_bulk_launcher_metadata", new=blocked):
        job_id = w.scan()
        assert w.client.post(f"{ROOT}/discover", json={"revision": w.catalogue.revision}).status_code == 409
        assert w.client.post(f"{ROOT}/cancel", json={"job_id": "0" * 32}).status_code == 404
        w.actor.return_value = 43
        w.acl.level_of.return_value = Power_Level.admin
        for path, data in (
            ("job", {}),
            ("cancel", {"job_id": job_id}),
            ("preview", {"revision": w.catalogue.revision, "id": w.first.id}),
            ("discover", {"revision": w.catalogue.revision}),
            ("apply", {"revision": w.catalogue.revision, "ids": [w.first.id], "discovery_id": job_id}),
        ):
            assert w.client.post(f"{ROOT}/{path}", json=data).status_code == 403
        w.acl.level_of.return_value = Power_Level.sudo
        assert w.client.post(f"{ROOT}/cancel", json={"job_id": job_id}).status_code == 200
        w.finish(job_id, MetadataState.CANCELLED)


def test_partial_resolution_preserves_other_provider_and_requires_explicit_clear(workspace: Workspace) -> None:
    w = workspace
    with patch.object(launcher, "_curseforge_api_key", return_value=None):
        expected = CurseForgeModMetadata(project_id=123, file_id=456)
        reference = expected.model_dump(include={"project_id", "file_id"})
        response = w.save(launcher_urls={"curseforge_reference": reference})
        assert response.status_code == 200, response.text
        w.catalogue = w.reload()
        current = w.preview(mode="inspect")
        assert current.current.curseforge_reference is not None
        assert current.current.curseforge_reference.file_id == 456
        assert not current.curseforge_api_available
        with (
            patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), ModType.SERVER)) as resolve,
            patch.object(launcher, "_resolve_curseforge_source", side_effect=httpx2.ConnectError("offline")),
        ):
            preview = w.preview(mode="fetch", launcher_urls=dict(modrinth=FILE, curseforge=CURSEFORGE))
            assert preview.preview_id and preview.expires_at
            assert preview.suggested_mod_type is ModType.SERVER
            assert preview.provider_errors[0].provider is Provider.CURSEFORGE
            assert preview.provider_errors[0].message == "The provider is offline or unreachable."
            assert preview.proposed.modrinth == FILE
            assert preview.proposed.curseforge_reference == current.current.curseforge_reference
            assert w.manager.get(w.first.name).cfg.platforms.modrinth is None
            assert w.save(preview.preview_id).status_code == 200
            resolve.assert_awaited_once()
        assert w.save(preview.preview_id).status_code == 412
        w.catalogue = w.reload()
        saved = w.manager.get(w.first.name)
        assert saved.mod_type is ModType.REGULAR
        assert saved.cfg.platforms.modrinth == modrinth("alpha")
        assert saved.cfg.platforms.curseforge == expected
        assert saved.cfg.mod_pages == (ModPageLink(name="Modrinth", url=PROJECT),)
        clear = w.preview(mode="fetch", clear=[Provider.MODRINTH])
        assert clear.preview_id and clear.proposed.modrinth is None
        assert w.save(clear.preview_id).status_code == 200
        w.reload()
        assert w.manager.get(w.first.name).cfg.platforms == ModPlatformMetadata(
            curseforge=expected,
        )


def test_direct_link_edits_report_partial_success_and_refuse_total_failure(
    workspace: Workspace, caplog: pytest.LogCaptureFixture,
) -> None:
    w = workspace
    failure = httpx2.ConnectError("https://example.org/?token=private-token")
    with (
        patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), None)),
        patch.object(launcher, "_resolve_curseforge_source", side_effect=failure),
    ):
        no_match = w.save(launcher_urls={"curseforge": CURSEFORGE})
        assert no_match.status_code == 409 and "offline" in no_match.text
        partial = w.save(launcher_urls={"modrinth": FILE, "curseforge": CURSEFORGE})
        assert partial.status_code == 200
        assert "CurseForge unchanged. The provider is offline or unreachable." in partial.json()["message"]
        assert "private-token" not in no_match.text + partial.text + caplog.text
    assert w.manager.get(w.first.name).cfg.platforms.modrinth == modrinth("alpha")


def test_continue_preview_preserves_the_other_provider_and_retries_validation(workspace: Workspace) -> None:
    w = workspace
    with (
        patch.object(launcher, "_curseforge_api_key", return_value=None),
        patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), ModType.CLIENT)) as resolve,
    ):
        first = w.preview(mode="fetch", launcher_urls={"modrinth": FILE})
        assert first.preview_id
        resolve.side_effect = httpx2.ConnectError("offline")
        combined = w.preview(
            mode="fetch", providers=[Provider.CURSEFORGE], base_preview_id=first.preview_id,
            launcher_urls={"curseforge_reference": {"project_id": 123, "file_id": 456}},
        )
        assert combined.preview_id and combined.expires_at == first.expires_at
        assert combined.proposed.modrinth == FILE and combined.proposed.curseforge_reference
        assert combined.mod_pages == first.mod_pages
        assert not combined.provider_errors
        invalid = w.save(combined.preview_id, download_block_reason="other", client_pack={"policy": "optional"})
        assert invalid.status_code == 409, invalid.text
        assert w.save(combined.preview_id).status_code == 200
        assert w.save(combined.preview_id).status_code == 412
        resolve.assert_awaited_once()
        w.catalogue = w.reload()
        cleared = w.preview(mode="fetch", clear=[Provider.MODRINTH])
        assert cleared.preview_id
        both = w.preview(
            mode="fetch", providers=[Provider.CURSEFORGE], base_preview_id=cleared.preview_id,
            clear=[Provider.CURSEFORGE],
        )
        assert set(both.clear) == {Provider.CURSEFORGE, Provider.MODRINTH}
        assert not both.proposed.providers


def test_preview_cannot_be_redirected_or_saved_after_replacement(workspace: Workspace) -> None:
    w = workspace
    with patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), None)):
        preview = w.preview(mode="fetch", launcher_urls={"modrinth": FILE})
    assert preview.preview_id
    continuation = dict(
        id=w.first.id, revision=w.catalogue.revision, mode="fetch", base_preview_id=preview.preview_id,
        providers=[Provider.CURSEFORGE], clear=[Provider.CURSEFORGE],
    )
    w.actor.return_value = 43
    assert w.client.post(f"{ROOT}/preview", json=continuation).status_code == 412
    assert w.save(preview.preview_id).status_code == 412
    w.actor.return_value = 42
    assert w.client.post(f"{ROOT}/preview", json={**continuation, "id": w.second.id}).status_code == 412
    change = dict(
        action="update_properties",
        mod_type="regular",
        download_block_reason=None,
        metadata_overrides={},
        launcher_preview_id=preview.preview_id,
    )
    assert (
        w.client.put(
            f"{MODS}/edit",
            json={
                "id": w.second.id,
                "revision": w.catalogue.revision,
                "change": change,
            },
        ).status_code
        == 412
    )
    assert w.save(preview.preview_id, launcher_urls={"modrinth": FILE}).status_code == 422
    w.manager.get(w.first.name).storage_path.write_bytes(b"new file")
    assert w.save(preview.preview_id).status_code == 412
    assert w.manager.get(w.first.name).cfg.platforms.modrinth is None


def project(confidence: ModPageMatchConfidence) -> ModPageCandidate:
    return ModPageCandidate(
        provider=Provider.MODRINTH,
        page=ModPageLink(name="Modrinth", url=PROJECT),
        title="Alpha",
        project_id="alpha",
        confidence=confidence,
        match_reasons=(ModPageMatchReason.NAME,),
    )


def file_candidate(reason: LauncherMetadataMatchReason) -> LauncherMetadataCandidate:
    return LauncherMetadataCandidate(
        provider=Provider.MODRINTH,
        project_page_url=PROJECT,
        file_page_url=FILE,
        version="1",
        filename="alpha.jar",
        match_reasons=(reason,),
    )


def test_detect_reuses_one_identity_and_requires_review_of_weak_matches(workspace: Workspace) -> None:
    w = workspace
    with (
        patch.object(launcher, "_local_file_identity", wraps=launcher._local_file_identity) as identity,
        patch.object(launcher, "_modrinth_exact_project_candidate", return_value=project(ModPageMatchConfidence.EXACT)),
        patch.object(
            launcher, "_discover_modrinth_candidates", return_value=(file_candidate(LauncherMetadataMatchReason.SHA1),)
        ),
        patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), ModType.CLIENT)) as resolve,
        patch.object(launcher, "_murmur2_32", side_effect=AssertionError("Unneeded CurseForge fingerprint")),
    ):
        preview = w.preview(providers=[Provider.MODRINTH])
        assert preview.preview_id and preview.files and preview.pages
        assert preview.proposed.modrinth == FILE
        assert preview.mod_pages[0].url == PROJECT
        assert w.save(preview.preview_id).status_code == 200
        identity.assert_called_once()
        resolve.assert_awaited_once()


def test_clear_and_unavailable_provider_skip_all_file_and_network_work(workspace: Workspace) -> None:
    with (
        patch.object(launcher, "_curseforge_api_key", return_value=None),
        patch.object(launcher, "_local_file_identity", side_effect=AssertionError("Unexpected scan")),
        patch("apps._provider_http.AsyncClient", side_effect=AssertionError("Unexpected client")),
    ):
        cleared = workspace.preview(mode="fetch", clear=[Provider.MODRINTH])
        assert cleared.proposed == cleared.current and cleared.preview_id is None
        unavailable = workspace.preview(providers=[Provider.CURSEFORGE])
        assert unavailable.preview_id is None
        assert unavailable.provider_errors[0].provider is Provider.CURSEFORGE


def release(version_id: str, number: str) -> dict[str, object]:
    return {
        "id": version_id,
        "project_id": "alpha",
        "version_number": number,
        "files": [
            {
                "filename": "alpha.jar",
                "size": len(b"original"),
                "url": "https://cdn.modrinth.com/private/alpha.jar",
                "hashes": {"sha1": "1" * 40, "sha512": "2" * 128},
            }
        ],
    }


def test_file_lookup_and_resolution_share_the_same_release_list(workspace: Workspace) -> None:
    requests: list[str] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path == "/v2/project/alpha/version":
            return httpx2.Response(200, json=[release("release", "1")])
        assert request.url.path == "/v2/project/alpha"
        return httpx2.Response(200, json={"client_side": "required", "server_side": "optional"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    with patch("apps._provider_http.AsyncClient", return_value=client) as create_client:
        preview = workspace.preview(mode="files", mod_pages=[{"name": "Alpha", "url": PROJECT}])
        assert preview.files and preview.preview_id and preview.proposed.modrinth == FILE
        assert workspace.save(preview.preview_id).status_code == 200
    create_client.assert_called_once_with(timeout=30)
    assert client.is_closed
    assert requests == ["/v2/project/alpha/version", "/v2/project/alpha"]


def test_ambiguous_projects_and_files_stay_in_review(workspace: Workspace) -> None:
    w = workspace
    strong = project(ModPageMatchConfidence.STRONG)
    possible = project(ModPageMatchConfidence.POSSIBLE)
    group = ModPageProviderCandidates(provider=Provider.MODRINTH, candidates=(strong, possible))
    assert group.automatic_page == strong.page
    assert group.model_copy(update={"candidates": (strong, strong)}).automatic_page is None
    file = file_candidate(LauncherMetadataMatchReason.SHA1)
    files = LauncherMetadataProviderCandidates(
        provider=Provider.MODRINTH, project_page_url=PROJECT, candidates=(file, file)
    )
    assert files.automatic_url is None
    with (
        patch.object(launcher, "_modrinth_exact_project_candidate", return_value=None),
        patch.object(launcher, "_search_modrinth_projects", return_value=(possible,)),
        patch.object(
            launcher,
            "_discover_modrinth_candidates",
            return_value=(file_candidate(LauncherMetadataMatchReason.FILENAME),),
        ) as find_files,
        patch.object(launcher, "_resolve_modrinth", side_effect=AssertionError("Unreviewed selection")),
    ):
        preview = w.preview(providers=[Provider.MODRINTH])
        assert preview.pages and preview.pages.candidates == (possible,)
        assert not preview.mod_pages and preview.preview_id is None
        find_files.assert_not_awaited()
        preview = w.preview(mode="files", mod_pages=[strong.page.model_dump()], providers=[Provider.MODRINTH])
        assert preview.files and preview.files.candidates and preview.proposed.modrinth is None
        find_files.assert_awaited_once()
        assert w.manager.get(w.first.name).cfg.mod_pages == ()


def test_invalid_selections_and_legacy_writes_are_rejected(workspace: Workspace) -> None:
    w = workspace
    for options in (
        {"base_preview_id": "a" * 32},
        {"mode": "inspect", "providers": [Provider.MODRINTH], "base_preview_id": "a" * 32},
        {"providers": []},
        {"launcher_urls": {"other": FILE}},
        {"launcher_urls": {"modrinth": True}},
        {"providers": [Provider.STEAM]},
        {"providers": [Provider.MODRINTH, Provider.MODRINTH]},
        {"clear": [Provider.MODRINTH], "launcher_urls": {"modrinth": FILE}},
        {"providers": [Provider.CURSEFORGE], "launcher_urls": {"modrinth": FILE}},
        {"id": "alpha.jar"},
        {"mode": "inspect", "clear": [Provider.CURSEFORGE]},
        {"launcher_urls": {"curseforge_reference": {"project_id": True, "file_id": 12}}},
    ):
        response = w.client.post(
            f"{ROOT}/preview",
            json={
                "id": w.first.id,
                "revision": w.catalogue.revision,
                **options,
            },
        )
        assert response.status_code == 422, response.text
    for path in ("metadata/discover", "metadata/apply", "alpha.jar/mod-pages/resolve", "alpha.jar/launcher-metadata"):
        assert w.client.post(f"{MODS}/{path}", json={}).status_code == 404


def test_portal_enforces_origin_permission_and_scopes(workspace: Workspace) -> None:
    w = workspace
    portal = FastAPI()
    service = ModWebService()
    portal.include_router(create_mod_router(service))
    with (
        TestClient(portal) as client,
        patch.object(service, "workspace_access", return_value=(USER, NODE)) as access,
        patch.object(service, "_remote_json_async") as remote,
    ):
        preview = dict(id=w.first.id, revision=w.catalogue.revision, mode="inspect")
        url = f"{BASE}/mods/{MetadataPath.PREVIEW}"
        assert client.post(url, json=preview, headers={"origin": "https://other.test"}).status_code == 403
        assert client.post(url, json={**preview, "id": "alpha.jar"}).status_code == 422
        remote.assert_not_awaited()
        scan = w.scan()
        review = w.finish(scan)
        for path, data, result, scope in (
            (MetadataPath.PREVIEW, preview, w.preview(mode="inspect"), NodeApiScope.MODS_READ),
            (MetadataPath.JOB, {}, MetadataJobResponse(job=review), NodeApiScope.MODS_READ),
            (MetadataPath.DISCOVER, {"revision": w.catalogue.revision}, review, NodeApiScope.MODS_READ),
            (
                MetadataPath.APPLY,
                dict(revision=w.catalogue.revision, discovery_id=scan, ids=[w.first.id]),
                MetadataJobStatus(job_id="1" * 32, kind="apply", total=1),
                NodeApiScope.MODS_WRITE,
            ),
            (
                MetadataPath.CANCEL,
                {"job_id": scan},
                MetadataJobStatus(job_id=scan, kind="discovery", total=3, state=MetadataState.CANCEL_REQUESTED),
                NodeApiScope.MODS_WRITE,
            ),
        ):
            remote.return_value = result.model_dump(mode="json")
            response = client.post(f"{BASE}/mods/{path}", json=data)
            assert response.status_code == 200, response.text
            assert access.await_args is not None and remote.await_args is not None
            assert access.await_args.kwargs["level"] == Power_Level.sudo
            assert remote.await_args.kwargs["scopes"] == (scope,)
            assert remote.await_args.kwargs["json_payload"] == data
            assert remote.await_args.kwargs["path"].endswith(f"/mods/{path}")


def test_explicit_file_page_cannot_fall_back_to_a_different_release(workspace: Workspace) -> None:
    with (
        patch.object(
            launcher, "_discover_modrinth_candidates", return_value=(file_candidate(LauncherMetadataMatchReason.SHA1),)
        ),
        patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), None)) as resolve,
    ):
        preview = workspace.preview(mode="files", mod_pages=[{"name": "Modrinth", "url": f"{PROJECT}/version/other"}])
    assert preview.provider_errors and preview.provider_errors[0].provider is Provider.MODRINTH
    assert preview.proposed.modrinth is None
    resolve.assert_not_awaited()


def test_unavailable_curseforge_key_cannot_downgrade_a_verified_reference(workspace: Workspace) -> None:
    w = workspace
    saved = CurseForgeModMetadata(project_id=123, file_id=456, description="Keep this", verified=True)
    with patch.object(launcher, "_resolve_curseforge_source", return_value=saved):
        assert w.save(launcher_urls={"curseforge_reference": {"project_id": 123, "file_id": 456}}).status_code == 200
    w.catalogue = w.reload()
    with patch.object(launcher, "_curseforge_api_key", return_value=None):
        preview = w.preview(mode="fetch")
    assert preview.provider_errors and preview.provider_errors[0].provider is Provider.CURSEFORGE
    assert preview.preview_id is None and preview.proposed == preview.current


def test_bulk_skips_directories_and_does_not_apply_ambiguous_fingerprints(workspace: Workspace) -> None:
    w = workspace
    folder = w.manager.folder / "configs"
    folder.mkdir()
    with patch("node_api.mod_service._MOD_INVENTORY_CACHE_TTL_SECONDS", 0):
        w.catalogue = w.reload()
    directory = next(row for row in w.catalogue.mods if row.name == folder.name)
    assert (
        w.client.post(f"{ROOT}/discover", json={"ids": [directory.id], "revision": w.catalogue.revision}).status_code
        == 409
    )
    requested: list[str] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        requested.append(request.url.path)
        if request.url.path == "/v2/version_files":
            return httpx2.Response(200, json={})
        if request.url.path == "/v1/fingerprints/432":
            fingerprint = launcher._curseforge_fingerprint(b"original")
            return httpx2.Response(
                200,
                json={
                    "data": {
                        "exactMatches": [
                            {"file": {"fileFingerprint": fingerprint, "id": file_id, "modId": 10}}
                            for file_id in (11, 12)
                        ]
                    }
                },
            )
        assert request.url.path == "/v1/mods"
        return httpx2.Response(200, json={"data": [{"id": 10, "slug": "alpha"}]})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    with (
        patch(
            "node_api.launcher_metadata.discover_bulk_launcher_metadata", new=launcher.discover_bulk_launcher_metadata
        ),
        patch("apps._provider_http.AsyncClient", return_value=client),
        patch.object(launcher, "_curseforge_api_key", return_value="test"),
    ):
        scan = w.scan()
        review = w.finish(scan)
    assert isinstance(review.result, MetadataReview)
    assert len(review.result.entries) == 3
    assert all(entry.status is BulkLauncherMetadataStatus.UNMATCHED for entry in review.result.entries)
    assert sorted(requested) == ["/v1/fingerprints/432", "/v2/version_files"]
    assert w.apply(scan, type_ids=[]).status_code == 409


def test_conflicting_bulk_edits_cannot_overwrite_a_shared_classification(workspace: Workspace) -> None:
    w = workspace
    with patch(f"{__name__}.modrinth", return_value=modrinth("shared")):
        scan = w.scan()
        w.finish(scan)
    before = w.manager.db_path.read_bytes()
    shared = w.manager.shared_metadata.snapshot()
    result = w.apply(scan)
    w.finish(result.json()["job_id"], MetadataState.FAILED)
    assert w.manager.db_path.read_bytes() == before and w.manager.shared_metadata.snapshot() == shared
    assert all(mod.enabled_path.is_file() for mod in w.manager.list_mods())


@pytest.mark.parametrize("already_staged", [False, True])
def test_replacement_while_staging_invalidates_the_whole_batch(workspace: Workspace, already_staged: bool) -> None:
    w = workspace
    scan = w.scan()
    w.finish(scan)
    changed = w.manager.get(w.first.name if already_staged else w.second.name)
    original = w.manager._set_shared_metadata
    before = w.manager.db_path.read_bytes()

    def replace(mod: Mod, *, persist: bool = True) -> None:
        original(mod, persist=persist)
        if mod.name == w.first.name:
            changed.storage_path.write_bytes(b"replacement")

    with patch.object(w.manager, "_set_shared_metadata", side_effect=replace):
        type_ids = [w.second.id if already_staged else w.first.id]
        w.finish(w.apply(scan, type_ids=type_ids).json()["job_id"], MetadataState.FAILED)
    assert changed.storage_path.read_bytes() == b"replacement"
    assert w.manager.db_path.read_bytes() == before
    assert all(mod.enabled_path.is_file() and mod.cfg.platforms.modrinth is None for mod in w.manager.list_mods())


@pytest.mark.parametrize("reference", ["2.0", "release"])
def test_modrinth_version_id_has_priority_over_ambiguous_version_numbers(workspace: Workspace, reference: str) -> None:
    def provider(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/version"):
            return httpx2.Response(
                200, json=[release("other", "release"), release("first", "2.0"), release("release", "2.0")]
            )
        return httpx2.Response(200, json={"client_side": "required", "server_side": "optional"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    with patch("apps._provider_http.AsyncClient", return_value=client):
        preview = workspace.preview(mode="fetch", launcher_urls={"modrinth": f"{PROJECT}/version/{reference}?track=1"})
    if reference == "2.0":
        assert preview.provider_errors and preview.preview_id is None
    else:
        assert preview.preview_id and preview.proposed.modrinth == FILE
        assert workspace.save(preview.preview_id).status_code == 200
        metadata = workspace.manager.get(workspace.first.name).cfg.platforms.modrinth
        assert metadata and metadata.version_id == "release"
