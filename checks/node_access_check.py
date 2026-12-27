from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest

from _json_data import decode_json
from _security import Power_Level
from apps._config import ClientPackRelease
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.request_auth import CANONICAL_APP_HEADER, UNKNOWN_APP_ID
from node_auth import NodeApiScope
from web_dash.node_access import HttpNodeAppAccess, node_app_entries
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink


@pytest.fixture
def node() -> ModWebNodeLink:
    return ModWebNodeLink(
        node_name="test",
        label="Test",
        url="/mod-web/nodes/test",
        api_base_url="https://node.invalid/api/node",
        api_url="/api/node-proxy/test/apps",
        is_current=False,
    )


@pytest.fixture
def user() -> ModWebUser:
    return ModWebUser(
        discord_id=42, username="tester", global_name=None, avatar_hash=None
    )


@pytest.fixture
def legacy_entry() -> dict[str, object]:
    return {
        "name": "minecraft_alpha",
        "friendly": "Minecraft Alpha",
        "node": "test",
        "supports_mods": True,
    }


def test_entry_preserves_legacy_defaults_and_ignores_future_fields(
    legacy_entry: dict[str, object],
) -> None:
    entry = NodeAppEntry.from_mapping(
        {**legacy_entry, "future_capability": {"enabled": True}}
    )
    assert not entry.running
    assert entry.enabled
    assert not entry.supports_configs
    assert entry.steam_update_supported
    assert not entry.supports_map
    assert entry.config_read_level is Power_Level.sudo
    assert entry.config_write_level is Power_Level.root
    assert entry.save_write_level is Power_Level.sudo
    assert (
        entry.lifecycle_notice_started
        and entry.lifecycle_notice_stopped
        and entry.lifecycle_notice_crashed
    )
    payload = decode_json(json.dumps(entry.to_mapping()))
    assert isinstance(payload, dict)
    assert NodeAppEntry.from_mapping(payload) == entry


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("running", 0),
        ("enabled", "true"),
        ("supports_mods", None),
        ("steam_update_supported", "false"),
        ("supports_map", 1),
        ("player_count", True),
        ("player_capacity", "8"),
        ("scope", " "),
        ("config_read_level", True),
        ("config_write_level", "unknown"),
        ("connected_player_names", "Alice"),
        ("connected_player_names", [" "]),
        ("client_pack_releases", {}),
        ("client_pack_file_previews", [None]),
        ("activity_providers", [False]),
        ("notes", 123),
        ("update_progress", []),
        ("update_progress", {"label": "Update", "percent": 101}),
        ("runtime_fault", False),
        ("relay_notice_progress", True),
        ("relay_advancement_term", "advancements"),
        ("join_direct_ip_address", "127.0.0.1:25565"),
    ],
)
def test_entry_rejects_invalid_wire_types_and_inconsistent_metadata(
    legacy_entry: dict[str, object],
    field: str,
    invalid: object,
) -> None:
    with pytest.raises(ValueError):
        NodeAppEntry.from_mapping({**legacy_entry, field: invalid})


def test_entry_upgrades_old_release_and_keeps_public_maps_separate(
    legacy_entry: dict[str, object],
) -> None:
    payload = {
        **legacy_entry,
        "map_url": "https://node.invalid/map",
        "supports_map": False,
        "client_pack_published_version": "1",
        "client_pack_published_changelog": "Initial release",
    }
    entry = NodeAppEntry.from_mapping(payload)
    assert not entry.supports_map
    assert entry.client_pack_releases == (
        ClientPackRelease(version="1", changelog="Initial release"),
    )
    assert NodeAppEntry.from_mapping(entry.to_mapping()) == entry
    duplicate_releases = [entry.client_pack_releases[0].model_dump(mode="json")] * 2
    with pytest.raises(ValueError, match="unique"):
        NodeAppEntry.from_mapping(
            {**payload, "client_pack_releases": duplicate_releases}
        )


def test_http_entry_falls_back_only_for_older_nodes(
    node: ModWebNodeLink,
    user: ModWebUser,
    legacy_entry: dict[str, object],
) -> None:
    service = ModWebService()
    missing_endpoint = NodeHttpError(
        url="https://node.invalid", status_code=404, detail="Missing route"
    )
    reader = AsyncMock(side_effect=[missing_endpoint, {"apps": [legacy_entry]}])
    with patch.object(service, "_remote_json_async", reader):
        access = HttpNodeAppAccess(
            reader=service, node=node, app_name="minecraft_alpha", user=user
        )
        entry = asyncio.run(access.entry())
    assert entry.name == "minecraft_alpha"
    assert reader.await_count == 2
    assert reader.await_args is not None
    assert reader.await_args.kwargs == {
        "node": node,
        "app_name": None,
        "path": "/apps",
        "scopes": (NodeApiScope.APPS_READ,),
        "user": user,
    }
    reader = AsyncMock(
        side_effect=NodeHttpError(
            url="https://node.invalid", status_code=403, detail="Forbidden"
        )
    )
    with (
        patch.object(service, "_remote_json_async", reader),
        pytest.raises(NodeHttpError),
    ):
        asyncio.run(
            HttpNodeAppAccess(
                reader=service, node=node, app_name=entry.name, user=user
            ).entry()
        )
    assert reader.await_count == 1


