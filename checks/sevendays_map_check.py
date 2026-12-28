from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import threading
import time
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from fastapi import FastAPI, HTTPException
from httpx2 import ASGITransport, AsyncClient
from starlette.responses import Response

from _api_forms import MAX_JSON_FORM_BYTES
from _file import atomic_write_bytes
from _security import Access_Control, Power_Level
from apps._map_models import (
    MapAnnotationDraft, MapAnnotationShape, MapCoordinate, MapManifest, MapReadiness, MapTileRange, MapWorldSettings,
)
from apps._telnet import TelnetClient
from apps.sevendays import Players, SevenDays
from apps.sevendays import map as rendered_map
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST, UndeadLegacyInstallation
from apps.sevendays.map import MapTileIndex, SevenDaysMap, SevenDaysMapProvider
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.map_routes import register_map_routes
from node_api.map_service import NodeMapService
from node_api.request_auth import NodeRequestAuth
from node_api.upload import NodeApiRequestBodyLimitMiddleware
from node_auth import NodeAccessGrant, NodeApiScope, issue_node_token
from web_api.map_routes import create_map_router
from web_dash.workspace import workspace_tabs
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink


def _png(color: tuple[int, int, int, int] = (80, 120, 80, 255)) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    pixels = b"".join(b"\0" + bytes(color) * 128 for _ in range(128))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0)) + chunk(
        b"IDAT", zlib.compress(pixels)
    ) + chunk(b"IEND", b"")


def _app(root: Path, *, overhaul: bool = False) -> SevenDays:
    root.mkdir(exist_ok=True)
    if overhaul:
        manifest = root / UNDEAD_LEGACY_MANIFEST
        manifest.parent.mkdir()
        manifest.write_text(UndeadLegacyInstallation(
            version="2.7.40", game_version="2.6", core_sha256="0" * 64, mod_names=("UndeadLegacy",),
        ).model_dump_json())
    app = object.__new__(SevenDays)
    app.directory = root
    app.name = "sevendays_alpha"
    app.friendly = "7D2D"
    app._tail_matchers = set()
    app._console_response_matchers = set()
    app._console_response_resetters = set()
    app._players = Players(app)
    app._map_provider = SevenDaysMapProvider(app._map_selection, app._players.map_snapshot)
    _configure(app)
    return app


def _configure(app: SevenDays, *, enabled: bool = True, save: str = "The Leg") -> None:
    (app.directory / "serverconfig.xml").write_text(
        '<ServerSettings><property name="GameWorld" value="Kotavu County" />'
        f'<property name="GameName" value="{save}" />'
        f'<property name="EnableMapRendering" value="{str(enabled).lower()}" />'
        '<property name="WebDashboardEnabled" value="false" /></ServerSettings>'
    )


def _tiles(app: SevenDays) -> Path:
    save = app._save_directory_path()
    assert save is not None
    root = save / "map"
    (root / "4" / "-2").mkdir(parents=True)
    (root / "mapinfo.json").write_text('\ufeff{"blockSize":128,"maxZoom":4}')
    (root / "4" / "-2" / "3.png").write_bytes(_png())
    return root


def _world(app: SevenDays) -> str:
    manifest = app.map_provider.manifest()
    assert manifest.initial_world_name and len(manifest.worlds) == 1
    return manifest.initial_world_name


def _acl() -> Access_Control:
    acl = object.__new__(Access_Control)
    acl._guests_enabled = False
    acl._roles = {1: Power_Level.visitor, 2: Power_Level.user, 3: Power_Level.user, 4: Power_Level.admin}
    return acl


def _node_map_api(app: SevenDays) -> FastAPI:
    def creator_name(_: object, actor: int, user: ModWebUser | None) -> str:
        assert user is None or user.discord_id == actor
        return f"Player {actor}"

    acl = _acl()
    auth = NodeRequestAuth(node_name=lambda: "erin", http_exception=HTTPException, logger=logging.getLogger(__name__))
    auth.set_acl(acl)
    web_auth = Mock(enabled=True)
    web_auth.current_user.side_effect = lambda request: ModWebUser(
        discord_id=int(request.headers.get("test-user", 1)), username="tester", global_name=None, avatar_hash=None,
    )
    auth.set_web_auth(web_auth)
    api = FastAPI()
    register_map_routes(
        api, auth=auth, resolve_app=lambda _: app, maps=NodeMapService(lambda: acl), api_prefix="/api/node",
        map_annotation_creator_name=creator_name,
    )
    return api


def browser_map(root: Path) -> tuple[FastAPI, str]:
    """Expose a temporary rendered save through the real node routes for Chromium."""
    app = _app(root)
    _tiles(app)
    return _node_map_api(app), f"/api/node/apps/{app.name}/map"


def _portal_map_api(service: ModWebService) -> FastAPI:
    api = FastAPI()
    api.include_router(create_map_router(service))
    return api


@pytest.mark.parametrize("overhaul", [False, True])
def test_rendered_map_requires_setting_metadata_and_real_tiles(tmp_path: Path, overhaul: bool) -> None:
    app = _app(tmp_path, overhaul=overhaul)
    assert app.map_provider.state()[1] is None

    root = _tiles(app)
    assert app.map_provider.state()[1] is not None
    assert ("UndeadLegacy" in root.parts) is overhaul
    _configure(app, enabled=False)
    assert app.map_provider.state()[1] is None
    with pytest.raises(FileNotFoundError):
        app.map_provider.tile("unknown", 4, "-2_-4.png")
    _configure(app)
    (root / "4" / "-2" / "3.png").write_bytes(b"incomplete")
    assert app.map_provider.state()[1] is None
    (root / "4" / "-2" / "3.png").unlink()
    assert app.map_provider.state()[1] is None


