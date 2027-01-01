"""Shared Portal notes and the reviewed node changelog across the publication boundary."""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from diskcache import Cache
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from _mod_ops import ClientPackValidationError
from _security import Power_Level
from apps._client_pack_changelog import client_pack_changelog
from apps._config import ClientPackModSnapshot, ClientPackNameChange
from apps._mod_models import CLIENT_PACK_CHANGELOG_MAX_LENGTH
from apps._mod_workspace import NodeClientPackPublishRequest
from checks.home_helpers import ENTRY
from checks.node_api_helpers import _app_config, _build_app
from checks.workspace_helpers import BASE, NODE, USER
from node_api.service import NodeApiService
from node_auth import NodeApiScope
from web_api.mod_models import ModPackDraft
from web_api.mod_routes import create_mod_router
from web_dash.backend import ModWebDashboardBackend
from web_dash.client_pack_drafts import ClientPackDraftStore
from web_dash.service import ModWebService

PACK = f"{BASE}/mods/pack"
PUBLISH = f"{BASE}/mods/publish"
DRAFT = f"{PACK}/draft"
REVISION = "a" * 64


def test_upgrade_preserves_shared_drafts_and_distinguishes_empty_from_missing(tmp_path: Path) -> None:
    with Cache(str(tmp_path)) as legacy:
        legacy.set(("client_pack_changelog", "yuki", "minecraft"), "Existing notes")
    with closing(ClientPackDraftStore(tmp_path)) as store:
        original = store.get(" Yuki ", "Minecraft")
        assert original.changelog == "Existing notes" and original.revision is not None
        empty = store.save("Yuki", "Minecraft", ModPackDraft(changelog="   ", revision=original.revision))
        assert empty is not None and empty.changelog == "" and empty.revision is not None
    with closing(ClientPackDraftStore(tmp_path)) as reopened:
        assert reopened.get("yuki", "minecraft") == empty
        assert reopened.get("erin", "minecraft").revision is None
        assert reopened.get("yuki", "other").revision is None
        assert reopened.clear("Yuki", "Minecraft", empty.revision)
        assert reopened.get("yuki", "minecraft").revision is None


def test_concurrent_edits_and_delayed_cleanup_are_revision_checked(tmp_path: Path) -> None:
    with closing(ClientPackDraftStore(tmp_path)) as first, closing(ClientPackDraftStore(tmp_path)) as second:
        draft = ModPackDraft(changelog="Shared notes", revision=None)
        saved = first.save("Yuki", "Minecraft", draft)
        assert saved and saved.revision
        assert second.save("Yuki", "Minecraft", draft) is None
        repeated = second.save("Yuki", "Minecraft", saved)
        assert repeated and repeated.revision != saved.revision
        assert not first.clear("Yuki", "Minecraft", saved.revision)
        assert first.get("Yuki", "Minecraft") == repeated


type _Portal = tuple[ModWebService, TestClient]


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[_Portal]:
    with closing(ClientPackDraftStore(tmp_path)) as store:
        service = ModWebService(backend=ModWebDashboardBackend(client_pack_drafts=store))
        api = FastAPI()
        api.include_router(create_mod_router(service))
        with TestClient(api) as client:
            yield service, client


