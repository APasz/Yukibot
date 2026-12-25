"""Exercise the recipe editor through actual node and same-origin workspace routes."""

import asyncio
import json
import threading
import zipfile
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

import config
import identity
from _security import Power_Level
from apps._app import App
from apps._config import Mod_Config
from apps._recipe_models import ItemRegistryState, RecipeBook, RecipeState
from apps.minecraft import Minecraft, Mod_MC, recipes
from apps.minecraft.item_icons import ItemIcons
from apps.sevendays import SevenDays
from checks.storage_helpers import concurrent_edit, forward_workspace_json, game, minecraft_config, workspace
from checks.workspace_shell_check import BASE, NODE, USER, _workspace_acl
from mod_web_auth import ModWebAuthService
from node_api.app_state import NodeAppEntry
from node_api.service import NodeApiService
from node_auth import NodeApiScope
from web_api.browser import BrowserBodyLimitMiddleware, MAX_BROWSER_JSON_BYTES
from web_api.recipe_routes import create_recipe_router
from web_dash.service import ModWebService

_PATH = "/api/node/apps/example/minecraft/recipes"
_PORTAL = BASE + "/minecraft/recipes"
_KUBEJS = "kubejs-forge-2001.6.5-build.26.jar"
_INGREDIENT = {"kind": "item", "id": "minecraft:flint"}
_TAG = {"kind": "tag", "id": "minecraft:planks"}
_GRAVEL = {"kind": "shapeless", "output": {"item": "minecraft:gravel"}, "ingredients": [{**_INGREDIENT, "count": 3}]}
_STICK = {"kind": "stonecutting", "output": {"item": "minecraft:stick", "count": 3}, "ingredient": _TAG}
_REMOVE = {"kind": "remove", "filter": {"output": {"kind": "tag", "id": "c:iron_ingots"}, "recipe_type": "shaped"}}


@pytest.fixture
def invalidate_pack() -> Mock:
    return Mock()


@pytest.fixture
def minecraft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalidate_pack: Mock) -> Minecraft:
    app = game(Minecraft, tmp_path)
    app.item_icons = ItemIcons(tmp_path)
    monkeypatch.setattr(app, "cfg", minecraft_config(tmp_path), raising=False)
    app.mods = Mock(list_mods=Mock(return_value=[SimpleNamespace(name=name, path=tmp_path / "mods" / name) for name in (
        _KUBEJS, "kubejs-create-1.0.0.jar", "almostunified-1.0.0.jar",
    )]))
    app.invalidate_client_pack_content = invalidate_pack
    monkeypatch.setattr(identity.Name_Cache(), "get_game_alias", Mock(return_value="YukiPlayer"))
    return app


def _state(client: TestClient) -> RecipeState:
    response = client.get(_PATH).raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    assert "item_registry" not in response.json()
    return RecipeState.model_validate_json(response.content)


def _edit(
    client: TestClient, state: RecipeState, action: Literal["add", "replace", "delete"], **fields: object,
) -> RecipeState:
    response = client.post(_PATH, json={"expected_revision": state.revision, "action": action, **fields})
    assert response.is_success, response.text
    return RecipeState.model_validate_json(response.content)


def _seed(app: Minecraft, *entries: Mapping[str, object]) -> Path:
    book = app.directory / ".yukibot/recipes.json"
    book.parent.mkdir(exist_ok=True)
    book.write_text(json.dumps({"schema_version": 1, "mutations": entries}))
    return book