def test_map_capability_and_readiness_survive_enabling_rendering(tmp_path: Path) -> None:
    app = _app(tmp_path)
    assert app.supports_map
    _configure(app, enabled=False)
    manifest = app.map_provider.manifest()
    assert manifest.readiness is MapReadiness.DISABLED and not manifest.worlds
    assert MapManifest.model_validate_json(manifest.model_dump_json()) == manifest
    _configure(app)
    assert app.map_provider.manifest().readiness is MapReadiness.WAITING_FOR_TILES
    _tiles(app)
    assert app.map_provider.manifest().readiness is MapReadiness.READY
    app._map_rendering_at_start = False
    app.process = Mock()
    app.process.poll.return_value = None
    assert app.map_provider.manifest().readiness is MapReadiness.RESTART_REQUIRED


def test_malformed_configuration_cannot_keep_serving_the_previous_save(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world = _world(app)
    (app.directory / "serverconfig.xml").write_text("<ServerSettings>")
    with pytest.raises(ValueError, match="serverconfig.xml"):
        app.map_provider.settings(world)
    _configure(app)
    assert _world(app) == world


def test_current_save_controls_tiles_and_annotation_identity(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    original = app.map_provider.state()[1]
    assert original is not None
    _configure(app, save="Another Save")
    assert app.map_provider.state()[1] is None
    _tiles(app)
    current = app.map_provider.state()[1]
    assert current is not None and current.world_id != original.world_id
    with pytest.raises(FileNotFoundError):
        app.map_provider.settings(original.world_id)


@pytest.mark.parametrize("overhaul", [False, True])
def test_native_manifest_and_tile_orientation_need_no_game_web_server(tmp_path: Path, overhaul: bool) -> None:
    app = _app(tmp_path, overhaul=overhaul)
    app.process = Mock()
    app.process.poll.return_value = 0
    app._map_rendering_at_start = False
    assert not app.check_running()
    root = _tiles(app)
    world = _world(app)
    settings = app.map_provider.settings(world)
    assert settings.tile_size == 128
    assert settings.zoom.initial == 4
    assert settings.north_positive
    assert settings.center == MapCoordinate(x=-192.0, z=448.0)
    assert settings.player_tracker and settings.player_tracker.max_age_seconds == 15
    assert not app.map_provider.players(world).players
    tile, _ = app.map_provider.tile(world, 4, "-2_-4.png")
    assert tile == (root / "4" / "-2" / "3.png").read_bytes()
    with pytest.raises(FileNotFoundError):
        app.map_provider.tile(world, 4, "-2_3.png")


@pytest.mark.parametrize("nested_map", [False, True])
def test_map_api_exposes_only_fresh_positions_for_the_selected_running_save(tmp_path: Path, nested_map: bool) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    if nested_map:
        destination = root.parent / "cache" / "rendered"
        destination.parent.mkdir()
        root.rename(destination)
        root.symlink_to(destination, target_is_directory=True)
    app.process = Mock()
    app.process.poll.return_value = None
    relay = Mock(spec=TelnetClient)
    relay.send = AsyncMock(return_value=True)
    relay.reader = None
    relay.is_connected = True
    app._relay = relay
    world_id = _world(app)

    async def check() -> None:
        try:
            await app._players.start(save=app._save_directory_path())
            await app._players.match_players("0. id=177, Alice <3, pos=(-10.5, 72, 20.25), rot=(0, 0, 0), ip=private")
            await app._players.match_players("Total of 1 in the game")
            response = app.map_provider.players(world_id).model_dump(mode="json")
            assert response["players"] == [{"id": "177", "name": "Alice <3", "x": -10.5, "z": 20.25}]
            assert 0 < response["max_age_seconds"] <= 15
            _configure(app, save="Another Save")
            _tiles(app)
            assert not app.map_provider.players(_world(app)).players
            _configure(app)
            relay.is_connected = False
            assert not app.map_provider.players(_world(app)).players
        finally:
            await app._players.stop()

    asyncio.run(check())


@pytest.mark.parametrize("tile_name, zoom", [("../../serverconfig.xml", 4), ("0_0.png", -1), ("0_0.png", 5)])
def test_invalid_tile_requests_are_rejected(tmp_path: Path, tile_name: str, zoom: int) -> None:
    app = _app(tmp_path)
    _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    with pytest.raises(ValueError):
        app.map_provider.tile(rendered.world_id, zoom, tile_name)


def test_tiles_and_metadata_cannot_follow_links_outside_the_map(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    outside = tmp_path / "private.png"
    outside.write_bytes(_png())
    tile = root / "4" / "-2" / "3.png"
    tile.unlink()
    tile.symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        rendered.read_tile(zoom=4, tile_name="-2_-4.png")
    with pytest.raises(ValueError, match="outside"):
        SevenDaysMap.load(save=root.parent, world_id="test")
    tile.unlink()
    tile.write_bytes(_png())
    metadata = root / "mapinfo.json"
    outside_metadata = tmp_path / "private.json"
    metadata.rename(outside_metadata)
    metadata.symlink_to(outside_metadata)
    with pytest.raises(ValueError, match="outside"):
        SevenDaysMap.load(save=root.parent, world_id="test")


@pytest.mark.parametrize("relative_path", ["4/-2/3.png", "4/-2", "4"])
def test_tile_index_rejects_links_outside_the_map(tmp_path: Path, relative_path: str) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    source = root / relative_path
    outside = tmp_path / "outside"
    source.rename(outside)
    source.symlink_to(outside, target_is_directory=outside.is_dir())
    with pytest.raises(ValueError, match="outside"):
        rendered.tile_index()


def test_tile_discovery_and_index_share_path_rules_and_allow_internal_links(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    tile = root / "4" / "-2" / "3.png"
    target = root / "sample.png"
    tile.rename(target)
    tile.symlink_to(target)
    (root / "0").write_text("Not a zoom directory")
    (root / "4" / "99").write_text("Not a column directory")
    (root / "4" / "-2" / "5.png").mkdir()
    (root / "4" / "-2" / "05.png").write_bytes(_png())
    (root / "4" / "-2" / "-0.png").write_bytes(_png())
    rendered = SevenDaysMap.load(save=root.parent, world_id="test")
    assert rendered is not None
    assert set(rendered.tile_index().tiles) == {(4, -2, -4)}
    assert rendered.read_tile(zoom=4, tile_name="-2_-4.png") == _png()


@pytest.mark.parametrize("metadata", ['[]', '{"blockSize":true,"maxZoom":4}', '{"blockSize":128,"maxZoom":-1}', '{'])
def test_invalid_metadata_leaves_the_map_waiting(tmp_path: Path, metadata: str) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    (root / "mapinfo.json").write_text(metadata)
    with pytest.raises(ValueError):
        SevenDaysMap.load(save=root.parent, world_id="test")
    assert app.map_provider.state()[1] is None


def test_internal_map_capability_survives_node_transport_and_selects_tab() -> None:
    entry = NodeAppEntry(
        name="sevendays_alpha", friendly="7D2D", node="erin", running=False, enabled=True,
        supports_mods=False, supports_configs=False, supports_map=True,
    )
    restored = NodeAppEntry.from_mapping(entry.to_mapping())
    assert restored.supports_map and restored.map_url is None
    for level in (Power_Level.visitor, Power_Level.user):
        assert "map" in {tab.id for tab in workspace_tabs(restored, level)}
        external = replace(restored, supports_map=False, map_url="https://map.example")
        assert "map" not in {tab.id for tab in workspace_tabs(external, level)}


def test_public_links_do_not_advertise_map_support() -> None:
    entry = NodeAppEntry(
        name="minecraft_alpha", friendly="Minecraft", node="yuki", running=False, enabled=True,
        supports_mods=False, supports_configs=False, map_url="https://example.test/map",
    )
    payload = entry.to_mapping()
    payload.pop("supports_map")
    assert not NodeAppEntry.from_mapping(payload).supports_map
    payload["supports_map"] = "true"
    with pytest.raises(ValueError, match="supports_map"):
        NodeAppEntry.from_mapping(payload)


def test_concurrent_tile_requests_share_discovery_and_read_fresh_bytes(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    with patch.object(SevenDaysMap, "load", wraps=SevenDaysMap.load) as discover:
        world = _world(app)
        with ThreadPoolExecutor(max_workers=8) as workers:
            responses = list(workers.map(
                lambda _: app.map_provider.tile(world, 4, "-2_-4.png"), range(64),
            ))
        assert discover.call_count == 1
        assert all(response[0] == _png() for response in responses)
        replacement = _png((15, 50, 170, 255))
        (root / "4" / "-2" / "3.png").write_bytes(replacement)
        assert app.map_provider.tile(world, 4, "-2_-4.png")[0] == replacement
        assert discover.call_count == 2


def test_map_selection_uses_one_consistent_configuration_snapshot(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    with patch.object(app, "_load_serverconfig_snapshot", wraps=app._load_serverconfig_snapshot) as snapshot:
        assert app.map_provider.state()[1] is not None
    assert snapshot.call_count == 1


def test_map_discovery_retries_after_a_short_negative_cache(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    tile = root / "4" / "-2" / "3.png"
    tile.write_bytes(_png()[:-12])
    with (
        patch("apps.sevendays.map.time.monotonic", return_value=100.0) as clock,
        patch.object(SevenDaysMap, "load", wraps=SevenDaysMap.load) as discover,
    ):
        assert app.map_provider.state()[1] is None
        tile.write_bytes(_png())
        assert app.map_provider.state()[1] is None
        assert discover.call_count == 1
        clock.return_value += 3
        assert app.map_provider.state()[1] is not None
        assert discover.call_count == 2


def test_invalid_metadata_does_not_cause_repeated_discovery_or_log_spam(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    (root / "mapinfo.json").write_text('{')
    with (
        patch("apps.sevendays.map.time.monotonic", return_value=100.0),
        patch.object(SevenDaysMap, "load", wraps=SevenDaysMap.load) as discover,
        patch("apps.sevendays.map.log.warning") as warning,
    ):
        for _ in range(10):
            assert app.map_provider.state()[1] is None
        assert discover.call_count == warning.call_count == 1


def test_partial_tiles_are_not_discovered_or_returned_as_valid_pngs(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    (root / "4" / "-2" / "4.png").write_bytes(_png())
    (root / "4" / "-2" / "3.png").write_bytes(_png()[:-12])
    rendered = app.map_provider.state()[1]
    assert rendered is not None and rendered.sample_tile.name == "4.png"
    with pytest.raises(OSError):
        app.map_provider.tile(rendered.world_id, 4, "-2_-4.png")


def test_cached_map_cannot_follow_a_replaced_root_link(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    outside = tmp_path / "outside"
    root.rename(outside)
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="outside"):
        rendered.read_tile(zoom=4, tile_name="-2_-4.png")
    assert app.map_provider.manifest().readiness is MapReadiness.WAITING_FOR_TILES
    with pytest.raises(FileNotFoundError):
        app.map_provider.validate_world(rendered.world_id)


def test_tile_index_is_bounded_shared_and_reuses_validated_pngs(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    with (
        patch("apps.sevendays.map.time.monotonic", return_value=100.0) as clock,
        patch.object(SevenDaysMap, "tile_index", wraps=rendered.tile_index) as scan,
    ):
        with ThreadPoolExecutor(max_workers=8) as workers:
            indexes = list(workers.map(lambda _: app.map_provider.tile_index(rendered), range(32)))
        assert scan.call_count == 1
        assert all(index is indexes[0] for index in indexes)
        content, etag = indexes[0].viewport_response(MapTileRange(zoom=4, min_x=-2, max_x=-2, min_y=-4, max_y=-4))
        _, tile_etag = rendered.read_tile_result(zoom=4, tile_name="-2_-4.png")
        assert json.loads(content)["tiles"] == [{"x": -2, "y": -4, "revision": tile_etag.strip('"')}]
        empty, _ = indexes[0].viewport_response(MapTileRange(zoom=4, min_x=0, max_x=0, min_y=0, max_y=0))
        assert json.loads(empty)["tiles"] == []
        (root / "4" / "-2" / "5.png").write_bytes(_png())
        assert len(app.map_provider.tile_index(rendered).tiles) == 1
        clock.return_value = 116.0
        with patch.object(rendered_map, "_validated_tile_stamp", wraps=rendered_map._validated_tile_stamp) as validate:
            updated = app.map_provider.tile_index(rendered)
            validate.assert_called_once_with(str(root / "4" / "-2" / "5.png"), rendered.tile_size)
        assert len(updated.tiles) == 2
        assert updated.viewport_response(MapTileRange(zoom=4, min_x=-2, max_x=-2, min_y=-4, max_y=-4))[1] != etag
    with pytest.raises(ValueError, match="4096"):
        MapTileRange(zoom=4, min_x=0, max_x=100, min_y=0, max_y=100)


@pytest.mark.parametrize("value", [True, 1.0, "1.0", "01", "-0", " 1"])
@pytest.mark.parametrize("field", ["min_x", "zoom"])
def test_tile_query_requires_canonical_integers(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        MapTileRange.model_validate({"zoom": 4, "min_x": 0, "max_x": 1, "min_y": 0, "max_y": 1, field: value})


def test_incomplete_tile_updates_retain_the_previous_index_revision(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    old = rendered.tile_index()
    tile = root / "4" / "-2" / "3.png"
    tile.write_bytes(_png()[:-12])
    assert rendered.tile_index(old).tiles == old.tiles
    tile.write_bytes(_png((5, 15, 25, 255)))
    assert rendered.tile_index(old).tiles != old.tiles
    tile.unlink()
    assert not rendered.tile_index(old).tiles


def test_tile_index_does_not_publish_a_revision_changed_during_validation(tmp_path: Path) -> None:
    app = _app(tmp_path)
    tile = _tiles(app) / "4" / "-2" / "3.png"
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    previous = rendered.tile_index()
    tile.write_bytes(_png((10, 20, 30, 255)))
    validate = rendered_map._complete_tile

    def truncate_during_scan(header: bytes, tail: bytes, tile_size: int) -> bool:
        tile.write_bytes(header)
        return validate(header, tail, tile_size)

    with patch.object(rendered_map, "_complete_tile", side_effect=truncate_during_scan):
        assert rendered.tile_index(previous).tiles == previous.tiles
    assert not rendered.tile_index().tiles


def test_explored_bounds_use_the_finest_populated_zoom(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    column = root / "3" / "2"
    column.mkdir(parents=True)
    (column / "-1.png").write_bytes(_png())
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    index = rendered.tile_index()
    assert len(index.tiles) == 2
    assert index.bounds == (MapCoordinate(x=-256, z=384), MapCoordinate(x=-128, z=512))
    (root / "4" / "-2" / "3.png").unlink()
    assert rendered.tile_index(index).bounds == (MapCoordinate(x=512, z=-256), MapCoordinate(x=768, z=0))


def test_tile_index_scan_does_not_block_tile_reads(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    scanning = threading.Event()
    release = threading.Event()

    def scan(previous: MapTileIndex | None = None) -> MapTileIndex:
        scanning.set()
        assert release.wait(timeout=5)
        return MapTileIndex()

    with patch.object(SevenDaysMap, "tile_index", side_effect=scan), ThreadPoolExecutor(max_workers=2) as workers:
        pending_index = workers.submit(app.map_provider.tile_index, rendered)
        try:
            assert scanning.wait(timeout=2)
            tile = workers.submit(app.map_provider.tile, rendered.world_id, 4, "-2_-4.png")
            assert tile.result(timeout=2)[0] == _png()
        finally:
            release.set()
        pending_index.result(timeout=2)


def test_tile_index_cache_lifetime_starts_after_scan_finishes(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    rendered = app.map_provider.state()[1]
    assert rendered is not None
    with (
        patch("apps.sevendays.map.time.monotonic", side_effect=[100.0, 120.0, 121.0]),
        patch.object(SevenDaysMap, "tile_index", wraps=rendered.tile_index) as scan,
    ):
        assert app.map_provider.tile_index(rendered) is app.map_provider.tile_index(rendered)
        assert scan.call_count == 1


def test_map_http_revalidates_tiles_and_indexes_after_authentication(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world = _world(app)
    api = _node_map_api(app)
    base = f"/api/node/apps/{app.name}/map/worlds/{world}"

    async def check() -> None:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
            settings = await client.get(f"{base}/settings")
            MapWorldSettings.model_validate_json(settings.content)
            for path in (f"{base}/tiles/4/-2_-4.png", f"{base}/tiles/index?zoom=4&min_x=-2&max_x=-2&min_y=-4&max_y=-4"):
                response = await client.get(path)
                assert response.status_code == 200
                assert response.headers["cache-control"] == "private, no-cache"
                etag = response.headers["etag"]
                unchanged = await client.get(path, headers={"If-None-Match": f"W/{etag}"})
                assert unchanged.status_code == 304 and unchanged.content == b""
                assert (await client.get(path, headers={"If-None-Match": etag, "test-user": "0"})).status_code == 403
            assert (await client.get(f"{base}/tiles/index?zoom=4&min_x=0&max_x=100&min_y=0&max_y=100")).status_code == 422

    asyncio.run(check())


type Portal = tuple[ModWebService, FastAPI]


@pytest.fixture
def portal() -> Iterator[Portal]:
    service = ModWebService()
    api = _portal_map_api(service)
    node = ModWebNodeLink(
        node_name="erin", label="Erin", url="/mod-web/nodes/erin",
        api_base_url="https://erin.example/api/node", api_url="/api/node-proxy/erin/apps", is_current=False,
    )
    user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
    with (
        patch.object(service, "_require_http_user", return_value=user),
        patch.object(service, "_remote_node_link", return_value=node),
    ):
        yield service, api


@pytest.mark.parametrize("status", [200, 304, 403, 404, 500, 503])
@pytest.mark.parametrize("resource", ["tiles/4/0_0.png", "tiles/index?zoom=4&min_x=0&max_x=1&min_y=0&max_y=1"])
def test_portal_map_assets_preserve_validators_and_status(portal: Portal, status: int, resource: str) -> None:
    service, api = portal
    context = AsyncMock()

    async def chunks(_: int):
        yield b"map response"

    response = Mock()
    response.status = status
    response.headers = {
        "Content-Type": "application/json", "Cache-Control": "private, no-cache", "ETag": '"tile-one"',
        "X-Yukibot-Map-Source": "stale", "X-Yukibot-Map-Cache-Updated-At": "1234",
    }
    response.content_length = 12
    response.content.iter_chunked = chunks
    context.__aenter__.return_value = response
    session = Mock()
    session.get.return_value = context

    async def check() -> None:
        with (
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
            patch.object(service, "_remote_token", return_value="read-only-token"),
        ):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                result = await client.get(
                    f"/api/workspace/erin/sevendays/map/worlds/save-one/{resource}",
                    headers={"If-None-Match": '"tile-one"'},
                )
            assert result.status_code == status
            assert session.get.call_args.kwargs["timeout"].sock_read == 15.0
            assert result.headers["etag"] == '"tile-one"'
            assert "x-yukibot-map-source" not in result.headers
            assert session.get.call_args.kwargs["headers"]["If-None-Match"] == '"tile-one"'
            assert result.content == (b"" if status == 304 else b"map response")
            context.__aexit__.assert_awaited_once()

    asyncio.run(check())


@pytest.mark.parametrize("suffix", [
    "/manifest", "/worlds/save-one/annotations", "/worlds/save-one/players", "/worlds/save-one/settings",
    "/worlds/save-one/tiles/index?zoom=4&min_x=0&max_x=1&min_y=0&max_y=1",
])
@pytest.mark.parametrize("error, status, detail", [
    (aiohttp.ClientConnectionError("Connection refused"), 503, "is temporarily unavailable"),
    (aiohttp.ConnectionTimeoutError("Connection timed out"), 504, "did not respond in time"),
])
def test_portal_map_reads_explain_node_outages(
    portal: Portal, suffix: str, error: Exception, status: int, detail: str,
) -> None:
    service, api = portal
    context = AsyncMock()
    context.__aenter__.side_effect = error
    session = Mock()
    session.get.return_value = context

    async def check() -> None:
        with (
            patch.object(service, "_remote_token", return_value="read-only-token"),
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
        ):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                response = await client.get(f"/api/workspace/erin/sevendays/map{suffix}")
        assert response.status_code == status
        assert response.json() == {"detail": f"Erin {detail}."}
        assert session.get.called

    asyncio.run(check())


@pytest.mark.parametrize("status", [500, 503])
def test_annotation_file_errors_do_not_block_other_node_reads(portal: Portal, status: int) -> None:
    service, api = portal
    error = AsyncMock(status=status)
    error.text.return_value = json.dumps({"detail": "Annotation file unavailable"})
    players = AsyncMock(status=200)
    players.json.return_value = {"players": [], "max_age_seconds": 0}
    context = AsyncMock()
    context.__aenter__.side_effect = [error, players]
    session = Mock()
    session.get.return_value = context

    async def check() -> None:
        with (
            patch.object(service, "_remote_token", return_value="read-only-token"),
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
        ):
            base = "/api/workspace/erin/sevendays/map/worlds/save-one"
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                assert (await client.get(f"{base}/annotations")).status_code == status
                assert (await client.get(f"{base}/players")).status_code == 200

    asyncio.run(check())


@pytest.mark.parametrize("suffix", ["/annotations", f"/annotations/{'a' * 32}/delete"])
@pytest.mark.parametrize("error, status, detail", [
    (None, 403, "Annotation change rejected"),
    (None, 404, "Annotation change rejected"),
    (None, 409, "Annotation change rejected"),
    (None, 503, "Annotation change rejected"),
    (aiohttp.ClientConnectionError("Connection refused"), 503,
     "Erin is temporarily unavailable. Check whether the change was applied before trying again."),
    (aiohttp.ConnectionTimeoutError("Connection timed out"), 504,
     "Erin did not respond in time. Check whether the change was applied before trying again."),
])
def test_portal_annotation_mutations_explain_node_errors(
    portal: Portal, suffix: str, error: Exception | None, status: int, detail: str,
) -> None:
    service, api = portal
    response = AsyncMock()
    response.status = status
    response.text.return_value = json.dumps({"detail": detail})
    context = AsyncMock()
    context.__aenter__.return_value = response
    context.__aenter__.side_effect = error
    session = Mock()
    session.request.return_value = context

    async def check() -> None:
        with (
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
            patch.object(service, "_remote_token", return_value="write-token"),
        ):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                payload = {"revision": 1} if suffix.endswith("/delete") else _draft().model_dump(mode="json")
                result = await client.post(f"/api/workspace/erin/sevendays/map/worlds/save-one{suffix}", json=payload)
        assert result.status_code == status
        assert result.json() == {"detail": detail}
        session.request.assert_called_once()
        if error is None:
            context.__aexit__.assert_awaited_once()
        else:
            context.__aexit__.assert_not_awaited()

    asyncio.run(check())


def test_portal_tile_route_does_not_forward_untrusted_query_parameters(portal: Portal) -> None:
    service, api = portal
    stream = AsyncMock(return_value=Response(b"tile", media_type="image/png"))

    async def check() -> None:
        with patch.object(service, "_remote_stream_response_async", stream):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                response = await client.get(
                    "/api/workspace/erin/sevendays/map/worlds/world/tiles/4/0_0.png"
                    "?revision=current&tile_rev=legacy&access_token=untrusted&extra=ignored"
                )
                assert response.status_code == 200 and response.content == b"tile"
        assert stream.await_args is not None
        assert stream.await_args.kwargs["query"] is None
        assert stream.await_args.kwargs["scopes"] == (NodeApiScope.MAP_READ,)

    asyncio.run(check())


def _draft(label: str = "Marker") -> MapAnnotationDraft:
    return MapAnnotationDraft(
        shape=MapAnnotationShape.MARKER, label=label, color_hex="#abcdef", points=(MapCoordinate(x=10, z=-5),),
    )


def test_concurrent_annotation_writes_are_retained(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world = _world(app)
    service = NodeMapService(_acl)
    with ThreadPoolExecutor(max_workers=8) as workers:
        records = list(workers.map(lambda i: service.change_annotation(app, world, 2, _draft(str(i))), range(32)))
    assert set(service.annotations(app, world, 2).annotations) == set(records)


@pytest.mark.parametrize("tile_name", ["2147483648_0.png", "0_-2147483649.png", "999999999999999999999_0.png"])
def test_out_of_range_tile_indexes_are_rejected(tmp_path: Path, tile_name: str) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world_id = _world(app)
    with pytest.raises(ValueError):
        app.map_provider.tile(world_id, 4, tile_name)


def test_annotation_http_ownership_revisions_and_save_changes(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    api = _node_map_api(app)
    base = f"/api/node/apps/{app.name}/map/worlds"
    world = _world(app)
    path = f"{base}/{world}/annotations"
    draft = _draft().model_dump(mode="json")

    async def check() -> None:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
            assert (await client.get(path)).json() == {"annotations": [], "can_create": False}
            assert (await client.post(path, json=draft)).status_code == 403
            client.headers["test-user"] = "2"
            for extra in ({"created_by_user_id": 4}, {"world_name": world}, {"revision": 1}):
                assert (await client.post(path, json={**draft, **extra})).status_code == 422
            result = await client.post(path, json=draft)
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            record = result.json()
            assert record["can_modify"] and record["created_by_name"] == "Player 2"
            assert record["revision"] == 1 and "created_by_user_id" not in record
            assert record["color_hex"] == "#ABCDEF"
            target = f"{path}/{record['annotation_id']}"
            edit = {"revision": 1, "draft": {**draft, "label": "New name"}}
            delete = {"revision": 1}
            client.headers["test-user"] = "3"
            listed = (await client.get(path)).json()
            assert listed["can_create"] and not listed["annotations"][0]["can_modify"]
            for action, data in (("edit", edit), ("delete", delete)):
                assert (await client.post(f"{target}/{action}", json=data)).status_code == 403
            client.headers["test-user"] = "2"
            edited = await client.post(f"{target}/edit", json=edit)
            assert edited.json() == {**record, "label": "New name", "revision": 2}
            client.headers["test-user"] = "4"
            assert (await client.post(f"{target}/edit", json=edit)).status_code == 412
            assert (await client.post(f"{target}/delete", json=delete)).status_code == 412
            edit["revision"] = 2
            edited = await client.post(f"{target}/edit", json=edit)
            assert edited.json()["created_by_name"] == "Player 2"
            assert edited.json()["revision"] == 3
            delete["revision"] = 3
            _configure(app, save="Replacement")
            _tiles(app)
            new = f"{base}/{_world(app)}/annotations"
            assert (await client.get(new)).json()["annotations"] == []
            assert (await client.get(path)).status_code == 404
            assert (await client.post(path, json=draft)).status_code == 404
            for selected in (path, new):
                url = f"{selected}/{record['annotation_id']}/delete"
                assert (await client.post(url, json=delete)).status_code == 404
            _configure(app)
            root.parent.rename(tmp_path / "old-save")
            _tiles(app)
            assert _world(app) == world
            assert (await client.get(path)).json()["annotations"] == [edited.json()]
            assert (await client.post(f"{target}/delete", json=delete)).status_code == 200
            assert (await client.get(path)).json()["annotations"] == []

    asyncio.run(check())


def test_v1_annotations_migrate_on_write_and_unknown_creators_require_admin(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world = _world(app)
    path = app.map_annotations_path
    path.parent.mkdir()
    entry = {
        **_draft().model_dump(mode="json"), "world_name": world, "annotation_id": "a" * 32,
        "created_at_unix_ms": 100, "label": "x" * 100,
    }
    other = {**entry, "world_name": "save-other", "annotation_id": "b" * 32, "created_by_user_id": 2}
    original = json.dumps({"version": 1, "annotations": [entry, other]})
    path.write_text(original)
    maps = NodeMapService(_acl)
    (ownerless,) = maps.annotations(app, world, 2).annotations
    assert not ownerless.can_modify and ownerless.revision == 1
    assert maps.annotations(app, world, 4).annotations[0].can_modify
    assert path.read_text() == original
    maps.change_annotation(app, world, 2, _draft())
    persisted = json.loads(path.read_text())
    assert persisted["version"] == 2 and len(persisted["annotations"]) == 3
    assert persisted["annotations"][1]["created_by_user_id"] == 2
    assert maps.annotations(app, world, 2).annotations[0] == ownerless


@pytest.mark.parametrize("data", [
    "{", '{"version":3,"annotations":[]}', '{"version":1,"annotations":[{}]}',
    '{"version":true,"annotations":[]}', '{"version":1.0,"annotations":[]}',
])
def test_invalid_annotation_data_is_never_overwritten(tmp_path: Path, data: str) -> None:
    app = _app(tmp_path)
    _tiles(app)
    path = app.map_annotations_path
    path.parent.mkdir()
    path.write_text(data)
    with pytest.raises(ValueError):
        NodeMapService(_acl).change_annotation(app, _world(app), 2, _draft())
    assert path.read_text() == data


@pytest.mark.parametrize("change", ["missing_revision", "duplicate_id", "negative_timestamp", "blank_author", "blank_world"])
def test_invalid_v2_records_block_writes(tmp_path: Path, change: str) -> None:
    app = _app(tmp_path)
    _tiles(app)
    service = NodeMapService(_acl)
    world = _world(app)
    service.change_annotation(app, world, 2, _draft())
    path = app.map_annotations_path
    document = json.loads(path.read_bytes())
    records = document["annotations"]
    if change == "missing_revision":
        del records[0]["revision"]
    elif change == "duplicate_id":
        records.append(records[0])
    elif change == "negative_timestamp":
        records[0]["created_at_unix_ms"] = -1
    elif change == "blank_author":
        records[0]["created_by_name"] = " "
    else:
        records[0]["world_name"] = " "
    invalid = json.dumps(document)
    path.write_text(invalid)
    with pytest.raises(ValueError):
        service.change_annotation(app, world, 2, _draft())
    assert path.read_text() == invalid


@pytest.mark.skipif(os.name == "nt", reason="Windows ctime records file creation.")
def test_in_place_edits_preserving_size_and_mtime_invalidate_map_caches(tmp_path: Path) -> None:
    def replace(path: Path, before: bytes, after: bytes) -> None:
        info = path.stat()
        data = path.read_bytes()
        assert before in data and len(before) == len(after)
        path.write_bytes(data.replace(before, after))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

    app = _app(tmp_path)
    root = _tiles(app)
    world = _world(app)
    service = NodeMapService(_acl)
    service.change_annotation(app, world, 2, _draft("Before"))
    assert service.annotations(app, world, 2).annotations[0].label == "Before"
    _, etag = app.map_provider.tile(world, 4, "-2_-4.png")
    time.sleep(0.01)
    replace(app.map_annotations_path, b"Before", b"Edited")
    assert service.annotations(app, world, 2).annotations[0].label == "Edited"
    replacement = _png((80, 121, 80, 255))
    replace(root / "4" / "-2" / "3.png", _png(), replacement)
    assert app.map_provider.tile(world, 4, "-2_-4.png", etag)[0] == replacement
    replace(app.directory / "serverconfig.xml", b"The Leg", b"The Log")
    assert app.map_provider.manifest().worlds == ()


@pytest.mark.parametrize("change", [
    {"points": []}, {"points": [{"x": True, "z": 0}]}, {"points": [{"x": "1", "z": 0}]},
    {"points": [{"x": float("inf"), "z": 0}]}, {"color_hex": "red"}, {"shape": "polyline"},
    {"points": [{"x": 1e25, "z": 0}]}, {"label": "   "}, {"label": "x" * 81}, {"shape": "polyline", "points": [{"x": 0, "z": 1}] * 4097},
])
def test_annotation_input_is_bounded_and_strict(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        MapAnnotationDraft.model_validate({**_draft().model_dump(), **change})


def test_map_replacement_invalidates_the_terrain_index_before_expiry(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    provider = app.map_provider
    world = _world(app)
    area = MapTileRange(zoom=4, min_x=-2, max_x=-2, min_y=-4, max_y=-4)
    _, etag = provider.viewport(world, area)
    root.parent.rename(tmp_path / "old-save")
    _tiles(app)
    content, updated = provider.viewport(world, area, etag)
    assert content and updated != etag


def test_save_link_cannot_select_an_unconfigured_save(tmp_path: Path) -> None:
    app = _app(tmp_path)
    root = _tiles(app)
    outside = tmp_path / "outside"
    root.parent.rename(outside)
    root.parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="links"):
        app.map_provider.manifest()


@pytest.mark.parametrize("switch_save", [False, True])
def test_annotation_commit_rechecks_selected_save_and_file(tmp_path: Path, switch_save: bool) -> None:
    app = _app(tmp_path)
    _tiles(app)
    world = _world(app)
    service = NodeMapService(_acl)
    service.change_annotation(app, world, 2, _draft())
    original = app.map_annotations_path.read_bytes()
    external = b'{"version":2,"annotations":[]}'

    def race(path: Path, contents: bytes, *, private: bool, before_replace: Callable[[], None]) -> None:
        if switch_save:
            _configure(app, save="Different")
        else:
            path.write_bytes(external)
        atomic_write_bytes(path, contents, private=private, before_replace=before_replace)

    with patch("node_api.map_service.atomic_write_bytes", side_effect=race):
        with pytest.raises(FileNotFoundError if switch_save else HTTPException) as failure:
            service.change_annotation(app, world, 2, _draft("Should not persist"))
    if not switch_save:
        assert isinstance(failure.value, HTTPException) and failure.value.status_code == 412
    assert app.map_annotations_path.read_bytes() == (original if switch_save else external)


def test_node_map_writes_limit_both_fixed_and_streamed_bodies(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    api = _node_map_api(app)
    api.add_middleware(NodeApiRequestBodyLimitMiddleware, api_prefix="/api/node", max_bytes=1024**3)
    path = f"/api/node/apps/{app.name}/map/worlds/{_world(app)}/annotations"
    body = b" " * MAX_JSON_FORM_BYTES

    async def chunks() -> AsyncIterator[bytes]:
        yield body
        yield b" "

    async def check() -> None:
        headers = {"Content-Type": "application/json", "test-user": "2"}
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test", headers=headers) as client:
            for content in (body + b" ", chunks()):
                assert (await client.post(path, content=content)).status_code == 413
        assert not app.map_annotations_path.exists()

    asyncio.run(check())


def test_node_map_grants_enforce_current_actor_level(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _tiles(app)
    api = _node_map_api(app)
    path = f"/api/node/apps/{app.name}/map/worlds/{_world(app)}/annotations"
    secret = "local-map-tests"

    def headers(actor: int) -> dict[str, str]:
        token = issue_node_token(secret=secret, grant=NodeAccessGrant(
            node="erin", app=app.name, subject=f"web:{actor}", expires_at=int(time.time()) + 60,
            scopes=frozenset({NodeApiScope.MAP_READ, NodeApiScope.MAP_WRITE}),
        ))
        return {"Authorization": f"Bearer {token}"}

    async def check() -> None:
        draft = _draft().model_dump(mode="json")
        with patch("node_api.request_auth.config.MOD_WEB_SERVER", token_secret=secret):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                assert (await client.get(path, headers=headers(0))).status_code == 403
                assert (await client.post(path, headers=headers(1), json=draft)).status_code == 403
                assert (await client.post(path, headers=headers(2), json=draft)).status_code == 200
                assert (await client.get(path, headers=headers(3))).json()["annotations"][0]["can_modify"] is False

    asyncio.run(check())


def test_workspace_checks_origin_and_rejects_invalid_viewports_before_node_io() -> None:
    service = ModWebService()
    api = _portal_map_api(service)
    base = "/api/workspace/erin/sevendays/map/worlds/save-one"

    async def check() -> None:
        with patch.object(service, "workspace_access", new_callable=AsyncMock) as access:
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client:
                response = await client.post(
                    f"{base}/annotations", headers={"Origin": "https://other.test"}, json=_draft().model_dump(mode="json"),
                )
                assert response.status_code == 403
                invalid = await client.get(f"{base}/tiles/index?zoom=4&min_x=0&max_x=4096&min_y=0&max_y=0")
                assert invalid.status_code == 422
                assert (await client.get(f"{base}/tiles/4/bad.png")).status_code == 422
            access.assert_not_awaited()

    asyncio.run(check())


def test_workspace_forwards_typed_world_operations_to_the_node(tmp_path: Path, portal: Portal) -> None:
    service, api = portal
    app = _app(tmp_path)
    _tiles(app)
    node_api = _node_map_api(app)
    base = f"/api/workspace/erin/{app.name}/map"

    async def check() -> None:
        async with (
            AsyncClient(transport=ASGITransport(app=node_api), base_url="http://node.test") as node,
            AsyncClient(transport=ASGITransport(app=api), base_url="http://map.test") as client,
        ):
            async def forward(
                *, method: str, path: str, json_payload: dict[str, object] | None, scopes: tuple[NodeApiScope, ...],
                **_: object,
            ) -> dict[str, object]:
                scope = NodeApiScope.MAP_READ if method == "GET" else NodeApiScope.MAP_WRITE
                assert scopes == (scope,)
                response = await node.request(method, f"/api/node{path}", json=json_payload, headers={"test-user": "2"})
                response.raise_for_status()
                return response.json()

            with patch.object(service, "_remote_json_async", side_effect=forward):
                manifest = await client.get(f"{base}/manifest")
                assert manifest.json()["initial_world_name"] == _world(app)
                world = f"{base}/worlds/{_world(app)}"
                for suffix in ("settings", "players", "annotations"):
                    result = await client.get(f"{world}/{suffix}")
                    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
                path = f"{world}/annotations"
                response = await client.post(path, json=_draft().model_dump(mode="json"))
                created = response.json()
                url = f"{path}/{created['annotation_id']}"
                update = {"revision": created["revision"], "draft": _draft("Edited").model_dump(mode="json")}
                edited = (await client.post(f"{url}/edit", json=update)).json()
                assert edited["label"] == "Edited"
                assert (await client.get(path)).json()["annotations"] == [edited]
                assert (await client.post(f"{url}/delete", json={"revision": edited["revision"]})).status_code == 200
                assert (await client.get(path)).json()["annotations"] == []

    asyncio.run(check())
