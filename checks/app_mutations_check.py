from __future__ import annotations

import pytest
from pydantic import ValidationError

import config
from apps._app_details import AppDetailsUpdate
from node_api.app_state import (
    NODE_APP_MUTATION_ADAPTER,
    NodeAppActionRequest,
    NodeAppDetailsRequest,
    NodeAppMutationAction,
    NodeAppRenameRequest,
    NodeAppTokenRequest,
)


def _details_payload() -> dict[str, object]:
    return {
        "action": "update_details",
        "friendly_name": "Alpha",
        "lifecycle_notice_started": True,
        "lifecycle_notice_stopped": False,
        "lifecycle_notice_crashed": True,
        "running_cpu_points": 3,
        "running_ram_points": 5,
    }


@pytest.mark.parametrize("action", tuple(NodeAppMutationAction))
def test_every_mutation_action_round_trips_its_transport_payload(
    action: NodeAppMutationAction,
) -> None:
    payload: dict[str, object] = {"action": action.value}
    match action:
        case NodeAppMutationAction.UPDATE_DETAILS:
            payload = _details_payload()
        case NodeAppMutationAction.RENAME:
            payload["friendly_name"] = "Alpha"
        case NodeAppMutationAction.UPDATE | NodeAppMutationAction.VERIFY:
            payload.update(expected_branch_id="public", update_branch_id="beta", revision="a" * 64)
        case NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN:
            payload["steam_game_server_login_token"] = "token-value"
        case _:
            pass
    request = NODE_APP_MUTATION_ADAPTER.validate_python(payload)
    assert request.action is action
    assert NODE_APP_MUTATION_ADAPTER.validate_python(request.to_request_payload()) == request


@pytest.mark.parametrize(
    "field",
    (
        "friendly_name",
        "lifecycle_notice_started",
        "lifecycle_notice_stopped",
        "lifecycle_notice_crashed",
        "running_cpu_points",
        "running_ram_points",
    ),
)
def test_details_require_complete_edits(field: str) -> None:
    payload = _details_payload()
    del payload[field]
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python(payload)


@pytest.mark.parametrize(
    "field",
    (
        "running_cpu_points",
        "running_ram_points",
        "startup_cpu_points",
        "startup_ram_points",
    ),
)
def test_details_reject_negative_resource_points(field: str) -> None:
    payload = _details_payload()
    payload[field] = -1
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python(payload)


@pytest.mark.parametrize("value", (True, False, 1.0, 1.5, "1"))
@pytest.mark.parametrize(
    "field", ("running_cpu_points", "running_ram_points", "startup_cpu_points", "startup_ram_points")
)
def test_details_require_integer_resource_points(field: str, value: object) -> None:
    payload = _details_payload()
    payload[field] = value
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python(payload)


@pytest.mark.parametrize("value", (True, False, 1.0, "1", -1))
def test_resource_profiles_share_integer_validation(value: object) -> None:
    with pytest.raises(ValidationError):
        config.ResourcePointSet.model_validate({"cpu_points": value})
    with pytest.raises(ValidationError):
        config.NodeCapacityProfile.model_validate({"cpu_points_total": value, "ram_points_total": 1})


@pytest.mark.parametrize("value", ("day", 42, {"day": True}, [42], [None], ["day", False]))
def test_details_report_malformed_activity_providers_as_validation_errors(value: object) -> None:
    payload = _details_payload()
    payload["disabled_activity_provider_ids"] = value
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python(payload)


@pytest.mark.parametrize("action", ("update", "verify"))
@pytest.mark.parametrize("field", ("expected_branch_id", "update_branch_id"))
def test_update_requires_saved_and_target_branches(action: str, field: str) -> None:
    payload = {"action": action, "expected_branch_id": "public", "update_branch_id": "beta", "revision": "a" * 64}
    del payload[field]
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python(payload)
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python({**payload, field: " "})


def test_app_properties_cannot_save_a_branch() -> None:
    with pytest.raises(ValidationError):
        NODE_APP_MUTATION_ADAPTER.validate_python({**_details_payload(), "steam_update_selected_branch": "beta"})


def test_token_validation_errors_do_not_disclose_submitted_secrets() -> None:
    secret = "sensitive invalid token"
    for payload in (
        {"action": "set_steam_game_server_login_token", "steam_game_server_login_token": secret},
        {"action": "start", "steam_game_server_login_token": secret},
    ):
        with pytest.raises(ValidationError) as raised:
            NODE_APP_MUTATION_ADAPTER.validate_python(payload)
        assert secret not in str(raised.value)
        assert secret not in repr(raised.value)


def test_details_share_domain_normalisation_and_remain_immutable() -> None:
    payload = _details_payload()
    payload.update(
        friendly_name="  Alpha  ",
        notes="  Main shard  ",
        title_font_preset="arial",
        disabled_activity_provider_ids=[" day ", "day"],
    )
    request = NODE_APP_MUTATION_ADAPTER.validate_python(payload)
    assert isinstance(request, NodeAppDetailsRequest)
    assert isinstance(request, AppDetailsUpdate)
    assert request.friendly_name == "Alpha"
    assert request.notes == "Main shard"
    assert request.title_font_preset == "arial"
    assert request.disabled_activity_provider_ids == ("day",)
    with pytest.raises(ValidationError, match="frozen"):
        request.notes = "Changed"


@pytest.mark.parametrize(
    ("cpu", "ram", "expected"),
    (
        (None, None, None),
        (3, 5, None),
        (7, None, (7, 5)),
        (None, 9, (3, 9)),
        (0, None, (0, 5)),
    ),
)
def test_startup_resource_overrides_preserve_inheritance_and_zero(
    cpu: int | None, ram: int | None, expected: tuple[int, int] | None
) -> None:
    request = NodeAppDetailsRequest(
        friendly_name="Alpha",
        lifecycle_notice_started=True,
        lifecycle_notice_stopped=False,
        lifecycle_notice_crashed=True,
        running_cpu_points=3,
        running_ram_points=5,
        startup_cpu_points=cpu,
        startup_ram_points=ram,
    )
    points = request.resource_points()
    assert (points.running.cpu_points, points.running.ram_points) == (3, 5)
    if expected is None:
        assert points.startup is None
    else:
        assert points.startup is not None
        assert (points.startup.cpu_points, points.startup.ram_points) == expected


def test_legacy_details_allow_explicit_nulls_and_future_fields() -> None:
    payload = _details_payload()
    payload.update(
        notes=None,
        startup_cpu_points=None,
        startup_ram_points=None,
        future_property="value",
    )
    request = NODE_APP_MUTATION_ADAPTER.validate_python(payload)
    assert isinstance(request, NodeAppDetailsRequest)
    assert request.notes is None
    assert request.resource_points().startup is None
    assert "future_property" not in request.to_request_payload()


@pytest.mark.parametrize(
    ("model", "payload"),
    (
        (NodeAppActionRequest, {"action": "rename"}),
        (NodeAppRenameRequest, {"friendly_name": " "}),
        (NodeAppTokenRequest, {"steam_game_server_login_token": " "}),
    ),
)
def test_action_specific_requests_reject_missing_or_blank_inputs(
    model: type[NodeAppActionRequest | NodeAppRenameRequest | NodeAppTokenRequest],
    payload: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)