@pytest.mark.parametrize("fallback", [False, True])
def test_startup_syncs_only_changed_scripts(
    minecraft: Minecraft, fallback: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = minecraft.directory
    scripts = root / "kubejs/server_scripts"
    if fallback:
        monkeypatch.setattr("apps.minecraft._KUBEJS_YUKI_LOG_SOURCE_PATH", root / "missing/yuki_log.js")
        monkeypatch.setattr("apps.minecraft._KUBEJS_YUKI_ITEM_REGISTRY_SOURCE_PATH", root / "missing/yuki_item_registry.js")
    with patch.object(App, "post_init", new_callable=AsyncMock), patch.object(
        minecraft.item_icons, "_find", side_effect=AssertionError("unexpected archive scan"),
    ):
        asyncio.run(minecraft.post_init())
    relay = (scripts / "yuki_log.js").read_text()
    assert "[YUKI_MC_EVENT]" in relay and "PlayerEvents.advancement" not in relay
    registry = (scripts / "yuki_item_registry.js").read_text()
    assert "StartupEvents.postInit" not in registry
    assert recipes.REGISTRY_PATH.as_posix() in registry and (root / recipes.REGISTRY_PATH).parent.is_dir()
    assert "block_item_ids" in registry and "BuiltInRegistries.BLOCK.containsKey" in registry
    assert (root / recipes.BOOK_PATH).is_file()
    script = (root / recipes.SCRIPT_PATH).read_text()
    assert "Managed by YukiBot" in script and "ServerEvents.recipes" in script and "KubeJS Create" in script
    before = {path: path.stat() for path in scripts.iterdir()}
    minecraft._sync_kubejs_scripts()
    assert {path: path.stat() for path in scripts.iterdir()} == before


def test_startup_requires_enabled_kubejs(minecraft: Minecraft) -> None:
    minecraft.mods = Mock(list_mods=Mock(return_value=[SimpleNamespace(name="kubejs-immersive-engineering-1.0.0.jar")]))
    minecraft._sync_kubejs_scripts()
    assert not (minecraft.directory / "kubejs").exists()
    assert not (minecraft.directory / recipes.BOOK_PATH).exists()


def test_managed_paths_reject_links_before_writing(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    root = minecraft.directory
    other = root / "other"
    other.mkdir()
    (root / "kubejs").symlink_to(other, target_is_directory=True)
    with workspace(minecraft) as (client, *_):
        edit = {"expected_revision": _state(client).revision, "action": "add", "mutation": _GRAVEL}
        assert client.post(_PATH, json=edit).status_code == 400
        assert not (root / recipes.BOOK_PATH).exists()
        with pytest.raises(ValueError, match="cannot use links"):
            minecraft._sync_kubejs_scripts()
        (root / recipes.DATA_PATH).symlink_to(other, target_is_directory=True)
        assert client.get(_PATH).status_code == 400
        assert client.get(_PATH + "/items").status_code == 400
        assert client.get(_PATH + "/item-icon", params={"item_id": "mod:stone"}).status_code == 400
    assert not any(other.iterdir())
    invalidate_pack.assert_not_called()


def test_cooking_experience_survives_rendering(minecraft: Minecraft) -> None:
    cooking = {**_STICK, "kind": "smelting", "experience": 0.12345678}
    with workspace(minecraft) as (client, *_):
        _edit(client, _state(client), "add", mutation=cooking)
    assert ".xp(0.12345678)" in (minecraft.directory / recipes.SCRIPT_PATH).read_text()


def test_replace_and_delete_reject_stale_positions(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    book = _seed(minecraft, _REMOVE, _GRAVEL, _STICK)
    with workspace(minecraft) as (client, *_):
        opened = _state(client)
        latest = _edit(client, opened, "delete", index=0)
        script = minecraft.directory / "kubejs/server_scripts/yuki_recipes.js"
        before = book.read_bytes(), script.read_bytes()
        for edit in (
            {"action": "delete", "index": 1},
            {"action": "replace", "index": 1, "mutation": _REMOVE},
            {"action": "add", "mutation": _STICK},
        ):
            response = client.post(_PATH, json={"expected_revision": opened.revision, **edit})
            assert response.status_code == 412
            assert _state(client) == latest
            assert (book.read_bytes(), script.read_bytes()) == before
        assert latest.book.mutations == opened.book.mutations[1:]
        invalidate_pack.assert_called_once()


def test_two_editors_cannot_commit_the_same_revision(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    with workspace(minecraft) as (client, *_), ThreadPoolExecutor(max_workers=2) as pool:
        initial = _state(client)
        edit = {"action": "add", "expected_revision": initial.revision, "mutation": _GRAVEL}
        pending = [pool.submit(client.post, _PATH, json=edit) for _ in range(2)]
        assert sorted(task.result(timeout=5).status_code for task in pending) == [200, 412]
        assert len(_state(client).book.mutations) == 1
        invalidate_pack.assert_called_once()


def test_managed_ids_remain_stable_and_ignore_client_ids(minecraft: Minecraft) -> None:
    with workspace(minecraft) as (client, _, _, access):
        empty = _state(client)
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        assert empty.can_edit and empty.can_delete and empty.book.mutations == ()
        assert empty.addons == ("KubeJS Create",) and empty.unification_mode == "expected_present"
        assert not (minecraft.directory / recipes.BOOK_PATH).exists()
        first = _edit(client, empty, "add", mutation={**_GRAVEL, "id": "client:ignored"})
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.APP_MANAGE,)
        second = _edit(client, first, "add", mutation=_GRAVEL)
        third = _edit(client, second, "add", mutation=_REMOVE)
        ids = (
            "yukibot:yukiplayer/minecraft/gravel", "yukibot:yukiplayer/minecraft/gravel_2",
            "yukibot:yukiplayer/remove/output/tag/c/iron_ingots",
        )
        assert tuple(entry.id for entry in third.book.mutations) == ids
        with patch.object(identity.Name_Cache(), "get_game_alias", return_value="OtherUser"):
            updated = _edit(client, third, "replace", index=0, mutation={**_STICK, "id": "client:ignored"})
            removal = _edit(client, updated, "replace", index=2, mutation={"kind": "remove", "filter": {"id": "mod:old"}})
        assert tuple(entry.id for entry in removal.book.mutations) == ids
        assert _state(client) == removal
        saved = minecraft.directory / recipes.BOOK_PATH
        assert RecipeBook.model_validate_json(saved.read_bytes()) == removal.book
        script = (minecraft.directory / recipes.SCRIPT_PATH).read_text()
        assert f'event.stonecutting("3x minecraft:stick", "#minecraft:planks").id("{ids[0]}")' in script
        assert 'event.remove({"id": "mod:old"})' in script
        assert "client:ignored" not in script
        minecraft._sync_kubejs_scripts()
        before = saved.stat()
        assert _edit(client, removal, "replace", index=0, mutation=_STICK) == removal
        assert saved.stat() == before


def test_repeated_save_repairs_only_the_generated_script(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    with workspace(minecraft) as (client, *_):
        saved = _edit(client, _state(client), "add", mutation=_GRAVEL)
        book = minecraft.directory / recipes.BOOK_PATH
        script = minecraft.directory / recipes.SCRIPT_PATH
        original = script.read_bytes()
        before = book.stat()
        for damage in (None, b"out of date"):
            if damage is None:
                script.unlink()
            else:
                script.write_bytes(damage)
            invalidate_pack.reset_mock()
            assert _edit(client, saved, "replace", index=0, mutation=_GRAVEL) == saved
            assert script.read_bytes() == original
            assert book.stat() == before
            invalidate_pack.assert_called_once()
        invalidate_pack.reset_mock()
        unchanged = script.stat()
        assert _edit(client, saved, "replace", index=0, mutation=_GRAVEL) == saved
        assert script.stat() == unchanged
        invalidate_pack.assert_not_called()


def test_assigning_a_removal_id_does_not_republish_identical_script(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    _seed(minecraft, _REMOVE)
    minecraft._sync_kubejs_scripts()
    script = minecraft.directory / recipes.SCRIPT_PATH
    before = script.stat()
    with workspace(minecraft) as (client, *_):
        original = _state(client)
        saved = _edit(client, original, "replace", index=0, mutation=_REMOVE)
        assert saved.revision != original.revision
        assert saved.book.mutations[0].id and _state(client) == saved
        assert script.stat() == before
        invalidate_pack.assert_not_called()


def test_legacy_book_and_script_round_trip(minecraft: Minecraft) -> None:
    path = _seed(
        minecraft, _REMOVE, {**_GRAVEL, "id": "kubejs:flint_to_gravel"},
        {"kind": "shaped", "output": {"item": "minecraft:blast_furnace"}, "pattern": ["III", "IFI", "SSS"],
         "key": {"I": {"kind": "item", "id": "minecraft:iron_ingot"}, "F": {"kind": "item", "id": "minecraft:furnace"},
                 "S": {"kind": "item", "id": "minecraft:smooth_stone"}}},
        *({"kind": kind, "ingredient": {"kind": "item", "id": "minecraft:cobblestone"},
           "output": {"item": "minecraft:stone", "count": 2}, "experience": 0.1, "cooking_time_ticks": 100}
          for kind in ("smelting", "blasting", "smoking", "campfire_cooking")),
        _STICK, {"kind": "remove", "filter": {"input": _TAG, "recipe_type": "create:mixing", "mod": "example"}},
    )
    original = path.read_bytes()
    minecraft._sync_kubejs_scripts()
    assert path.read_bytes() == original
    script = (minecraft.directory / recipes.SCRIPT_PATH).read_text()
    assert 'event.remove({"output": "#c:iron_ingots", "type": "minecraft:crafting_shaped"})' in script
    assert 'event.shapeless("minecraft:gravel", ["3x minecraft:flint"]).id("kubejs:flint_to_gravel")' in script
    assert (
        'event.shaped("minecraft:blast_furnace", ["III", "IFI", "SSS"], '
        '{"F": "minecraft:furnace", "I": "minecraft:iron_ingot", "S": "minecraft:smooth_stone"})'
    ) in script
    for method in ("smelting", "blasting", "smoking", "campfireCooking"):
        assert f'event.{method}("2x minecraft:stone", "minecraft:cobblestone").xp(0.1).cookingTime(100)' in script
    assert 'event.stonecutting("3x minecraft:stick", "#minecraft:planks")' in script
    assert 'event.remove({"input": "#minecraft:planks", "mod": "example", "type": "create:mixing"})' in script
    legacy = minecraft.directory / "yukibot/recipes.json"
    legacy.parent.mkdir()
    path.rename(legacy)
    with workspace(minecraft, max_bytes=4096) as (client, *_):
        old = _state(client)
        edited = _edit(client, old, "replace", index=0, mutation=_REMOVE)
        assert edited.book.mutations[0].id == "yukibot:yukiplayer/remove/output/tag/c/iron_ingots"
        assert edited.book.mutations[1:] == old.book.mutations[1:]
        assert _state(client) == edited
        assert legacy.read_bytes() == original and path.exists()


def test_edit_requires_sudo_and_linked_username_but_delete_only_requires_sudo(minecraft: Minecraft) -> None:
    _seed(minecraft, _GRAVEL)
    with workspace(minecraft) as (client, _, acl, _):
        acl.level_of.return_value = Power_Level.visitor
        visitor = _state(client)
        assert not visitor.can_edit and not visitor.can_delete
        delete = {"action": "delete", "index": 0, "expected_revision": visitor.revision}
        assert client.post(_PATH, json=delete).status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        for alias in (None, "Bad/Name"):
            with patch.object(identity.Name_Cache(), "get_game_alias", return_value=alias):
                state = _state(client)
                assert state.can_delete and not state.can_edit
                for edit in ({"action": "add"}, {"action": "replace", "index": 0}):
                    res = client.post(_PATH, json={**edit, "mutation": _GRAVEL, "expected_revision": state.revision})
                    assert res.status_code == 400 and "Link" in res.text
        with patch.object(identity.Name_Cache(), "get_game_alias", return_value=None):
            assert not _edit(client, state, "delete", index=0).book.mutations


def test_invalid_edits_never_publish(minecraft: Minecraft) -> None:
    with workspace(minecraft) as (client, *_):
        initial = _state(client)
        add = {"action": "add", "expected_revision": initial.revision}
        for payload in (
            add, {"action": "add", "mutation": _GRAVEL},
            {**add, "mutation": _GRAVEL, "index": 0},
            {**add, "action": "replace", "index": False, "mutation": _GRAVEL},
            {**add, "action": "delete", "index": -1}, {**add, "action": "delete", "index": 0, "mutation": _GRAVEL},
            *({**add, "mutation": mutation} for mutation in (
                {**_STICK, "kind": "unknown"}, {**_STICK, "output": _TAG}, {**_STICK, "ingredient": {**_TAG, "count": 2}},
                {**_STICK, "output": {"item": "minecraft:stick", "count": True}},
                {**_STICK, "kind": "blasting", "experience": -1}, {**_STICK, "kind": "smelting", "cooking_time_ticks": 1.5},
                {**_GRAVEL, "ingredients": []}, {**_GRAVEL, "ingredients": [{**_TAG, "count": 10}]},
                {**_REMOVE, "filter": {}}, {**_REMOVE, "filter": {"recipe_type": "crafting_shaped"}},
                {**_REMOVE, "filter": {"input": {**_TAG, "count": 2}}},
                {"kind": "shaped", "pattern": ["AB"], "key": {"A": _TAG}, "output": {"item": "minecraft:stone"}},
            )),
        ):
            assert client.post(_PATH, json=payload).status_code == 422, payload
        assert client.post(_PATH, json={**add, "action": "delete", "index": 0}).status_code == 400
        assert _state(client) == initial
        assert not (minecraft.directory / recipes.BOOK_PATH).exists()
        assert not (minecraft.directory / recipes.SCRIPT_PATH).exists()


def test_registry_is_independent_and_preserves_missing_classification(minecraft: Minecraft) -> None:
    path = minecraft.directory / ".yukibot/registries/items.json"
    path.parent.mkdir(parents=True)
    url = _PATH + "/items"
    with workspace(minecraft) as (client, _, _, access):
        assert client.get(url).raise_for_status().json()["snapshot"] is None
        path.write_text("{broken")
        with patch.object(recipes, "read_registry", side_effect=AssertionError("unexpected registry read")):
            state = _edit(client, _state(client), "add", mutation=_STICK)
        assert client.get(url).status_code == 400
        registry = {"schema_version": 1, "generated_at_epoch_ms": 123, "item_ids": ["MOD:Z", "mod:a", "mod:z"]}
        path.write_text(json.dumps(registry))
        legacy = ItemRegistryState.model_validate_json(client.get(url).raise_for_status().content)
        assert legacy.snapshot and legacy.snapshot.item_ids == ("mod:a", "mod:z") and legacy.snapshot.block_item_ids is None
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        path.write_text(json.dumps({**registry, "block_item_ids": ["mod:missing"]}))
        assert client.get(url).status_code == 400
        path.write_text(json.dumps({**registry, "block_item_ids": ["mod:z"]}))
        assert _state(client) == state
        book = minecraft.directory / recipes.BOOK_PATH
        book.write_text("{broken")
        assert client.get(_PATH).status_code == 400
        assert client.get(url).raise_for_status().json()["snapshot"]["block_item_ids"] == ["mod:z"]
        assert client.post(_PATH, json={"action": "delete", "expected_revision": state.revision, "index": 0}).status_code == 412
        assert book.read_text() == "{broken"


def test_icon_cache_follows_active_texture_sources(tmp_path: Path) -> None:
    icons = ItemIcons(tmp_path)
    jar = tmp_path / "mods/create.jar"
    jar.parent.mkdir()
    asset = "assets/create/textures/item/andesite_alloy.png"
    target = tmp_path / ".yukibot/assets/item_icons/create/andesite_alloy.png"
    item = "create:andesite_alloy"
    for content in (b"original", b"updated"):
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr(asset, content)
        assert icons.read(item, [jar]) == target.read_bytes() == content
    override = tmp_path / "kubejs" / asset
    override.parent.mkdir(parents=True)
    for content in (b"override", b"modified"):
        override.write_bytes(content)
        assert icons.read(item, [jar]) == target.read_bytes() == content
    override.unlink()
    assert icons.read(item, [jar]) == target.read_bytes() == b"updated"
    assert icons.read(item, []) is None
    with pytest.raises(ValueError, match="invalid resource path"):
        icons.read("minecraft:../../private/avatar", [])


def test_missing_icons_share_one_archive_scan_across_concurrent_requests(tmp_path: Path) -> None:
    jar = tmp_path / "example.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("assets/example/textures/item/widget.png", b"widget")
    icons = ItemIcons(tmp_path)
    barrier = threading.Barrier(8)

    def lookup(index: int) -> bytes | None:
        barrier.wait(timeout=5)
        return icons.read(f"example:missing_{index}", [])

    with patch.object(zipfile, "ZipFile", wraps=zipfile.ZipFile) as opened, ThreadPoolExecutor(max_workers=8) as pool:
        assert all(path is None for path in pool.map(lookup, range(8)))
        opened.assert_called_once_with(jar)


def test_texture_precedence_and_archive_replacement(tmp_path: Path) -> None:
    packs = tmp_path / "resourcepacks"
    packs.mkdir()
    pack = packs / "pack.zip"
    jar = tmp_path / "mod.jar"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("assets/mod/textures/item/ore.png", b"item")
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("assets/mod/textures/blocks/ore.png", b"block")
    icons = ItemIcons(tmp_path)
    assert icons.read("mod:ore", [jar]) == b"block"
    assert icons.read("mod:other", [jar]) is None
    replacement = tmp_path / "replacement"
    with zipfile.ZipFile(replacement, "w") as archive:
        archive.writestr("assets/mod/textures/item/other.png", b"new")
    replacement.replace(jar)
    assert icons.read("mod:other", [jar]) == b"new"
    assert icons.read("mod:ore", [jar]) == b"item"


def test_icons_and_enabled_kubejs_gate(minecraft: Minecraft) -> None:
    icon = minecraft.directory / "kubejs/assets/mod/textures/item/test.png"
    icon.parent.mkdir(parents=True)
    icon.write_bytes(b"icon bytes")
    path = _PATH + "/item-icon"
    with workspace(minecraft) as (client, _, _, access):
        response = client.get(path, params={"item_id": "mod:test"}).raise_for_status()
        assert response.content == b"icon bytes" and response.headers["content-type"] == "image/png"
        assert "max-age" in response.headers["cache-control"]
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        placeholder = client.get(path, params={"item_id": "mod:unavailable"}).raise_for_status()
        assert placeholder.headers["content-type"] == "image/svg+xml" and ">UN</text>" in placeholder.text
        for invalid in ("minecraft:../stone", "..:stone", "unknown", "mod:/stone"):
            assert client.get(path, params={"item_id": invalid}).status_code == 422
        edit = {"expected_revision": _state(client).revision, "action": "add", "mutation": _GRAVEL}
        minecraft.mods = Mock(list_mods=Mock(return_value=[SimpleNamespace(name="kubejs-create-1.0.jar")]))
        assert client.get(_PATH).status_code == 404
        assert client.post(_PATH, json=edit).status_code == 404
        assert client.get(_PATH + "/items").status_code == 404
        assert client.get(path, params={"item_id": "mod:test"}).status_code == 404
        assert not (minecraft.directory / recipes.BOOK_PATH).exists()


def test_properties_advertise_only_enabled_kubejs(tmp_path: Path) -> None:
    (tmp_path / "server.properties").write_text("level-name=world\n")
    cfg = minecraft_config(tmp_path)
    mods = tmp_path / "mods"
    mods.mkdir()
    cfg.mods_dir = mods
    with patch.object(config, "DIR_LOG", tmp_path / "logs"):
        app = Minecraft(Mock(), Mock(), cfg)
    assert app.mods is not None
    node = NodeApiService()
    assert not node.build_property_entry(app).supports_minecraft_recipes
    for enabled in (True, False):
        app.mods.index[_KUBEJS] = Mod_MC(Mod_Config(name=_KUBEJS, directory=mods, enabled=enabled))
        entry = NodeAppEntry.from_mapping(node.build_property_entry(app).to_mapping())
        assert entry.supports_minecraft_recipes is enabled
    with workspace(game(SevenDays, tmp_path)) as (client, *_):
        assert client.get(_PATH).status_code == 404


def test_publication_guards_during_staging_and_rolls_back(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    path = _seed(minecraft, _GRAVEL)
    script = minecraft.directory / recipes.SCRIPT_PATH
    minecraft._sync_kubejs_scripts()
    before = path.read_bytes(), script.read_bytes()
    replace = Path.replace

    def fail_script(staged: Path, target: Path) -> Path:
        if target == script:
            raise OSError("Simulated script failure")
        return replace(staged, target)

    with workspace(minecraft) as (client, manager, *_):
        edit = {"expected_revision": _state(client).revision, "action": "add", "mutation": _STICK}
        with manager.instance_maintenance(minecraft):
            assert client.post(_PATH, json=edit).status_code == 409
        with patch.object(Path, "replace", fail_script):
            assert client.post(_PATH, json=edit).status_code == 500
        assert (path.read_bytes(), script.read_bytes()) == before
        assert not list(minecraft.directory.rglob(".yukibot-*.tmp"))
        with concurrent_edit(path, b'{"schema_version":1,"mutations":[]}'):
            assert client.post(_PATH, json=edit).status_code == 412
        assert script.read_bytes() == before[1]
        invalidate_pack.assert_not_called()


def test_pack_tracking_failure_reports_saved_state(minecraft: Minecraft, invalidate_pack: Mock) -> None:
    invalidate_pack.side_effect = OSError("Cannot persist")
    with workspace(minecraft) as (client, *_):
        saved = _edit(client, _state(client), "add", mutation=_STICK)
        assert saved.warning and saved.book == _state(client).book
        minecraft.cfg.client_pack_excluded_kubejs_scripts = ("server_scripts/yuki_recipes.js",)
        assert _edit(client, saved, "delete", index=0).warning is None
        invalidate_pack.assert_called_once()


def test_workspace_forwards_typed_edits_and_checks_both_permissions(minecraft: Minecraft) -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.include_router(create_recipe_router(service))
    with (
        workspace(minecraft) as (node, _, node_acl, access),
        TestClient(api) as browser,
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=None) as viewer,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", new_callable=AsyncMock) as send,
        patch.object(service, "_remote_stream_response_async", new_callable=AsyncMock) as stream,
    ):
        send.side_effect = forward_workspace_json(node, access)
        assert browser.get(_PORTAL).status_code == 401
        viewer.return_value = USER
        visitor = browser.get(_PORTAL).raise_for_status().json()
        assert not visitor["can_edit"] and not visitor["can_delete"]
        assert browser.get(_PORTAL + "/items").raise_for_status().json()["snapshot"] is None
        stream.return_value = Response(b"png", media_type="image/png", headers={"Cache-Control": "private, max-age=300"})
        icon = browser.get(_PORTAL + "/item-icon", params={"item_id": "mod:stone"}).raise_for_status()
        assert icon.content == b"png" and "max-age" in icon.headers["cache-control"]
        assert stream.await_args is not None
        assert stream.await_args.kwargs["query"] == {"item_id": "mod:stone"}
        assert stream.await_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        edit = {"action": "add", "expected_revision": visitor["revision"], "mutation": _GRAVEL}
        send.reset_mock()
        assert browser.post(_PORTAL, json=edit).status_code == 403
        acl._roles[USER.discord_id] = Power_Level.sudo
        assert browser.post(_PORTAL, json=edit, headers={"origin": "https://other.invalid"}).status_code == 403
        assert browser.post(_PORTAL, content=b"x" * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413
        assert browser.post(_PORTAL, json={**edit, "index": 1}).status_code == 422
        send.assert_not_awaited()
        node_acl.level_of.return_value = Power_Level.visitor
        assert browser.post(_PORTAL, json=edit).status_code == 403
        node_acl.level_of.return_value = Power_Level.sudo
        saved = browser.post(_PORTAL, json=edit).raise_for_status()
        assert saved.headers["cache-control"] == "no-store"
        assert saved.json() == browser.get(_PORTAL).raise_for_status().json()
        assert browser.post(_PORTAL, json=edit).status_code == 412
        send.side_effect = None
        send.return_value = {**saved.json(), "app_name": "other"}
        assert browser.get(_PORTAL).status_code == 502