def test_portal_draft_access_and_preview(portal: _Portal) -> None:
    service, client = portal
    with (
        patch.object(service, "workspace_access", return_value=(USER, NODE)) as access,
        patch.object(service, "_user_level", return_value=Power_Level.admin) as level,
        patch.object(service, "_remote_app_entry_async", return_value=replace(ENTRY, name="example")) as load,
        patch.object(service, "_remote_json_async") as remote,
    ):
        first = client.get(PACK).json()
        assert first["draft"] == {"revision": None, "changelog": ""}
        assert first["changelog_limit"] == CLIENT_PACK_CHANGELOG_MAX_LENGTH
        change = {"revision": None, "changelog": "  Shared notes.  "}
        assert client.put(DRAFT, json=change, headers={"origin": "https://other.test"}).status_code == 403
        for invalid in (None, 1, "x" * (CLIENT_PACK_CHANGELOG_MAX_LENGTH + 1)):
            assert client.put(DRAFT, json=dict(change, changelog=invalid)).status_code == 422
        response = client.put(DRAFT, json=change)
        assert response.status_code == 200 and response.json()["changelog"] == "Shared notes."
        assert access.await_args is not None and load.await_args is not None
        assert access.await_args.kwargs["level"] == Power_Level.admin
        assert load.await_args.kwargs["properties_only"]
        conflict = client.put(DRAFT, json=change)
        assert conflict.status_code == 409 and conflict.json()["detail"] == response.json()
        assert conflict.headers["cache-control"] == "no-store"
        assert client.get(PACK).json()["draft"] == response.json()
        remote.assert_not_awaited()
        remote.return_value = {"automation": "unchanged", "changelog": "Notes"}
        preview = client.post(f"{PACK}/preview", json={"revision": REVISION, "changelog": "Notes"})
        assert preview.json() == remote.return_value
        assert remote.await_args is not None
        assert remote.await_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        assert access.await_args.kwargs["level"] == Power_Level.admin

        remote.return_value = {"requirements": [], "providers": {"client": [], "server": []}}
        options = client.post(f"{BASE}/mods/compatibility/substitutes", json={"revision": REVISION})
        assert options.json() == remote.return_value
        assert access.await_args.kwargs["level"] == Power_Level.admin
        assert remote.await_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        assert remote.await_args.kwargs["path"].endswith("/mods/compatibility/substitutes")
        level.return_value = Power_Level.visitor
        visitor = client.get(PACK)
        assert visitor.json()["draft"] is None and "Shared notes" not in visitor.text
        choices = {"revision": REVISION, "ids": []}
        remote.return_value = {
            "selected": ["library.jar"], "required_by": {"library.jar": ["map.jar"]}, "unavailable": {},
        }
        selection = client.post(f"{PACK}/selection", json=choices)
        assert selection.json() == remote.return_value
        assert access.await_args.kwargs["level"] == Power_Level.visitor
        assert remote.await_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        assert remote.await_args.kwargs["json_payload"] == choices
        assert remote.await_args.kwargs["path"].endswith("/mods/pack/selection")
        load.return_value = replace(ENTRY, scope="gmod", name="example")
        assert client.put(DRAFT, json=response.json()).status_code == 404


def test_publication_keeps_drafts_on_failure_and_clears_only_the_reviewed_draft(portal: _Portal) -> None:
    service, client = portal
    store = service._backend.client_pack_drafts
    initial = store.save("erin", "example", ModPackDraft(changelog="Draft.", revision=None))
    assert initial is not None
    publish = dict(revision=REVISION, draft_revision=initial.revision, include_automatic=False)
    with (
        patch.object(service, "workspace_access", return_value=(USER, NODE)) as access,
        patch.object(service, "_remote_app_entry_async", return_value=replace(ENTRY, name="example")) as load,
        patch.object(service, "_remote_json_async") as remote,
    ):
        conflict = client.post(PUBLISH, json=dict(publish, draft_revision=None))
        assert conflict.status_code == 409 and conflict.json()["detail"] == initial.model_dump()
        load.assert_awaited_once_with(NODE, "example", USER, properties_only=True)
        assert client.post(PUBLISH, json=dict(publish, changelog="Override")).status_code == 422
        remote.assert_not_awaited()
        remote.side_effect = HTTPException(412, "Review changes.")
        assert client.post(PUBLISH, json=publish).status_code == 412
        assert access.await_args is not None and remote.await_args is not None
        assert access.await_args.kwargs["level"] == Power_Level.admin
        assert store.get("erin", "example") == initial
        assert remote.await_args.kwargs["json_payload"] == dict(
            revision=REVISION, changelog="Draft.", include_automatic=False,
        )

        def edit_during_publication(**_: object) -> dict[str, str]:
            store.save("erin", "example", ModPackDraft(changelog="Next release.", revision=initial.revision))
            return {"published_version": "1", "message": "Published."}

        remote.side_effect = edit_during_publication
        response = client.post(PUBLISH, json=publish)
        assert response.status_code == 200 and "kept" in response.json()["message"]
        newer = store.get("erin", "example")
        assert newer.changelog == "Next release."
        remote.side_effect = None
        remote.return_value = {"published_version": "2", "message": "Published."}
        assert client.post(PUBLISH, json=dict(publish, draft_revision=newer.revision)).status_code == 200
        assert store.get("erin", "example").revision is None


@pytest.mark.parametrize("manual", ["", "Update.\n\nAdded mods:\n- Alpha\n\nUpdated name lists:\n- Eko"])
def test_preview_matches_committed_release_and_merges_existing_sections(manual: str) -> None:
    app = _build_app(Mock())
    app.cfg.client_pack_published_hash = "a" * 64
    app.cfg.client_pack_published_mods = (ClientPackModSnapshot(name="old.jar", friendly="Old"),)
    app.cfg.client_pack_name_changes = (
        ClientPackNameChange(group_id="eko", label="Eko", original_revision="a" * 64),
        ClientPackNameChange(group_id="rebirth", label="Rebirth", original_revision="b" * 64),
    )
    current = tuple(ClientPackModSnapshot(name=label + ".jar", friendly=label) for label in ("Alpha", "Beta"))
    service = NodeApiService()._client_packs
    with patch.object(service, "default_mod_snapshots", return_value=current):
        preview = service.preview_changelog(app, NodeClientPackPublishRequest(changelog=manual))
    assert preview.automation == "available"
    assert "Updated name lists:\n- Eko\n- Rebirth" in preview.changelog
    assert "Added mods:\n- Alpha\n- Beta" in preview.changelog
    assert preview.changelog.count("- Alpha") == preview.changelog.count("- Eko") == 1
    assert "Removed mods:\n- Old" in preview.changelog
    app.publish_client_pack("b" * 64, changelog=manual, mods=current)
    assert app.cfg.client_pack_published_changelog == preview.changelog