def test_http_entry_rejects_aliases_even_on_older_nodes(
    node: ModWebNodeLink, user: ModWebUser, legacy_entry: dict[str, object],
) -> None:
    service = ModWebService()
    alias = HttpNodeAppAccess(reader=service, node=node, app_name="MINECRAFT_ALPHA", user=user)
    missing = NodeHttpError(url="node", status_code=404, detail="Missing route")
    rejected = NodeHttpError(url="node", status_code=404, detail=UNKNOWN_APP_ID)
    for replies in ([legacy_entry], [missing, {"apps": [legacy_entry]}], [rejected]):
        with (
            patch.object(service, "_remote_json_async", side_effect=replies) as read,
            pytest.raises(NodeHttpError) as error,
        ):
            asyncio.run(alias.entry())
        assert error.value.status_code == 404 and error.value.detail == UNKNOWN_APP_ID
        assert read.await_count == len(replies)


def test_http_entry_quotes_names_and_keeps_transport_metadata(
    node: ModWebNodeLink,
    user: ModWebUser,
    legacy_entry: dict[str, object],
) -> None:
    service = ModWebService()
    payload = {
        **legacy_entry,
        "name": "app /+?",
        "rcon_requires_online_players": False,
        "client_pack_file_previews": [
            {"path": "config/test.cfg", "display_name": "Test", "content_text": "x=1"}
        ],
    }
    reader = AsyncMock(return_value=payload)
    with patch.object(service, "_remote_json_async", reader):
        entry = asyncio.run(
            HttpNodeAppAccess(
                reader=service, node=node, app_name="app /+?", user=user
            ).entry()
        )
    assert entry.rcon_requires_online_players is False
    assert entry.client_pack_file_previews[0].content_text == "x=1"
    assert reader.await_args is not None
    assert reader.await_args.kwargs["path"] == "/apps/app%20%2F%2B%3F"
    assert reader.await_args.kwargs["scopes"] == (NodeApiScope.APPS_READ,)


@pytest.mark.parametrize(
    "payload", [{}, {"apps": {}}, {"apps": [None]}, {"apps": [{"name": "bad"}]}]
)
def test_app_list_rejects_malformed_entries(payload: Mapping[str, object]) -> None:
    with pytest.raises((RuntimeError, ValueError)):
        node_app_entries(payload)


def test_app_list_sorts_without_discarding_entries(
    legacy_entry: dict[str, object],
) -> None:
    alpha = NodeAppEntry.from_mapping(legacy_entry)
    beta = replace(alpha, name="beta", friendly="beta")
    assert node_app_entries({"apps": [beta.to_mapping(), alpha.to_mapping()]}) == (
        beta,
        alpha,
    )


def test_transport_reuses_and_closes_separate_http_and_websocket_pools() -> None:
    async def exercise() -> None:
        service = ModWebService()
        try:
            http = await service._remote_http_client()
            websocket = await service._remote_websocket_client()
            assert http is await service._remote_http_client()
            assert websocket is await service._remote_websocket_client()
            assert http is not websocket
            assert CANONICAL_APP_HEADER in http.headers and CANONICAL_APP_HEADER in websocket.headers
        finally:
            await service._close_remote_http_client()
        assert http.closed and websocket.closed
        await service._close_remote_http_client()

    asyncio.run(exercise())


def test_transport_does_not_retry_mutations_or_block_them_on_read_circuits(
    node: ModWebNodeLink,
    user: ModWebUser,
) -> None:
    async def exercise() -> None:
        service = ModWebService()
        service._node_transport.record_failure(node)
        failed = AsyncMock(__aenter__=AsyncMock(side_effect=aiohttp.SocketTimeoutError("timeout")))
        request = Mock(return_value=failed)
        get = Mock()
        session = Mock(request=request, get=get)
        with (
            patch.object(
                service, "_remote_http_client", AsyncMock(return_value=session)
            ),
            patch.object(service, "_remote_token", return_value="token"),
        ):
            with pytest.raises(RuntimeError, match="Remote node request failed"):
                await service._remote_json_async(
                    node=node,
                    app_name="test",
                    path="/apps/test/mods",
                    scopes=(NodeApiScope.MODS_WRITE,),
                    user=user,
                    method="POST",
                    json_payload={"enabled": True},
                )
        request.assert_called_once()
        get.assert_not_called()

    asyncio.run(exercise())


@pytest.mark.parametrize("transition_state", [b"starting", bytearray(b"none"), True, 0])
def test_entry_rejects_non_string_transition_states(
    legacy_entry: dict[str, object],
    transition_state: object,
) -> None:
    with pytest.raises(ValueError, match="transition_state"):
        NodeAppEntry.from_mapping(
            {**legacy_entry, "transition_state": transition_state}
        )


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
def test_transport_closes_websocket_pool_when_http_close_fails(
    error_type: type[BaseException],
) -> None:
    async def exercise() -> None:
        service = ModWebService()
        http = await service._remote_http_client()
        websocket = await service._remote_websocket_client()
        try:
            with patch.object(
                http, "close", AsyncMock(side_effect=error_type("close failed"))
            ):
                with pytest.raises(error_type, match="close failed"):
                    await service._close_remote_http_client()
            assert websocket.closed
        finally:
            await http.close()
            await websocket.close()

    asyncio.run(exercise())


def test_shutdown_closes_pools_when_another_resource_fails() -> None:
    async def exercise() -> None:
        service = ModWebService()
        http = await service._remote_http_client()
        websocket = await service._remote_websocket_client()
        try:
            target, name = service._remote_app_state_broker, "close"
            with patch.object(
                target, name, AsyncMock(side_effect=RuntimeError("shutdown failed"))
            ):
                with pytest.raises(RuntimeError, match="shutdown failed"):
                    await service._on_shutdown()
            assert http.closed and websocket.closed
        finally:
            await http.close()
            await websocket.close()

    asyncio.run(exercise())
