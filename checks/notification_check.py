"""Contracts shared by backend notification producers and the Svelte delivery core."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from web_api.notification_models import (
    DeterminateNotificationProgress,
    MessageNotification,
    NotificationCommandAction,
    NotificationDismissEvent,
    NotificationEvent,
    NotificationHistory,
    NotificationHistoryEntry,
    NotificationLinkAction,
    NotificationPayload,
    NotificationUpsertEvent,
    OperationNotification,
    notification_catalog,
)


def test_catalog_preserves_delivery_rules() -> None:
    catalog = notification_catalog()
    assert catalog.settings.position == "bottom-center"
    assert {
        tone: (policy.timeout_ms, policy.dismissible, policy.role, policy.priority)
        for tone, policy in catalog.policies.items()
    } == {
        "positive": (4_000, False, "status", "normal"),
        "negative": (0, True, "alert", "high"),
        "warning": (8_000, False, "alert", "high"),
        "info": (5_000, False, "status", "normal"),
        "ongoing": (0, True, "status", "normal"),
    }
    assert catalog.operation_tones == {
        "running": "ongoing", "succeeded": "positive", "failed": "negative", "cancelled": "info",
    }


@pytest.mark.parametrize("field,value", [("variant", "unknown"), ("color", "purple")])
def test_presentation_rejects_unknown_styles_and_colour_modes(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        NotificationPayload.model_validate_json(json.dumps({
            "kind": "message", "message": "Feedback", "presentation": {field: value},
        }))


def test_operation_and_event_round_trip_without_python_callbacks() -> None:
    operation = OperationNotification(
        message="Installing sample files",
        progress=DeterminateNotificationProgress(value=0.25),
        actions=(NotificationCommandAction(id="install.cancel", label="Cancel"),),
    )
    event = NotificationEvent(NotificationUpsertEvent(
        owner_id="123", id="install:sample", revision=1, notification=operation,
    ))
    restored = NotificationEvent.model_validate_json(event.model_dump_json())
    assert restored == event
    assert isinstance(restored.root, NotificationUpsertEvent)
    assert restored.root.notification.kind == "operation"
    assert restored.root.notification.actions[0].id == "install.cancel"
    assert json.loads(event.model_dump_json())["version"] == 1
    dismiss = NotificationDismissEvent(owner_id="123", id="install:sample", revision=2)
    assert NotificationEvent.model_validate_json(dismiss.model_dump_json()).root == dismiss


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,hi", "//external.invalid", "/\\external.invalid", "https://a.invalid/\npath", "/path\n", "/path\x00", "https:///path", "https://?query"])
def test_link_actions_reject_unsafe_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        NotificationLinkAction(id="open", label="Open", url=url)


@pytest.mark.parametrize("url", ["/", "/mod-web/network?id=1#result", "https://example.invalid/result", "http://localhost:3180/mod-web"])
def test_link_actions_support_local_and_web_urls(url: str) -> None:
    assert NotificationLinkAction(id="open", label="Open", url=url).url == url


@pytest.mark.parametrize("payload", [
    '{"kind":"message","message":" "}',
    '{"kind":"message","message":"Hello","phase":"running"}',
    '{"kind":"operation","message":"Hello","phase":"unknown"}',
    '{"kind":"operation","message":"Hello","progress":{"kind":"determinate","value":1.1}}',
])
def test_notification_discriminators_and_bounds_are_validated(payload: str) -> None:
    with pytest.raises(ValidationError):
        NotificationPayload.model_validate_json(payload)


def test_events_reject_invalid_versions_revisions_and_unknown_fields() -> None:
    valid = NotificationUpsertEvent(owner_id="123", id="job", revision=1, notification=MessageNotification(message="Hello"))
    for field, value in (("version", 2), ("revision", 0), ("revision", 9_007_199_254_740_992), ("owner_id", ""), ("callback", "eval()")):
        payload = {**valid.model_dump(mode="json"), field: value}
        with pytest.raises(ValidationError):
            NotificationEvent.model_validate_json(json.dumps(payload))


def test_history_round_trip_and_generated_serialization_contract() -> None:
    notification = MessageNotification(message="Remember me")
    history = NotificationHistory(owner_id="123", entries=(NotificationHistoryEntry(
        id="saved", notification=notification, occurrences=1,
        created_at_ms=1000, updated_at_ms=2000, source="local", status="dismissed",
    ),))
    assert NotificationHistory.model_validate_json(history.model_dump_json()) == history
    generated = Path(__file__).resolve().parents[1] / "frontend" / "src" / "generated"
    for name, model in (
        ("notification.schema.json", NotificationPayload),
        ("notification-event.schema.json", NotificationEvent),
        ("notification-history.schema.json", NotificationHistory),
    ):
        schema = json.loads((generated / name).read_text(encoding="utf-8"))
        assert schema == model.model_json_schema(mode="serialization"), f"Regenerate {name}"
    message_schema = NotificationPayload.model_json_schema(mode="serialization")["$defs"]["MessageNotification"]
    assert set(message_schema["required"]) == set(message_schema["properties"])


@pytest.mark.parametrize("field", ["message", "title", "details"])
def test_generated_text_limits_match_python_validation(field: str) -> None:
    generated = Path(__file__).resolve().parents[1] / "frontend" / "src" / "generated"
    limits: dict[str, int] = json.loads((generated / "notification-text-limits.json").read_text(encoding="utf-8"))
    payload = {"kind": "message", "message": "Feedback", field: "🦊" * limits[field]}
    NotificationPayload.model_validate_json(json.dumps(payload))
    with pytest.raises(ValidationError):
        NotificationPayload.model_validate_json(json.dumps({**payload, field: payload[field] + "🦊"}))
