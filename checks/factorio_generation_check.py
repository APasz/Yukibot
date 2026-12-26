"""Generation through real node routes, the Configs store and the same-origin Portal."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _security import Power_Level
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._generation_models import GenerationPreview, GenerationState
from apps.factorio import Factorio, FactorioMapExchangeData, Matchers, Mod_Factorio
from apps.minecraft import Minecraft
from checks.storage_helpers import concurrent_edit, forward_workspace_json, game, workspace
from checks.workspace_shell_check import BASE, NODE, USER, _workspace_acl
from mod_web_auth import ModWebAuthService
from node_auth import NodeApiScope
from web_api.browser import BrowserBodyLimitMiddleware, MAX_BROWSER_JSON_BYTES
from web_api.generation_routes import create_generation_router
from web_dash.service import ModWebService

_PATH = "/api/node/apps/example/factorio/generation"
_PORTAL = BASE + "/factorio/generation"
_EXCHANGE = ">>>eA==<<<"


@pytest.fixture
def factorio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Factorio:
    app = game(Factorio, tmp_path)
    app._bridge_map_snapshot = None
    app._bridge_commands = None
    app._map_exchange_lock = asyncio.Lock()
    monkeypatch.setattr(app, "cfg", Mock(version=None, rcon_requires_online_players=None), raising=False)
    app.mods = None
    data = tmp_path / "data"
    data.mkdir()
    (data / "map-gen-settings.json").write_text(json.dumps({
        "seed": 42, "height": 0, "starting_area": "very-big",
        "property_expression_names": {
            "elevation": "custom", "control:moisture:frequency": "0.5", "control:aux:frequency": "mod-noise",
        },
        "autoplace_controls": {
            "mod-ore": {"size": "normal", "custom": [True, None, 2**60 + 1]},
            "gleba_water": {"size": 0, "frequency": 0, "custom": 3},
        },
    }))
    (data / "map-settings.json").write_text(json.dumps({
        "pollution": {"enabled": True, "mod": {"radius": 4}},
        "enemy_expansion": {"min_expansion_cooldown": 1440},
    }))
    return app


def _state(client: TestClient) -> GenerationState:
    return GenerationState.model_validate_json(client.get(_PATH).raise_for_status().content)


def _selection(client: TestClient) -> dict[str, object]:
    revision = _state(client).revision
    assert revision is not None
    return {"revision": revision.model_dump()}


def _files(app: Factorio) -> tuple[Path, Path]:
    data = app.directory / "data"
    return data / "map-gen-settings.json", data / "map-settings.json"


def test_sparse_edits_preserve_mod_data_and_convert_display_units(factorio: Factorio) -> None:
    generation, world = _files(factorio)
    with workspace(factorio) as (client, _, _, access):
        initial = _state(client)
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_READ,)
        assert initial.form and initial.revision
        form = initial.form
        assert form.elevation == "custom" and "custom" in form.elevation_choices
        assert form.numbers["starting_area"].value == 2
        assert form.numbers["property_expression_names.control:aux:frequency"].expression == "mod-noise"
        assert form.controls["mod-ore"].configured and not form.controls["water"].configured
        assert form.numbers["property_expression_names.control:moisture:frequency"].value == 2
        assert form.numbers["enemy_expansion.min_expansion_cooldown"].value == 0.4
        assert form.controls["mod-ore"].values["size"] == 1
        assert not form.controls["gleba_water"].enabled and "gleba_cliff" not in form.controls
        response = client.post(_PATH, json={
            "revision": initial.revision.model_dump(),
            "numbers": {
                "seed": 2**32 - 1, "height": 2_000_000, "enemy_expansion.min_expansion_cooldown": 0.5,
                "property_expression_names.control:moisture:frequency": 4, "property_expression_names.control:aux:bias": -0.25,
            },
            "toggles": {"pollution.enabled": False},
            "controls": {"mod-ore": {"values": {"size": 3}}, "gleba_water": {"enabled": True}},
        }).raise_for_status()
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_WRITE,)
        assert response.headers["cache-control"] == "no-store"
        updated = GenerationState.model_validate_json(response.content)
        assert updated == _state(client) and updated.revision != initial.revision
        assert updated.form and updated.form.controls["gleba_water"].enabled
        assert updated.form.numbers["enemy_expansion.min_expansion_cooldown"].value == 0.5
        assert json.loads(world.read_bytes()) == {
            "pollution": {"enabled": False, "mod": {"radius": 4}},
            "enemy_expansion": {"min_expansion_cooldown": 1800},
        }
        stored = json.loads(generation.read_bytes())
        assert stored["seed"] == 2**32 - 1 and stored["height"] == 2_000_000
        assert stored["starting_area"] == "very-big"
        assert stored["property_expression_names"] == {
            "elevation": "custom", "control:moisture:frequency": "0.25",
            "control:aux:frequency": "mod-noise", "control:aux:bias": "-0.25",
        }
        assert stored["autoplace_controls"] == {
            "mod-ore": {"size": 3, "custom": [True, None, 2**60 + 1]}, "gleba_water": {"custom": 3},
        }
        untouched = world.stat()
        client.post(_PATH, json={
            **_selection(client), "numbers": {"seed": None}, "elevation": "",
            "controls": {"mod-ore": {"values": {"size": None}}, "gleba_water": {"enabled": False}},
        }).raise_for_status()
        assert world.stat() == untouched
        stored = json.loads(generation.read_bytes())
        assert "seed" not in stored and "elevation" not in stored["property_expression_names"]
        assert stored["autoplace_controls"]["mod-ore"] == {"custom": [True, None, 2**60 + 1]}
        assert stored["autoplace_controls"]["gleba_water"] == {"size": 0, "custom": 3}


def test_unchanged_edits_preserve_text_and_revision(factorio: Factorio) -> None:
    paths = _files(factorio)
    original = [path.read_bytes() for path in paths]
    with workspace(factorio) as (client, *_):
        selection = _selection(client)
        result = client.post(_PATH, json={
            **selection,
            "numbers": {"seed": 42, "width": None, "enemy_expansion.min_expansion_cooldown": 0.4},
            "toggles": {"pollution.enabled": True}, "elevation": "custom",
            "controls": {"water": {"enabled": True}, "mod-ore": {"values": {"frequency": None}}},
        }).raise_for_status().json()
        assert result["revision"] == selection["revision"]
        assert [path.read_bytes() for path in paths] == original


def test_legacy_disabled_control_stays_disabled_when_editing_richness(factorio: Factorio) -> None:
    generation, _ = _files(factorio)
    generation.write_text('{"autoplace_controls":{"coal":{"frequency":0},"stone":{"frequency":0,"size":2}}}')
    with workspace(factorio) as (client, *_):
        result = client.post(_PATH, json={
            **_selection(client), "controls": {"coal": {"values": {"richness": 4}}, "stone": {"enabled": True}},
        }).raise_for_status().json()
        assert not result["form"]["controls"]["coal"]["enabled"]
        assert json.loads(generation.read_bytes())["autoplace_controls"] == {
            "coal": {"size": 0, "richness": 4}, "stone": {"size": 2},
        }


def test_control_switches_preserve_tuning_and_avoid_zero_frequency(factorio: Factorio) -> None:
    generation, _ = _files(factorio)
    generation.write_text(json.dumps({"autoplace_controls": {
        "coal": {"frequency": "low", "size": 2, "richness": 3},
        "nauvis_cliff": {"richness": 1, "frequency": 0},
    }}))
    controls = ("coal", "water", "nauvis_cliff")
    with workspace(factorio) as (client, *_):
        for enabled in (False, True):
            result = client.post(_PATH, json={
                **_selection(client), "controls": {key: {"enabled": enabled} for key in controls},
            }).raise_for_status().json()
            for key in controls:
                assert result["form"]["controls"][key]["enabled"] == enabled
            raw = json.loads(generation.read_bytes())["autoplace_controls"]
            assert raw["coal"]["frequency"] == "low" and raw["coal"]["richness"] == 3
            assert raw["nauvis_cliff"]["richness"] == 1
            for key in controls:
                assert raw.get(key, {}).get("frequency") != 0
                assert raw.get(key, {}).get("size") == (None if enabled else 0)


def test_repair_is_explicit_and_uses_installed_world_defaults(factorio: Factorio) -> None:
    generation, world = _files(factorio)
    example = world.with_name("map-settings.example.json")
    example.write_text(json.dumps({
        "pollution": {"enabled": False, "_comment_1": "Ignore", "diffusion_ratio": 0.02},
        "enemy_expansion": {"enabled": False, "min_expansion_cooldown": 36_000, "evolution_group_size_factor": 8.0},
        "path_finder": {"overload_levels": [0, 100, 500], "_comment": "Ignore"},
    }))
    before = world.read_text()
    expected = {
        "pollution": {"enabled": True, "mod": {"radius": 4}, "diffusion_ratio": 0.02},
        "enemy_expansion": {"enabled": False, "min_expansion_cooldown": 1440, "evolution_group_size_factor": 8.0},
        "path_finder": {"overload_levels": [0, 100, 500]},
    }
    untouched = generation.stat()
    with workspace(factorio) as (client, *_), patch("node_api.generation_routes.audit_log") as audit:
        state = _state(client)
        assert state.form and state.revision and state.revision.map_settings_example
        assert state.form.missing_world_settings == (
            "pollution.diffusion_ratio", "enemy_expansion.enabled", "enemy_expansion.evolution_group_size_factor",
            "path_finder.overload_levels",
        )
        assert state.form.toggles["pollution.enabled"].value is True
        assert state.form.toggles["enemy_expansion.enabled"].value is False
        assert state.form.numbers["enemy_expansion.min_expansion_cooldown"].default == 10
        assert state.form.numbers["enemy_expansion.evolution_group_size_factor"].default == 8
        assert state.form.numbers["pollution.diffusion_ratio"].reset == "installed"
        assert state.form.numbers["pollution.ageing"].reset == "installed"
        assert state.form.numbers["seed"].reset == "remove"
        selection = _selection(client)
        preview = client.post(_PATH + "/repair", json=selection).raise_for_status().json()
        assert preview["source"] == "repair" and preview["app_name"] == factorio.name
        assert before == world.read_text() == preview["before"]["map_settings"]
        assert json.loads(preview["after"]["map_settings"]) == expected
        assert generation.read_text() == preview["before"]["map_gen_settings"] == preview["after"]["map_gen_settings"]
        audit.assert_not_called()
        applied = client.post(_PATH + "/apply", json={**selection, "preview_id": preview["preview_id"]}).raise_for_status()
        assert applied.json()["form"]["missing_world_settings"] == []
        assert audit.call_args.args[0] == "factorio.generation_repaired"
        assert world.read_text() == preview["after"]["map_settings"]
        assert client.post(_PATH + "/repair", json=_selection(client)).status_code == 400
        client.post(_PATH, json={**_selection(client), "numbers": {
            "enemy_expansion.min_expansion_cooldown": None, "pollution.min_pollution_to_damage_trees": 2.5,
        }}).raise_for_status()
        saved = json.loads(world.read_bytes())
        assert saved["enemy_expansion"]["min_expansion_cooldown"] == 36_000
        assert saved["pollution"]["min_pollution_to_damage_trees"] == 2.5
        assert generation.stat() == untouched


def test_reset_and_repair_require_current_example_and_original_instance(factorio: Factorio) -> None:
    _, world = _files(factorio)
    before = world.read_bytes()
    example = world.with_name("map-settings.example.json")
    reset = {"numbers": {"pollution.ageing": None}}
    with workspace(factorio) as (client, manager, *_):
        selection = _selection(client)
        assert client.post(_PATH, json={**selection, **reset}).status_code == 400
        assert client.post(_PATH + "/repair", json=selection).status_code == 400
        example.write_text('{"pollution":{"ageing":1}}')
        assert client.post(_PATH, json={**selection, **reset}).status_code == 412
        selection = _selection(client)
        preview = client.post(_PATH + "/repair", json=selection).raise_for_status().json()
        apply = {**selection, "preview_id": preview["preview_id"]}
        manager.apps[factorio.name] = game(Factorio, factorio.directory)
        assert client.post(_PATH + "/apply", json=apply).status_code == 410
        manager.apps[factorio.name] = factorio
        example.write_text('{"pollution":{"ageing":2}}')
        assert client.post(_PATH + "/apply", json=apply).status_code == 412
        with concurrent_edit(example, b'{"pollution":{"ageing":3}}'):
            assert client.post(_PATH, json={**_selection(client), **reset}).status_code == 412
        assert world.read_bytes() == before


def test_space_age_controls_follow_the_installation_and_config(factorio: Factorio) -> None:
    (factorio.directory / "data" / "space-age").mkdir()
    mods = factorio.directory / "mods" / "mod-list.json"
    mods.parent.mkdir()
    with workspace(factorio) as (client, *_):
        state = _state(client)
        assert state.space_age_enabled and state.form
        assert state.form.control_labels["cliffs"]["size"] == "Continuity"
        assert state.form.control_ranges["frequency"].minimum > 0
        assert state.form.control_ranges["size"].minimum == 0
        controls = state.form.controls
        assert controls["vulcanus_volcanism"].planet == "Vulcanus"
        assert controls["gleba_enemy_base"].category == "enemy"
        assert controls["fulgora_cliff"].values == {"frequency": None, "size": None}
        assert controls["lithium_brine"].planet == "Aquilo"
        mods.write_text('{"mods":[{"name":"space-age","enabled":false}]}')
        state = _state(client)
        assert not state.space_age_enabled and state.form
        assert "gleba_water" in state.form.controls and "gleba_enemy_base" not in state.form.controls


def test_invalid_edits_never_publish_a_partial_pair(factorio: Factorio) -> None:
    paths = _files(factorio)
    original = [path.read_bytes() for path in paths]
    with workspace(factorio) as (client, *_):
        selection = _selection(client)
        for edit in (
            {}, {"map_gen_settings": {"seed": 4}, "map_settings": {}},
            {"numbers": {"seed": -1}}, {"numbers": {"seed": 2**32}}, {"numbers": {"seed": True}},
            {"numbers": {"width": 2_000_001}}, {"numbers": {"seed": "42"}}, {"numbers": {"height": 1.5}},
            {"numbers": {"property_expression_names.control:aux:frequency": 0}},
            {"numbers": {"difficulty_settings.technology_price_multiplier": 0}},
            {"controls": {"water": {"values": {"frequency": 0}}}},
            {"controls": {"water": {"values": {"frequency": 1e-100}}}},
            {"controls": {"coal": {"values": {"richness": 1e60}}}},
            {"numbers": {"seed": 7, "enemy_expansion.min_expansion_cooldown": 0.0001}},
            {"toggles": {"pollution.enabled": 1}}, {"toggles": {"seed": False}}, {"elevation": "unknown"},
            {"numbers": {"pollution.mod": 4}}, {"controls": {"unknown": {"enabled": False}}},
            {"controls": {"water": {"values": {"richness": 1}}}},
            {"controls": {"iron-ore": {"values": {"size": -1}}}},
            {"controls": {"iron-ore": {"values": {"size": False}}}},
            {"controls": {"iron-ore": {"enabled": True, "values": {"size": 0}}}},
            {"controls": {"iron-ore": {"enabled": False, "values": {"size": 3}}}},
        ):
            response = client.post(_PATH, json={**selection, **edit})
            assert response.status_code in (400, 422), edit
            assert [path.read_bytes() for path in paths] == original
        with factorio.reserve_save_settings():
            assert client.post(_PATH, json={**selection, "numbers": {"seed": 3}}).status_code == 409


def test_unchanged_partner_is_still_checked_at_publication(factorio: Factorio) -> None:
    generation, world = _files(factorio)
    original = generation.read_bytes()
    with workspace(factorio) as (client, *_):
        edit = {**_selection(client), "numbers": {"seed": 3}}
        with concurrent_edit(world, b'{"other":1}'):
            assert client.post(_PATH, json=edit).status_code == 412
        assert generation.read_bytes() == original


def test_edit_can_preserve_a_compact_mod_document_near_the_size_limit(factorio: Factorio) -> None:
    generation, _ = _files(factorio)
    mod = {"notes": "雪" * ((MAX_CONFIG_FILE_BYTES - 128) // 3), "items": list(range(20))}
    generation.write_text(json.dumps({"mod": mod}, ensure_ascii=False, separators=(",", ":")))
    with workspace(factorio) as (client, *_):
        client.post(_PATH, json={**_selection(client), "numbers": {"seed": 5}}).raise_for_status()
    assert generation.stat().st_size <= MAX_CONFIG_FILE_BYTES
    assert json.loads(generation.read_bytes()) == {"seed": 5, "mod": mod}


def _parser(app: Factorio) -> AsyncMock:
    parser = AsyncMock(return_value=FactorioMapExchangeData({"seed": 7}, {"future": [1, None]}))
    app.import_map_exchange_string = parser
    return parser


@pytest.mark.parametrize("running", [False, True])
def test_previews_are_read_only_and_apply_exact_reviewed_text(factorio: Factorio, running: bool) -> None:
    generation, world = _files(factorio)
    before = generation.read_text(), world.read_text()
    parser = _parser(factorio)
    snapshot = AsyncMock(return_value=_EXCHANGE)
    factorio.running_map_exchange_string = snapshot
    with (
        workspace(factorio) as (client, _, acl, access),
        patch("node_api.generation_routes.audit_log") as audit,
        patch("node_api.service.NodeApiService._invalidate_state_caches") as invalidate,
    ):
        selection = _selection(client)
        path = "/running-world" if running else "/map-exchange-string"
        source = {} if running else {"map_exchange_string": ">>>eA==\n<<<"}
        result = client.post(_PATH + path, json={**selection, **source}).raise_for_status()
        preview = GenerationPreview.model_validate_json(result.content)
        assert result.headers["cache-control"] == "no-store"
        assert preview.source == ("running-world" if running else "exchange")
        assert before == (preview.before.map_gen_settings, preview.before.map_settings)
        assert before == (generation.read_text(), world.read_text())
        assert json.loads(preview.after.map_gen_settings) == {"seed": 7}
        assert json.loads(preview.after.map_settings) == {"future": [1, None]}
        apply = {**selection, "preview_id": preview.preview_id}
        apply_path = _PATH + "/apply"
        assert client.post(apply_path, json={**apply, "after": {}}).status_code == 422
        actor = access.return_value
        access.return_value = replace(actor, actor_user_id=actor.actor_user_id + 1)
        assert client.post(apply_path, json=apply).status_code == 410
        access.return_value = actor
        acl.level_of.return_value = Power_Level.admin
        assert client.post(apply_path, json=apply).status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        audit.assert_not_called()
        invalidate.assert_not_called()
        parser.side_effect = snapshot.side_effect = AssertionError("Must use the reviewed result")
        saved = client.post(apply_path, json=apply).raise_for_status()
        assert saved.json()["revision"] != selection["revision"]
        assert generation.read_text() == preview.after.map_gen_settings
        assert world.read_text() == preview.after.map_settings
        assert client.post(apply_path, json=apply).status_code == 410
        parser.assert_awaited_once_with(_EXCHANGE, allow_disabling_achievements=False)
        assert snapshot.await_count == int(running)
        invalidate.assert_called_once_with(app_name="example")
        audit.assert_called_once()
        assert audit.call_args.args[0] == (
            "factorio.running_world_generation_synced" if running else "factorio.map_exchange_imported"
        )


@pytest.mark.parametrize("index", [0, 1])
def test_apply_guards_both_revisions_and_cannot_be_rebased(factorio: Factorio, index: int) -> None:
    _parser(factorio)
    files = _files(factorio)
    with workspace(factorio) as (client, *_):
        selection = _selection(client)
        preview = client.post(_PATH + "/map-exchange-string", json={
            **selection, "map_exchange_string": _EXCHANGE,
        }).raise_for_status().json()
        files[index].write_text('{"new":true}')
        before = [path.read_bytes() for path in files]
        for revision in (_selection(client), selection):
            body = {**revision, "preview_id": preview["preview_id"]}
            assert client.post(_PATH + "/apply", json=body).status_code == 412
        assert [path.read_bytes() for path in files] == before


def test_preview_handles_races_expiry_and_invalid_output(factorio: Factorio) -> None:
    generation, world = _files(factorio)
    before = generation.read_bytes()
    parser = _parser(factorio)
    path = _PATH + "/map-exchange-string"
    with workspace(factorio) as (client, *_):
        selection = _selection(client)
        body = {**selection, "map_exchange_string": _EXCHANGE}
        with patch("node_api.generation_routes._PREVIEW_LIFETIME", timedelta(0)):
            expired = client.post(path, json=body).raise_for_status().json()
            assert client.post(_PATH + "/apply", json={**selection, "preview_id": expired["preview_id"]}).status_code == 410
        parser.return_value = FactorioMapExchangeData({"seed": -1}, {})
        assert client.post(path, json=body).status_code == 400
        parser.return_value = FactorioMapExchangeData({}, {"too_big": "x" * MAX_CONFIG_FILE_BYTES})
        assert client.post(path, json=body).status_code == 400

        async def concurrent_change(_: str, **kwargs: object) -> FactorioMapExchangeData:
            world.write_text("{}")
            return FactorioMapExchangeData({}, {})

        parser.side_effect = concurrent_change
        assert client.post(path, json=body).status_code == 412
        assert generation.read_bytes() == before and world.read_text() == "{}"


def test_node_requires_factorio_and_sudo_and_distinguishes_live_operations(factorio: Factorio, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    with workspace(game(Minecraft, other)) as (client, *_):
        assert client.get(_PATH).status_code == 404
    with workspace(factorio) as (client, _, acl, access):
        selection = _selection(client)
        path = _PATH + "/map-exchange-string"
        acl.level_of.return_value = Power_Level.admin
        assert client.get(_PATH).status_code == client.get(path).status_code == 403
        assert client.post(_PATH + "/running-world", json=selection).status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        assert client.post(_PATH + "/running-world", json=selection).status_code == 409
        assert client.post(path, json={**selection, "map_exchange_string": "invalid"}).status_code == 422
        factorio.export_map_exchange_string = AsyncMock(return_value=_EXCHANGE)
        assert client.get(path).raise_for_status().json() == {"map_exchange_string": _EXCHANGE}
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_READ,)


def test_portal_forwards_only_typed_authorised_operations(factorio: Factorio) -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.include_router(create_generation_router(service))
    _, world = _files(factorio)
    world.with_name("map-settings.example.json").write_text('{"pollution":{"ageing":1}}')
    _parser(factorio)
    factorio.running_map_exchange_string = AsyncMock(return_value=_EXCHANGE)
    factorio.export_map_exchange_string = AsyncMock(return_value=_EXCHANGE)
    with (
        workspace(factorio) as (node, _, _, access),
        TestClient(api) as browser,
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=None) as viewer,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", new_callable=AsyncMock) as send,
    ):
        send.side_effect = forward_workspace_json(node, access)
        assert browser.get(_PORTAL).status_code == 401
        viewer.return_value = USER
        acl._roles[USER.discord_id] = Power_Level.admin
        assert browser.get(_PORTAL).status_code == 403
        send.assert_not_awaited()
        acl._roles[USER.discord_id] = Power_Level.sudo
        initial = browser.get(_PORTAL).raise_for_status()
        assert initial.headers["cache-control"] == "no-store"
        selection = {"revision": initial.json()["revision"]}
        exchange = _PORTAL + "/map-exchange-string"
        assert browser.get(exchange).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
        update = {**selection, "numbers": {"seed": None}}
        paste = {**selection, "map_exchange_string": " >>>eA==\n<<< "}
        send.reset_mock()
        for suffix, payload in (
            ("", update), ("/running-world", selection), ("/map-exchange-string", paste), ("/repair", selection),
            ("/apply", {**selection, "preview_id": "f" * 32}), ("/map-exchange-string/export", {}),
        ):
            assert browser.post(_PORTAL + suffix, json=payload, headers={"origin": "https://other.invalid"}).status_code == 403
        assert browser.post(_PORTAL, content=b"x" * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413
        invalid = browser.post(exchange, json={**selection, "map_exchange_string": "sensitive"})
        assert invalid.status_code == 422 and "sensitive" not in invalid.text
        assert browser.post(_PORTAL, json={**selection, "map_settings": {}}).status_code == 422
        send.assert_not_awaited()
        repair = browser.post(_PORTAL + "/repair", json=selection).raise_for_status().json()
        assert repair["source"] == "repair"
        assert json.loads(repair["after"]["map_settings"])["pollution"]["ageing"] == 1
        consent = {"allow_disabling_achievements": True}
        assert browser.post(exchange + "/export", json=consent).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
        factorio.export_map_exchange_string.assert_awaited_with(**consent)
        preview = browser.post(exchange, json=paste).raise_for_status().json()
        assert send.await_args is not None
        assert send.await_args.kwargs["json_payload"] == {**selection, "map_exchange_string": _EXCHANGE}
        assert preview["source"] == "exchange"
        live = browser.post(_PORTAL + "/running-world", json=selection).raise_for_status().json()
        assert live["source"] == "running-world"
        apply = {**selection, "preview_id": live["preview_id"]}
        saved = browser.post(_PORTAL + "/apply", json=apply).raise_for_status().json()
        assert saved["form"]["numbers"]["seed"]["value"] == 7
        assert browser.post(_PORTAL, json=update).status_code == 412
        update["revision"] = saved["revision"]
        edited = browser.post(_PORTAL, json=update).raise_for_status().json()
        assert edited["form"]["numbers"]["seed"]["value"] is None
        send.side_effect = None
        send.return_value = {**edited, "app_name": "other"}
        assert browser.get(_PORTAL).status_code == 502
        for mismatch in ({"app_name": "other"}, {"source": "running-world"}, {"revision": edited["revision"]}):
            send.return_value = {**repair, **mismatch}
            assert browser.post(_PORTAL + "/repair", json=selection).status_code == 502


def test_failed_pair_publication_rolls_back_the_first_file(factorio: Factorio) -> None:
    generation, world = _files(factorio)
    before = generation.read_bytes(), world.read_bytes()
    replace_file = Path.replace

    def fail_generation(staged: Path, target: Path) -> Path:
        if target == generation:
            raise OSError("Simulated failure")
        return replace_file(staged, target)

    with workspace(factorio) as (client, *_):
        edit = {**_selection(client), "numbers": {"seed": 0, "pollution.ageing": 2}}
        with patch.object(Path, "replace", fail_generation):
            assert client.post(_PATH, json=edit).status_code == 500
        assert (generation.read_bytes(), world.read_bytes()) == before
        assert not list(generation.parent.glob(".yukibot-*.tmp"))


def _running(app: Factorio, *, online: int, bridge: bool, version: str = "1.3.0") -> AsyncMock:
    app.check_running = Mock(return_value=True)
    if bridge:
        mod = Mock(spec=Mod_Factorio, factorio_mod_id="yuki-bridge", server_loadable=True, cfg=Mock(enabled=True))
        mod.detect_version.return_value = version
        app.mods = Mock(list_mods=Mock(return_value=[mod]))
    app.player_count = AsyncMock(return_value=(online, 10))
    send = AsyncMock(side_effect=AssertionError("Unexpected live command"))
    app._relay = Mock(send=send)
    return send


def test_startup_reads_missing_snapshot_once_without_opening_the_player_gate(factorio: Factorio) -> None:
    send = _running(factorio, online=0, bridge=True)
    send.side_effect = None
    send.return_value = json.dumps({
        "kind": "command_result", "command": "map-exchange", "ok": True,
        "result": {
            "map_exchange_string": _EXCHANGE,
            "exchange_settings": {"map_gen_settings": {"seed": 42}, "map_settings": {}},
        },
    })
    asyncio.run(factorio._load_startup_bridge_snapshot())
    asyncio.run(factorio._load_startup_bridge_snapshot())
    assert asyncio.run(factorio.export_map_exchange_string()) == _EXCHANGE
    assert asyncio.run(factorio.import_map_exchange_string(_EXCHANGE)).map_gen_settings == {"seed": 42}
    with pytest.raises(RuntimeError, match="no players online"):
        asyncio.run(factorio.send_player_gated_rcon("/time", fail_when_gated=True))
    send.assert_awaited_once_with("/yuki map-exchange", reconnect_on_failure=False)


@pytest.mark.parametrize("bridge,version", [(False, "1.3.0"), (True, "1.2.1"), (True, "invalid")])
def test_startup_skips_unsupported_bridges(factorio: Factorio, bridge: bool, version: str) -> None:
    send = _running(factorio, online=0, bridge=bridge, version=version)
    asyncio.run(factorio._load_startup_bridge_snapshot())
    assert not factorio.running_map_exchange_available
    send.assert_not_awaited()


@pytest.mark.parametrize("response", [None, "private settings", '{"kind":"command_result","ok":false}'])
def test_startup_bridge_failure_waits_for_event_without_lua(
    factorio: Factorio, response: str | None, caplog: pytest.LogCaptureFixture,
) -> None:
    send = _running(factorio, online=0, bridge=True)
    send.side_effect = None
    send.return_value = response
    asyncio.run(factorio._load_startup_bridge_snapshot())
    assert not factorio.running_map_exchange_available
    assert "private settings" not in caplog.text
    send.assert_awaited_once_with("/yuki map-exchange", reconnect_on_failure=False)


def test_startup_bridge_timeout_does_not_close_another_requests_connection(factorio: Factorio) -> None:
    send = _running(factorio, online=0, bridge=True)

    async def stalled(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(1)

    send.side_effect = stalled
    teardown = AsyncMock()
    factorio._relay.teardown = teardown
    with patch("apps.factorio._BRIDGE_STARTUP_TIMEOUT_SECONDS", 0):
        asyncio.run(factorio._load_startup_bridge_snapshot())
    assert not factorio.running_map_exchange_available
    teardown.assert_not_awaited()
    send.assert_awaited_once()


def test_cached_snapshot_exports_and_previews_without_waking_server(factorio: Factorio) -> None:
    send = _running(factorio, online=0, bridge=True)
    factorio._tail_machers = set()
    event = {
        "kind": "mapgen_snapshot", "map_exchange_string": _EXCHANGE,
        "exchange_settings": {"map_gen_settings": {"seed": 12}, "map_settings": {"mod": True}},
        "surfaces": [{"surface": {"name": "nauvis"}, "map_exchange_string": ">>>YQ==<<<"}],
    }
    asyncio.run(Matchers(factorio).match_bridge_event(json.dumps(event)))
    asyncio.run(factorio._load_startup_bridge_snapshot())
    with workspace(factorio) as (client, *_), patch("apps.factorio.parse_offline") as offline:
        assert _state(client).running_world_mapgen_available
        path = _PATH + "/map-exchange-string"
        assert client.get(path).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
        selection = _selection(client)
        running = client.post(_PATH + "/running-world", json=selection).raise_for_status().json()
        paste = client.post(path, json={**selection, "map_exchange_string": _EXCHANGE}).raise_for_status().json()
        assert paste["after"] == running["after"]
        assert json.loads(paste["after"]["map_gen_settings"]) == {"seed": 12}
        send.assert_not_awaited()
        offline.assert_not_awaited()


def test_incomplete_snapshot_cannot_reuse_stale_or_mismatched_settings(factorio: Factorio) -> None:
    send = _running(factorio, online=0, bridge=True)
    factorio._tail_machers = set()
    matcher = Matchers(factorio)
    legacy = {"kind": "mapgen_snapshot", "surfaces": [{
        "surface": {"name": "nauvis"}, "map_exchange_string": _EXCHANGE,
    }]}
    with workspace(factorio) as (client, *_):
        path = _PATH + "/map-exchange-string"
        for broken in ({"surfaces": []}, {"map_exchange_string": "bad"}, {"exchange_settings": {}}):
            asyncio.run(matcher.match_bridge_event(json.dumps(legacy)))
            assert client.get(path).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
            asyncio.run(matcher.match_bridge_event(json.dumps({**legacy, **broken})))
            assert not _state(client).running_world_mapgen_available
            assert client.get(path).status_code == 409
        send.assert_not_awaited()


def test_snapshot_error_clears_cache_and_supersedes_in_flight_export(factorio: Factorio) -> None:
    send = _running(factorio, online=1, bridge=True)
    factorio._tail_machers = set()
    factorio._bridge_commands = frozenset({"map-exchange"})
    matcher = Matchers(factorio)
    failed = json.dumps({
        "kind": "error", "command": "map-exchange", "by": "yuki-bridge", "trigger": "surface_created",
    })
    asyncio.run(matcher.match_bridge_event(json.dumps({"kind": "mapgen_snapshot", "map_exchange_string": _EXCHANGE})))
    asyncio.run(matcher.match_bridge_event('{"kind":"error","command":"evolution"}'))
    assert factorio.running_map_exchange_available
    asyncio.run(matcher.match_bridge_event(failed))
    assert not factorio.running_map_exchange_available

    async def delayed_export(command: str) -> str:
        assert command == "/yuki map-exchange"
        await matcher.match_bridge_event(failed)
        return json.dumps({
            "kind": "command_result", "ok": True, "command": "map-exchange",
            "result": {"map_exchange_string": _EXCHANGE},
        })

    send.side_effect = delayed_export
    with pytest.raises(RuntimeError, match="snapshot"):
        asyncio.run(factorio.export_map_exchange_string())
    assert not factorio.running_map_exchange_available


def test_new_snapshot_wins_over_a_delayed_live_export(factorio: Factorio) -> None:
    send = _running(factorio, online=1, bridge=True)
    factorio._tail_machers = set()
    factorio._bridge_commands = frozenset({"map-exchange"})

    async def delayed_export(command: str) -> str:
        assert command == "/yuki map-exchange"
        await Matchers(factorio).match_bridge_event(json.dumps({
            "kind": "mapgen_snapshot", "map_exchange_string": _EXCHANGE,
        }))
        return json.dumps({
            "kind": "command_result", "ok": True, "command": "map-exchange",
            "result": {"map_exchange_string": ">>>YQ==<<<"},
        })

    send.side_effect = delayed_export
    with workspace(factorio) as (client, *_):
        assert client.get(_PATH + "/map-exchange-string").raise_for_status().json()["map_exchange_string"] == _EXCHANGE
    send.assert_awaited_once()


def test_bridge_commands_are_negotiated_once_and_never_fall_through_on_errors(factorio: Factorio) -> None:
    send = _running(factorio, online=1, bridge=True)

    def reply(command: str, **result: object) -> str:
        return json.dumps({"kind": "command_result", "command": command, "ok": True, "result": result})

    send.side_effect = [
        None,
        "Temporary server error",
        reply("capabilities", commands=["map-exchange", "parse-map-exchange"]),
        reply("map-exchange", map_exchange_string=_EXCHANGE),
        reply("parse-map-exchange", map_gen_settings={"seed": 11}, map_settings={"error": "valid mod key"}),
        '{"kind":"command_result","command":"parse-map-exchange","ok":false,"error":"private data"}',
    ]
    with workspace(factorio) as (client, *_):
        path = _PATH + "/map-exchange-string"
        assert client.get(path).status_code == 409
        assert client.post(path + "/export", json={"allow_disabling_achievements": True}).status_code == 400
        for _ in range(2):
            assert client.get(path).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
        request = {**_selection(client), "map_exchange_string": _EXCHANGE}
        preview = client.post(path, json=request).raise_for_status().json()
        assert json.loads(preview["after"]["map_gen_settings"])["seed"] == 11
        failed = client.post(path, json={**request, "allow_disabling_achievements": True})
        assert failed.status_code == 400 and "private data" not in failed.text
        assert send.await_args_list == [
            call("/yuki capabilities"), call("/yuki capabilities"), call("/yuki capabilities"), call("/yuki map-exchange"),
            call(f"/yuki parse-map-exchange {_EXCHANGE}"), call(f"/yuki parse-map-exchange {_EXCHANGE}"),
        ]


def test_lua_fallback_requires_per_request_consent_and_obeys_player_gate(factorio: Factorio) -> None:
    send = _running(factorio, online=1, bridge=False)
    with workspace(factorio) as (client, *_):
        path = _PATH + "/map-exchange-string"
        export = path + "/export"
        request = {**_selection(client), "map_exchange_string": _EXCHANGE}
        assert client.get(path).status_code == 428
        assert client.post(path, json=request).status_code == 428
        for invalid in (1, "true"):
            assert client.post(export, json={"allow_disabling_achievements": invalid}).status_code == 422
        send.assert_not_awaited()
        consent = {"allow_disabling_achievements": True}
        send.side_effect = [None, _EXCHANGE, '{"map_gen_settings":{"seed":9},"map_settings":{}}']
        assert client.post(export, json=consent).raise_for_status().json()["map_exchange_string"] == _EXCHANGE
        assert client.get(path).status_code == 428
        preview = client.post(path, json={**request, **consent}).raise_for_status().json()
        assert json.loads(preview["after"]["map_gen_settings"])["seed"] == 9
        assert send.await_count == 3 and send.await_args_list[0] == send.await_args_list[1]
        assert all(c.args[0].startswith("/silent-command rcon.print(") for c in send.await_args_list)
        factorio.player_count = AsyncMock(return_value=(0, 10))
        assert client.post(export, json=consent).status_code == 409
        assert send.await_count == 3


@pytest.mark.parametrize("running", [False, True])
def test_offline_preview_uses_isolated_paths_and_removes_them(factorio: Factorio, running: bool) -> None:
    send = _running(factorio, online=0, bridge=True)
    factorio.check_running = Mock(return_value=running)
    scratch: list[Path] = []

    async def create(command: list[str], *, directory: Path, timeout: int) -> None:
        scratch.append(directory)
        assert timeout > 0 and "--create" in command
        assert "--start-server" not in command and _EXCHANGE not in str(command)
        assert directory != factorio.directory
        for flag in ("--config", "--create", "--mod-directory", "--map-gen-settings"):
            assert Path(command[command.index(flag) + 1]).parent == directory
        script = next((directory / "mods").glob("*/control.lua")).read_text()
        assert "helpers.parse_map_exchange_string" in script and _EXCHANGE in script
        output = directory / "script-output"
        output.mkdir()
        (output / "settings.json").write_text('{"map_gen_settings":{"seed":17},"map_settings":{}}')

    with (
        workspace(factorio) as (client, *_),
        patch("apps.factorio.map_exchange._factorio_platform_build", return_value=Mock(binary_path=Path("game"))),
        patch("apps.factorio.map_exchange.run_factorio_command", side_effect=create) as command,
    ):
        binary = factorio.directory / "game"
        binary.touch()
        binary.chmod(0o700)
        metadata = factorio.directory / "data/base/info.json"
        metadata.parent.mkdir()
        metadata.write_text("{}")
        payload = {**_selection(client), "map_exchange_string": _EXCHANGE, "allow_disabling_achievements": True}
        path = _PATH + "/map-exchange-string"
        assert not _state(client).offline_parser_available
        assert client.post(path, json=payload).status_code == 409
        command.assert_not_awaited()
        metadata.write_text('{"version":"2.1.17"}')
        assert _state(client).offline_parser_available
        preview = client.post(path, json=payload).raise_for_status().json()
        assert json.loads(preview["after"]["map_gen_settings"])["seed"] == 17
        assert len(scratch) == 1 and not scratch[0].exists()
        command.side_effect = RuntimeError("Private command output")
        failed = client.post(path, json=payload)
        assert failed.status_code == 409 and "Private" not in failed.text
        assert command.await_args and not command.await_args.kwargs["directory"].exists()
        send.assert_not_awaited()
