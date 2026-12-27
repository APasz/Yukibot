"""Names workspace permissions, transport validation and archive streaming."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from _security import Power_Level
from apps._names import NameGroup, NameGroupError, NodeNameGroups
from checks.storage_helpers import name_group
from checks.workspace_shell_check import BASE, NODE, USER, _workspace_acl
from mod_web_auth import ModWebAuthService
from node_api.app_state import NodeAppEntry
from node_auth import NodeApiScope
from web_api.browser import MAX_BROWSER_JSON_BYTES, BrowserBodyLimitMiddleware
from web_api.name_routes import create_name_router
from web_api.workspace_shell import WorkspaceNames
from web_dash.node_transport import NodeHttpError
from web_dash.routes import _ModWebGZipMiddleware
from web_dash.service import ModWebService
from web_dash.workspace import workspace_tabs

_PATH = f"{BASE}/names"
_ENTRY = NodeAppEntry(
    name="example", friendly="Example", node=NODE.node_name, scope="sevendays", enabled=True, running=False,
    supports_mods=True, supports_configs=True, supports_names=True,
    config_read_level=Power_Level.user, config_write_level=Power_Level.sudo,
)


def test_names_tab_requires_a_readable_group_or_client_archive() -> None:
    minecraft = replace(_ENTRY, scope="minecraft")
    assert "names" not in {tab.id for tab in workspace_tabs(minecraft, Power_Level.visitor)}
    assert "names" in {tab.id for tab in workspace_tabs(minecraft, Power_Level.user)}
    assert "names" in {tab.id for tab in workspace_tabs(_ENTRY, Power_Level.visitor)}


@contextmanager
def _portal(service: ModWebService) -> Iterator[TestClient]:
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.add_middleware(_ModWebGZipMiddleware, minimum_size=1)
    api.include_router(create_name_router(service))
    with (
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=USER),
        patch.object(service, "_remote_node_link", return_value=NODE),
        TestClient(api) as client,
    ):
        yield client


def test_names_catalogue_and_archive_have_independent_permissions() -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    group = name_group("eko:custom", "Eko", ("Alice", "Alice"))
    broken = NameGroupError(group_id="rebirth:one", label="One", source_path="Config/blocks.xml", load_error="Missing")
    listing = NodeNameGroups(groups=(group, broken)).model_dump(mode="json")
    archive = Response(
        b"part", status_code=206, media_type="application/zip",
        headers={"Content-Range": "bytes 1-4/5", "ETag": '"saved"'},
    )
    with (
        _portal(service) as client,
        patch.object(service._auth, "current_user", return_value=None) as viewer,
        patch.object(service, "_remote_app_entry_async", AsyncMock(return_value=_ENTRY)) as entry,
        patch.object(service, "_remote_json_async", AsyncMock(return_value=listing)) as read,
        patch.object(service, "_remote_stream_response_async", AsyncMock(return_value=archive)) as download,
    ):
        assert client.get(_PATH).status_code == 401
        assert client.get(f"{_PATH}/download").status_code == 401
        viewer.return_value = USER
        response = client.get(_PATH).raise_for_status()
        assert response.headers["cache-control"] == "no-store"
        state = WorkspaceNames.model_validate_json(response.content)
        assert not state.groups and not state.can_read and not state.can_write
        assert state.download_filename == "example-names.zip"
        entry.assert_awaited_once_with(NODE, "example", USER, properties_only=True)
        read.assert_not_called()

        headers = {"Range": "bytes=1-", "If-Range": '"saved"'}
        result = client.get(f"{_PATH}/download", headers=headers)
        assert result.status_code == 206 and result.content == b"part"
        assert "content-encoding" not in result.headers and result.headers["etag"] == '"saved"'
        args = download.call_args.kwargs
        assert args["path"] == "/apps/example/names/download" and args["scopes"] == (NodeApiScope.MODS_DOWNLOAD,)
        assert all(args["request"].headers[key] == value for key, value in headers.items())
        read.assert_not_called()

        acl._roles[USER.discord_id] = Power_Level.user
        state = WorkspaceNames.model_validate_json(client.get(_PATH).raise_for_status().content)
        assert state.groups == (group, broken) and state.can_read and not state.can_write
        read.assert_awaited_once_with(
            node=NODE, app_name="example", user=USER, scopes=(NodeApiScope.CONFIGS_READ,), path="/apps/example/names",
        )
        acl._roles[USER.discord_id] = Power_Level.sudo
        entry.return_value = replace(_ENTRY, scope="minecraft")
        state = WorkspaceNames.model_validate_json(client.get(_PATH).raise_for_status().content)
        assert state.download_filename is None and state.can_write
        read.return_value = {"groups": [{"group_id": "bad"}]}
        assert client.get(_PATH).status_code == 502
        read.return_value = {"groups": None}
        assert client.get(_PATH).status_code == 404
        entry.return_value = replace(_ENTRY, supports_names=False)
        read.reset_mock()
        assert client.get(_PATH).status_code == 404
        read.assert_not_called()


def test_names_save_rejects_an_entry_for_a_different_app_before_writing() -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    acl._roles[USER.discord_id] = Power_Level.sudo
    wrong_app = replace(_ENTRY, name="other").to_mapping()
    with (
        _portal(service) as client,
        patch.object(service, "_remote_json_async", return_value=wrong_app) as send,
    ):
        edit = {"names": ["Alex"], "expected_revision": "b" * 64}
        assert client.put(f"{_PATH}/villagernames:custom", json=edit).status_code == 404
        send.assert_awaited_once()


def test_names_save_authorises_each_request_and_accepts_only_the_returned_group() -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    saved = name_group("villagernames:custom", "Villagers", ("Smith Alex", "Smith Alex"), supports_commas=False)
    url = f"{_PATH}/{saved.group_id}"
    edit = {"names": ["Smith, Alex", "Smith, Alex"], "expected_revision": "b" * 64}
    payload = saved.model_dump(mode="json") | {"warning": "Check the pack."}
    with (
        _portal(service) as client,
        patch.object(service, "_remote_app_entry_async", AsyncMock(return_value=replace(_ENTRY, scope="minecraft"))) as entry,
        patch.object(service, "_remote_json_async", AsyncMock(return_value=payload)) as send,
    ):
        assert client.put(url, json=edit, headers={"Origin": "https://other.invalid"}).status_code == 403
        assert client.put(url, json=edit | {"expected_revision": "bad"}).status_code == 422
        assert client.put(url, json=edit | {"names": [123]}).status_code == 422
        assert client.put(url, json=edit | {"can_write": True}).status_code == 422
        assert client.put(url, content=b"x" * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413
        entry.assert_not_called()
        assert client.put(url, json=edit).status_code == 403
        send.assert_not_called()
        acl._roles[USER.discord_id] = Power_Level.sudo
        result = client.put(url, json=edit).raise_for_status()
        assert result.headers["cache-control"] == "no-store"
        group = NameGroup.model_validate_json(result.content)
        assert group.names == saved.names and group.revision == saved.revision and group.warning == "Check the pack."
        send.assert_awaited_once_with(
            node=NODE, app_name="example", user=USER, scopes=(NodeApiScope.CONFIGS_WRITE,),
            path="/apps/example/names/villagernames%3Acustom", method="PUT", json_payload=edit, passthrough_errors=True,
        )
        send.return_value = payload | {"group_id": "unrelated"}
        assert client.put(url, json=edit).status_code == 502
        send.side_effect = NodeHttpError(url="node", status_code=409, detail="Changed")
        assert client.put(url, json=edit).status_code == 409
        acl._roles[USER.discord_id] = Power_Level.user
        assert client.put(url, json=edit).status_code == 403
