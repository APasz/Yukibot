"""GMod Workshop configuration across the Mods feed, browser proxy and real settings files."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response

from _security import Power_Level
from apps._mod_metadata import ScopeModMetadataStore
from apps._mod_models import ModAction
from apps._mod_workspace import ModCatalogue, ModFeed
from apps.gmod import Gmod, gmod_settings_path, gmod_workshop_manifest_path
from checks import gmod_check, gmod_workshop_check as steam
from checks.mod_workspace_check import _node_workspace, local_workspace
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.mod_service import NodeModService
from node_auth import NodeApiScope
from web_api.mod_routes import create_mod_router
from web_dash.service import ModWebService

MODS = "/api/node/apps/gmod_alpha/mods"
WORKSHOP = f"{MODS}/workshop"
REFRESH = f"{MODS}/sources/steam_workshop/refresh"
LINK = "https://steamcommunity.com/sharedfiles/filedetails/?id="
OFFLINE_COLLECTION = "18446744073709551615"
_TITLES = {"100": "Sandbox essentials", "200": "Wire tools", "300": "Precision builder"}


def _respond(url: str, data: Mapping[str, str]) -> object:
    if url == steam._COLLECTION_ENDPOINT:
        collection = data["publishedfileids[0]"]
        if collection == OFFLINE_COLLECTION:
            raise TimeoutError()
        return steam._collection_payload(collection, ("200", "300"))
    assert url == steam._DETAILS_ENDPOINT
    return steam._details_payload(*(
        steam._detail(item, title=_TITLES.get(item, f"Addon {item}"))
        for key, item in data.items() if key.startswith("publishedfileids")
    ))


@dataclass
class Workshop:
    app: Gmod
    client: TestClient
    acl: Mock
    transport: steam._SteamTransport

    def catalogue(self) -> ModCatalogue:
        response = self.client.get(f"{MODS}/catalogue")
        assert response.status_code == 200, response.text
        catalogue = ModFeed.model_validate(response.json()).catalogue
        assert catalogue is not None
        return catalogue

    def save(self, revision: str, **values: object) -> Response:
        return self.client.put(WORKSHOP, json={"revision": revision, **values})

    def delete(self, revision: str, *ids: str) -> Response:
        return self.client.post(f"{MODS}/batch", json=dict(revision=revision, ids=ids, action="delete"))

    def require(self, revision: str, row_id: str, required: bool) -> Response:
        return self.client.put(f"{MODS}/edit", json=dict(
            revision=revision, id=row_id, change=dict(action="update_client_required", client_required=required),
        ))


@contextmanager
def workshop_api(directory: Path) -> Iterator[tuple[FastAPI, Gmod, Mock, steam._SteamTransport]]:
    game = gmod_check.GmodIntegrationTests._app(directory)
    api, acl = _node_workspace(game)
    transport = steam._SteamTransport(_respond)
    with patch.object(game.workshop_source, "_session_factory", steam._FakeSessionFactory(transport)):
        yield api, game, acl, transport


@pytest.fixture
def workshop(tmp_path: Path) -> Iterator[Workshop]:
    with workshop_api(tmp_path) as (api, game, acl, transport), TestClient(api) as client:
        yield Workshop(game, client, acl, transport)


def test_collection_and_auto_update_are_reviewed_without_steam_on_save(workshop: Workshop) -> None:
    w = workshop
    empty = w.catalogue()
    assert empty.can_manage_workshop and not empty.mods
    assert w.save(empty.revision, collection_id=LINK + "100").status_code == 200
    assert not w.transport.requests
    assert w.save(empty.revision, collection_id=None).status_code == 412
    mounted = w.catalogue()
    state = mounted.sources[0].workshop
    assert state and state.collection_id == "100" and state.collection_title == "Sandbox essentials"
    assert state.server_mounted_count == 2 and state.auto_update
    assert [row.name for row in mounted.mods] == ["200", "300"]
    assert len(w.transport.requests) == 2
    assert w.client.get(f"{MODS}/catalogue?known={mounted.revision}").json()["catalogue"] is None

    assert w.save(mounted.revision, auto_update=False).status_code == 200
    updated = w.catalogue()
    assert updated.sources[0].workshop == state.model_copy(update={"auto_update": False})
    assert updated.mods == mounted.mods and updated.revision != mounted.revision
    assert len(w.transport.requests) == 2
    assert w.save(updated.revision, collection_id=None).status_code == 200
    cleared = w.catalogue()
    assert not cleared.mods and cleared.sources[0].healthy
    assert not gmod_workshop_manifest_path(w.app.directory).exists()


def test_client_changes_only_resolve_new_ids_and_batch_once(workshop: Workshop) -> None:
    w = workshop
    w.app.update_workshop_collection("100")
    mounted = w.catalogue()
    first = mounted.mods[0]
    assert ModAction.UPDATE_CLIENT_REQUIRED in first.actions and ModAction.DELETE not in first.actions
    assert w.require(mounted.revision, first.id, True).status_code == 200
    required = w.catalogue()
    assert required.mods[0].client_required and len(w.transport.requests) == 2
    assert w.require(mounted.revision, first.id, False).status_code == 412
    assert w.save(required.revision, item_reference=LINK + "400").status_code == 200
    added = w.catalogue()
    assert len(w.transport.requests) == 3
    assert w.transport.requests[-1].data == {"itemcount": "1", "publishedfileids[0]": "400"}
    assert w.save(added.revision, client_content_ids=["200", "400", "500"]).status_code == 200
    before = w.catalogue()
    assert len(w.transport.requests) == 4
    explicit = [row.id for row in before.mods if ModAction.DELETE in row.actions]
    assert len(explicit) == 2
    assert w.delete(before.revision, *explicit, first.id).status_code == 403
    assert w.require(before.revision, explicit[0], False).status_code == 403
    assert w.catalogue() == before

    settings = w.app.settings
    assert settings is not None
    with patch.object(settings.app, "save", wraps=settings.app.save) as save:
        response = w.delete(before.revision, *reversed(explicit))
        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()["results"]] == explicit[::-1]
        save.assert_called_once()
    assert w.delete(before.revision, *explicit).status_code == 412
    after = w.catalogue()
    assert after.mods == required.mods
    assert w.require(after.revision, first.id, False).status_code == 200
    assert w.catalogue().mods == mounted.mods
    assert "resource.AddWorkshop" not in gmod_workshop_manifest_path(w.app.directory).read_text()
    assert len(w.transport.requests) == 4


def test_offline_edits_retain_only_current_members_and_explicit_ids(workshop: Workshop) -> None:
    w = workshop
    w.app.update_workshop_collection("100")
    manifest = w.app.update_client_content_workshop_ids(("200", "400"))
    before = w.catalogue()
    w.transport.failure = TimeoutError()
    with patch.object(w.app, "sync_workshop_manifest", side_effect=AssertionError("Refresh rewrote the manifest")):
        response = w.client.post(REFRESH)
        assert response.status_code == 200 and response.json() == {"app_name": w.app.name}
    cached = w.catalogue()
    assert cached.mods == before.mods and cached.sources[0].using_cached_entries
    assert w.save(cached.revision, collection_id="600").status_code == 200
    changed = w.catalogue()
    source = changed.sources[0]
    assert source.warning and not source.healthy and source.workshop
    assert source.workshop.collection_id == "600" and source.workshop.collection_title is None
    assert source.workshop.server_mounted_count == 0
    assert [row.name for row in changed.mods] == ["200", "400"]
    assert all(ModAction.DELETE in row.actions for row in changed.mods)
    requests = len(w.transport.requests)
    assert w.save(changed.revision, item_reference="500").status_code == 200
    offline = w.catalogue()
    assert offline.mods[-1].friendly == "Workshop item 500"
    assert w.delete(offline.revision, offline.mods[-1].id).status_code == 200
    assert "500" not in manifest.read_text()
    assert len(w.transport.requests) == requests
    w.transport.failure = None
    assert w.client.post(REFRESH).status_code == 200
    restored = w.catalogue()
    assert restored.sources[0].healthy and restored.mods == before.mods


def test_first_load_offline_allows_removal_and_recovers_without_an_empty_warning(workshop: Workshop) -> None:
    w = workshop
    w.transport.failure = TimeoutError()
    w.app.add_client_content_workshop_item("200")
    before = w.catalogue()
    assert not before.sources[0].healthy and not before.sources[0].using_cached_entries
    assert before.mods[0].name == "200"
    assert w.delete(before.revision, before.mods[0].id).status_code == 200
    after = w.catalogue()
    assert not after.mods and after.sources[0].healthy
    assert len(w.transport.requests) == 1


def test_external_reload_bypasses_the_node_cache_even_after_a_stale_edit(workshop: Workshop) -> None:
    w = workshop
    w.app.update_workshop_collection("100")
    before = w.catalogue()
    w.transport.failure = TimeoutError()
    w.app.update_workshop_collection("600")
    assert w.require(before.revision, before.mods[0].id, True).status_code == 412
    current = w.catalogue()
    assert not current.mods and current.sources[0].warning
    state = current.sources[0].workshop
    assert state and state.collection_id == "600" and not state.client_content_ids
    w.app.update_workshop_collection(None)
    cleared = w.catalogue()
    assert not cleared.mods and cleared.sources[0].healthy


def test_poll_reuses_unchanged_rows_but_detects_shared_description_edits(workshop: Workshop) -> None:
    w = workshop
    w.app.add_client_content_workshop_item("200")
    before = w.catalogue()
    edit = dict(id=before.mods[0].id, revision=before.revision,
                change=dict(action="update_description", description="First description"))
    assert w.client.put(f"{MODS}/edit", json=edit).status_code == 200
    described = w.catalogue()
    assert described.mods[0].description == "First description"
    with patch("node_api.mod_service._MOD_INVENTORY_CACHE_TTL_SECONDS", 0):
        with patch.object(NodeModService, "_inventory_entry_to_node_entry", side_effect=AssertionError("Rebuilt row")):
            assert w.client.get(f"{MODS}/catalogue?known={described.revision}").json()["catalogue"] is None
        store = ScopeModMetadataStore.for_scope(w.app.cfg.apps_dir, w.app.scope)
        store.save_description(store.snapshot().mods[0].identities, "Changed on another instance")
        updated = w.catalogue()
        assert updated.mods[0].description == "Changed on another instance"
        assert updated.revision != described.revision
        assert len(w.transport.requests) == 1


def test_reject_conflicts_and_malformed_workshop_requests(workshop: Workshop) -> None:
    w = workshop
    w.app.update_workshop_collection("100")
    w.app.add_client_content_workshop_item("400")
    before = w.catalogue()
    for payload in (
        {}, dict(auto_update=1), dict(auto_update="false"), dict(auto_update=True, collection_id="200"),
        dict(collection_id="400"), dict(collection_id=""), dict(item_reference="400"), dict(item_reference="100"),
        dict(item_reference="https://example.com/?id=100"), dict(item_reference=LINK + "200\n300"),
        dict(collection_id=LINK + "200\t300"), dict(client_content_ids=["001"]),
        dict(client_content_ids=["100"]), dict(client_content_ids=["200", " 200 "]),
        dict(client_content_ids=["18446744073709551616"]), dict(client_content_ids=[200]),
    ):
        response = w.save(before.revision, **payload)
        assert response.status_code == 422, (payload, response.text)
    assert w.client.put(WORKSHOP, json={"auto_update": False}).status_code == 422
    assert w.catalogue() == before
    assert w.save(before.revision, item_reference="18446744073709551615").status_code == 200


def test_workshop_permissions_and_wrong_game(workshop: Workshop, tmp_path: Path) -> None:
    w = workshop
    w.app.update_workshop_collection("100")
    w.app.add_client_content_workshop_item("400")
    for level in (Power_Level.visitor, Power_Level.admin):
        w.acl.level_of.return_value = level
        data = w.catalogue()
        assert not data.can_manage_workshop
        assert data.sources[0].workshop and data.sources[0].workshop.collection_id == "100"
        assert not any(row.actions for row in data.mods)
        assert w.save(data.revision, auto_update=False).status_code == 403
        assert w.require(data.revision, data.mods[0].id, True).status_code == 403
        assert w.delete(data.revision, data.mods[-1].id).status_code == 403
    local, _, _ = local_workspace(tmp_path)
    with TestClient(local) as client:
        assert client.put(WORKSHOP, json=dict(revision=data.revision, auto_update=True)).status_code == 404


def test_storage_conflicts_and_failures_do_not_leak_or_mutate(workshop: Workshop) -> None:
    w = workshop
    before = w.catalogue()
    with w.app.reserve_save_settings():
        assert w.save(before.revision, item_reference="200").status_code == 409
    with patch("apps._settings.atomic_write_files", side_effect=OSError("private directory")):
        failure = w.save(before.revision, item_reference="200")
        assert failure.status_code == 500 and "private directory" not in failure.text
    assert w.catalogue() == before
    settings = gmod_settings_path(w.app.directory)
    for changed in (settings.read_text() + " ", "{"):
        settings.write_text(changed)
        assert w.save(before.revision, collection_id="100").status_code == 409
        assert settings.read_text() == changed
        assert w.catalogue() == before


def test_portal_checks_origin_and_forwards_only_normalised_ids(workshop: Workshop) -> None:
    service = ModWebService()
    portal = FastAPI()
    portal.include_router(create_mod_router(service))
    path = f"{BASE}/mods/workshop"
    revision = workshop.catalogue().revision
    data = dict(revision=revision, item_reference=LINK + "123&other=ignored")
    with (
        TestClient(portal) as client,
        patch.object(service, "workspace_access", return_value=(USER, NODE)) as access,
        patch.object(service, "_remote_json_async") as remote,
    ):
        assert client.put(path, json=data, headers={"origin": "https://other.test"}).status_code == 403
        assert client.put(path, json=dict(revision=revision, auto_update="1")).status_code == 422
        remote.assert_not_awaited()
        remote.return_value = workshop.client.put(WORKSHOP, json=data).json()
        response = client.put(path, json=data)
        assert response.status_code == 200, response.text
        assert access.await_args is not None and remote.await_args is not None
        assert access.await_args.kwargs["level"] == Power_Level.sudo
        sent = remote.await_args.kwargs
        assert sent["method"] == "PUT" and sent["path"].endswith("/mods/workshop")
        assert sent["scopes"] == (NodeApiScope.MODS_WRITE,)
        assert sent["json_payload"] == dict(revision=revision, item_reference="123")