def test_overflow_can_be_resolved_with_manual_notes_without_losing_snapshots() -> None:
    app = _build_app(Mock())
    current = (ClientPackModSnapshot(name="alpha.jar", friendly="Alpha"),)
    manual = "😀" * CLIENT_PACK_CHANGELOG_MAX_LENGTH
    with pytest.raises(ValueError, match="must be at most"):
        app.publish_client_pack("a" * 64, changelog=manual, mods=current)
    assert not app.client_pack_releases
    app.publish_client_pack("a" * 64, changelog=manual, mods=current, include_automatic=False)
    assert app.cfg.client_pack_published_changelog == manual
    assert app.cfg.client_pack_published_mods == current


def test_preview_reports_snapshot_failure_without_exposing_it_as_release_notes() -> None:
    service = NodeApiService()._client_packs
    app = _build_app(Mock())
    with patch.object(service, "default_mod_snapshots", side_effect=ClientPackValidationError("private path")) as snapshots:
        preview = service.preview_changelog(app, NodeClientPackPublishRequest(changelog="Notes."))
        assert preview.automation == "unavailable" and preview.changelog == "Notes."
        manual = service.preview_changelog(app, NodeClientPackPublishRequest(changelog="Notes.", include_automatic=False))
        assert manual.automation == "disabled" and manual.changelog == "Notes."
        snapshots.assert_called_once()


def test_generated_notes_explain_only_distinct_changes_and_recognise_older_headings() -> None:
    cfg = _app_config()
    alpha = ClientPackModSnapshot(name="alpha-1.jar", friendly="Alpha", version="1")
    beta = ClientPackModSnapshot(name="beta.jar", friendly="Beta")
    current = (alpha.model_copy(update={"name": "alpha-2.jar", "version": "2"}), beta)
    original = "My notes.\n\nInitial client pack contents:\n- Alpha (2)"
    assert client_pack_changelog(cfg, current, original, include_automatic=True).changelog == original + "\n- Beta"

    cfg.client_pack_published_mods = (alpha, beta.model_copy(update={"name": "old.jar"}))
    cfg.client_pack_name_changes = (ClientPackNameChange(group_id="eko", label="Eko", original_revision="a" * 64),)
    manual = "Updated names lists:\n- Eko"
    merged = client_pack_changelog(cfg, current, manual, include_automatic=True)
    assert merged.changelog == manual + "\n\nUpdated mods:\n- Alpha — version 1 to 2\n- Beta — file old.jar to beta.jar"


def test_generated_lists_stay_separate_from_manual_bullets_and_metadata() -> None:
    cfg = _app_config()
    mods = (
        ClientPackModSnapshot(name="alpha.jar", friendly="Alpha"),
        ClientPackModSnapshot(name="beta.jar", friendly="Beta\n- Extra"),
    )
    notes = "Initial mods:\r\n- Alpha\r\n\r\n- Restart the game."
    result = client_pack_changelog(cfg, mods, notes, include_automatic=True)
    assert result.changelog == "Initial mods:\n- Alpha\n- Beta - Extra\n\n- Restart the game."
    assert client_pack_changelog(cfg, mods, result.changelog, include_automatic=True) == result


def test_duplicate_display_names_identify_the_files_only_when_needed() -> None:
    cfg = _app_config()
    mods = tuple(ClientPackModSnapshot(name=name, friendly="Alpha", version="1") for name in ("a.jar", "b.jar"))
    initial = client_pack_changelog(cfg, mods, "", include_automatic=True)
    assert initial.changelog == "Initial mods:\n- Alpha (1) — file a.jar\n- Alpha (1) — file b.jar"
    cfg.client_pack_published_mods = mods
    changes = tuple(mod.model_copy(update={"version": "2"}) for mod in mods)
    updates = client_pack_changelog(cfg, changes, "", include_automatic=True)
    assert updates.changelog == "Updated mods:\n- Alpha — version 1 to 2 — file a.jar\n- Alpha — version 1 to 2 — file b.jar"
