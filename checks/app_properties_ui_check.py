"""Properties API boundaries shared by the editor and migration wizard."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _security import Power_Level
from apps._config import AppResourcePointProfile
from apps._profile_models import ProfileInventory, NativePlatform
from apps._steam import SteamGameServerLoginTokenStatus
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppDetailsRequest,
    NodeAppEntry,
    NodeAppMutationAction,
    NodeAppMutationResult,
    NodeAppResourcePointSummary,
    NodeAppTokenRequest,
)
from node_auth import NodeApiScope
from web_api.properties_routes import create_properties_router
from web_api.workspace_shell import PropertyConfiguration, PropertySnapshot
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

BASE = "/api/workspace/erin/example"
PROPERTIES = BASE + "/properties"
ACTIONS = BASE + "/actions"
PROFILES = BASE + "/profiles"
NODE = ModWebNodeLink("erin", "Erin", "/", "/", "/", False)
USER = ModWebUser(42, "Tester", None, None)
ENTRY = NodeAppEntry(
    name="example",
    node="erin",
    friendly="Example",
    scope="sevendays",
    running=False,
    enabled=True,
    supports_mods=False,
    supports_configs=True,
    resource_points=NodeAppResourcePointSummary(3, 3, 5, 8, True),
    relay_notice_player_session=False,
    save_write_level=Power_Level.sudo,
    config_write_level=Power_Level.root,
    activity_providers=(
        NodeAppActivityProviderEntry("time", "Game time", True),
        NodeAppActivityProviderEntry("day", "Day", False),
    ),
    steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(251570, True),
)


@dataclass
class Editor:
    client: TestClient
    read: AsyncMock
    mutate: AsyncMock
    profiles: AsyncMock
    level: Power_Level = Power_Level.sudo

    def configuration(self) -> PropertyConfiguration:
        response = self.client.get(PROPERTIES)
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        return PropertyConfiguration.model_validate_json(response.content)


@pytest.fixture
def editor() -> Iterator[Editor]:
    service = ModWebService()
    app = FastAPI()
    app.include_router(create_properties_router(service))
    result = NodeAppMutationResult(
        "example",
        "Example",
        "erin",
        NodeAppMutationAction.UPDATE_DETAILS,
        "Updated",
        None,
    )
    with (
        TestClient(app) as client,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(return_value=ENTRY)) as read,
        patch.object(service, "_remote_app_mutation_async", new=AsyncMock(return_value=result)) as mutate,
        patch.object(service, "_remote_json_async", new=AsyncMock()) as profiles,
        patch.object(service, "_backend") as backend,
        patch.object(service, "_user_has_level", side_effect=lambda user, level: level <= fixture.level),
        patch.object(service, "_user_level", side_effect=lambda user: fixture.level),
    ):
        fixture = Editor(client, read, mutate, profiles)
        auth, acl = backend.auth, backend.acl
        auth.enabled = True
        auth.current_user.return_value = USER
        acl.can.side_effect = lambda user_id, level: level <= fixture.level
        acl.level_of.side_effect = lambda user_id: fixture.level
        yield fixture


def test_save_normalises_values_and_preserves_capabilities(editor: Editor) -> None:
    config = editor.configuration()
    editor.read.assert_awaited_once_with(NODE, "example", USER, properties_only=True)
    assert config.values.startup_cpu_points is None
    assert config.values.startup_ram_points == 8
    assert config.token and config.token.configured and not config.token.can_edit
    assert not config.can_delete and not config.can_migrate
    values = config.values.model_dump() | {
        "friendly_name": "  Draft  ",
        "notes": "  Details  ",
        "startup_cpu_points": 0,
        "startup_ram_points": 5,
    }
    response = editor.client.put(PROPERTIES, json={"revision": config.revision, "values": values})
    assert response.status_code == 200
    saved = PropertySnapshot.model_validate_json(response.content)
    assert saved.revision == saved.values.revision != config.revision
    mutation = editor.mutate.await_args.args[2]
    assert isinstance(mutation, NodeAppDetailsRequest)
    assert mutation.to_request_payload()["expected_revision"] == config.revision
    assert mutation.revision == saved.revision
    assert mutation.friendly_name == "Draft" and mutation.notes == "Details"
    assert mutation.startup_cpu_points == saved.values.startup_cpu_points == 0
    assert mutation.startup_ram_points is saved.values.startup_ram_points is None
    assert mutation.steam_update_enabled is None
    assert mutation.steam_update_selected_branch is None
    assert mutation.relay_notice_player_session is False
    assert mutation.relay_notice_player_death is None
    assert mutation.disabled_activity_provider_ids == ("day",)


@pytest.mark.parametrize("cpu,ram", [(0, None), (None, 0), (0, 0), (None, None)])
def test_zero_overrides_round_trip_when_running_points_are_zero(
    editor: Editor, cpu: int | None, ram: int | None
) -> None:
    config = editor.configuration()
    values = config.values.model_dump() | {
        "running_cpu_points": 0,
        "running_ram_points": 0,
        "startup_cpu_points": cpu,
        "startup_ram_points": ram,
    }
    response = editor.client.put(PROPERTIES, json={"revision": config.revision, "values": values})
    assert response.status_code == 200
    saved = PropertySnapshot.model_validate_json(response.content)
    mutation = editor.mutate.await_args.args[2]
    assert isinstance(mutation, NodeAppDetailsRequest)
    stored = mutation.resource_points().model_dump_json(exclude_none=True)
    profile = AppResourcePointProfile.model_validate_json(stored)
    assert (profile.startup_cpu_override, profile.startup_ram_override) == (cpu, ram)
    points = NodeAppResourcePointSummary.from_profile(profile)
    editor.read.return_value = replace(
        ENTRY, resource_points=NodeAppResourcePointSummary.from_mapping(points.to_mapping())
    )
    reopened = editor.configuration()
    assert reopened.revision == saved.revision
    assert (reopened.values.startup_cpu_points, reopened.values.startup_ram_points) == (cpu, ram)


def test_saving_unrelated_fields_preserves_explicit_zero_startup_points(editor: Editor) -> None:
    editor.read.return_value = replace(ENTRY, resource_points=NodeAppResourcePointSummary(3, 0, 5, 0, True))
    config = editor.configuration()
    assert config.values.startup_cpu_points == config.values.startup_ram_points == 0
    edit = {"revision": config.revision, "values": config.values.model_dump() | {"notes": "New notes"}}
    with patch("web_dash.app_properties.title_fonts") as fonts:
        response = editor.client.put(PROPERTIES, json=edit)
    fonts.assert_not_called()
    assert response.status_code == 200
    mutation = editor.mutate.await_args.args[2]
    assert isinstance(mutation, NodeAppDetailsRequest)
    assert mutation.startup_cpu_points == mutation.startup_ram_points == 0


@pytest.mark.parametrize(
    "field,invalid",
    (
        ("steam_update_enabled", True),
        ("steam_update_selected_branch", "public"),
        ("friendly_name", "   "),
        ("friendly_name", "a" * 81),
        ("running_cpu_points", ""),
        ("running_ram_points", 1.5),
        ("startup_cpu_points", -1),
        ("startup_ram_points", "bad"),
        ("relay_notice_player_death", False),
        ("relay_notice_player_session", None),
        ("title_font_preset", "unknown"),
        ("disabled_activity_provider_ids", ["unknown"]),
    ),
)
def test_reject_invalid_or_unsupported_fields(editor: Editor, field: str, invalid: object) -> None:
    config = editor.configuration()
    response = editor.client.put(
        PROPERTIES,
        json={
            "revision": config.revision,
            "values": config.values.model_dump() | {field: invalid},
        },
    )
    assert response.status_code == 422
    editor.mutate.assert_not_awaited()


@pytest.mark.parametrize("field", ["notes", "startup_cpu_points", "startup_ram_points"])
def test_incomplete_edit_cannot_silently_clear_a_value(editor: Editor, field: str) -> None:
    editor.read.return_value = replace(
        ENTRY, notes="Keep", resource_points=NodeAppResourcePointSummary(3, 0, 5, 8, True)
    )
    config = editor.configuration()
    values = config.values.model_dump(exclude={field})
    edit = {"revision": config.revision, "values": values}
    assert editor.client.put(PROPERTIES, json=edit).status_code == 422
    editor.mutate.assert_not_awaited()
    values[field] = None
    assert editor.client.put(PROPERTIES, json=edit).status_code == 200
    assert getattr(editor.mutate.await_args.args[2], field) is None


def test_stale_and_cross_origin_edits_do_not_write(editor: Editor) -> None:
    config = editor.configuration()
    edit = {"values": config.values.model_dump(), "revision": config.revision}
    assert editor.client.put(PROPERTIES, json=edit, headers={"origin": "https://example.org"}).status_code == 403
    editor.read.return_value = replace(ENTRY, notes="Changed elsewhere")
    assert editor.client.put(PROPERTIES, json=edit).status_code == 412
    editor.mutate.assert_not_awaited()


@pytest.mark.parametrize(
    "action", ["delete", "clear_steam_game_server_login_token", "set_steam_game_server_login_token"]
)
def test_permissions_are_checked_on_every_action(editor: Editor, action: str) -> None:
    body = {"action": action}
    if action == "set_steam_game_server_login_token":
        body["token"] = "test-value"
    assert editor.client.post(ACTIONS, json=body).status_code == 403
    editor.mutate.assert_not_awaited()
    editor.level = Power_Level.root
    assert editor.client.post(ACTIONS, json=body).status_code == 200
    assert editor.mutate.await_args.args[2].action.value == action
    editor.level = Power_Level.user
    assert editor.client.get(PROPERTIES).status_code == 403


@pytest.mark.parametrize("action", ["invalid", "delete", "set_steam_game_server_login_token"])
def test_invalid_action_never_echoes_token(editor: Editor, action: str) -> None:
    editor.level = Power_Level.root
    token = "private-value"
    response = editor.client.post(ACTIONS, json={"action": action, "token": [token]})
    assert response.status_code == 422
    assert "no-store" in response.headers["cache-control"]
    assert token not in response.text
    editor.mutate.assert_not_awaited()


def test_token_failure_never_echoes_secret(editor: Editor, caplog: pytest.LogCaptureFixture) -> None:
    editor.level = Power_Level.root
    token = "test-secret"
    editor.mutate.side_effect = NodeHttpError(url="/mutate", status_code=409, detail=token)
    response = editor.client.post(ACTIONS, json={"action": "set_steam_game_server_login_token", "token": token})
    assert response.status_code == 409
    mutation = editor.mutate.await_args.args[2]
    assert isinstance(mutation, NodeAppTokenRequest)
    assert mutation.steam_game_server_login_token == token
    assert token not in response.text + caplog.text + repr(mutation)


def test_node_failures_are_distinct_from_invalid_input(editor: Editor) -> None:
    editor.level = Power_Level.root
    editor.profiles.return_value = {"unexpected": "invalid profile inventory"}
    assert editor.client.get(PROFILES).status_code == 502
    editor.read.side_effect = RuntimeError("Private transport details")
    response = editor.client.get(PROPERTIES)
    assert response.status_code == 502
    assert "Private transport details" not in response.text
    assert "no-store" in response.headers["cache-control"]


def test_migration_requires_both_write_levels_and_matching_game(editor: Editor) -> None:
    assert editor.client.get(PROFILES).status_code == 403
    editor.profiles.assert_not_awaited()
    editor.level = Power_Level.root
    editor.read.return_value = replace(ENTRY, scope="minecraft")
    assert editor.configuration().can_migrate is None
    assert editor.client.get(PROFILES).status_code == 404
    editor.profiles.assert_not_awaited()
    editor.read.return_value = ENTRY
    editor.profiles.return_value = ProfileInventory(
        saves=(),
        profiles=(),
        current_backend=NativePlatform.EOS,
        eos_available=True,
    ).model_dump(mode="json")
    assert editor.client.get(PROFILES).status_code == 200
    call = editor.profiles.await_args.kwargs
    assert call["path"] == "/apps/example/sevendays/profiles"
    assert call["scopes"] == (NodeApiScope.SAVES_WRITE, NodeApiScope.CONFIGS_WRITE)
    assert call["user"] == USER


def test_bad_target_or_missing_revision_never_reaches_node(editor: Editor) -> None:
    editor.level = Power_Level.root
    request = {
        "target_backend": "Steam",
        "profiles": [
            {
                "save_id": "World/Save",
                "source": {"backend": "EOS", "user_id": "a" * 32},
                "target": {"backend": "Steam", "user_id": "bad"},
            }
        ],
    }
    assert editor.client.post(PROFILES + "/preview", json=request).status_code == 422
    assert editor.client.post(PROFILES + "/migrate", json={"migration": request}).status_code == 422
    editor.profiles.assert_not_awaited()


@pytest.mark.parametrize("action", ["start", "stop", "kill"])
def test_power_actions_use_their_own_permission_and_explicit_intent(editor: Editor, action: str) -> None:
    editor.level = Power_Level.user if action == "kill" else Power_Level.visitor
    assert editor.client.post(ACTIONS, json={"action": action}).status_code == 403
    editor.read.assert_not_awaited()
    editor.mutate.assert_not_awaited()

    editor.level = Power_Level.sudo if action == "kill" else Power_Level.user
    assert editor.client.post(ACTIONS, json={"action": action}).status_code == 200
    editor.mutate.assert_awaited_once()
    assert editor.mutate.await_args.args[2].action == NodeAppMutationAction(action)
