"""Notification contracts shared by backend producers, browser delivery, and history."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Final, Literal, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, RootModel, StringConstraints
from pydantic.fields import FieldInfo

from _json_data import MAX_SAFE_INTEGER as MAX_SAFE_INTEGER

type NotificationTone = Literal["positive", "negative", "warning", "info"]
type ModWebNotificationType = Literal["positive", "negative", "warning", "info", "ongoing"]
type OperationPhase = Literal["running", "succeeded", "failed", "cancelled"]
type NotificationPriority = Literal["low", "normal", "high"]
type NotificationPosition = Literal[
    "bottom-center", "bottom-left", "bottom-right", "top-center", "top-left", "top-right"
]
type NotificationStatus = Literal["active", "dismissed", "expired", "scope_closed", "overflow", "restored"]
type NotificationRevision = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)]
type NotificationTimestamp = Annotated[int, Field(ge=0, le=8_640_000_000_000_000)]


def _whole_string(pattern: str, max_length: int) -> FieldInfo:
    """Keep strict Rust end anchors strict in JavaScript, where '$' can precede a final newline."""
    return cast(FieldInfo, Field(pattern=pattern, max_length=max_length, json_schema_extra={
        "pattern": f"(?:{pattern})(?![\\s\\S])",
    }))


type Identifier = Annotated[str, _whole_string(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$", 128)]
type MessageText = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"\S")]
type LocalPath = Annotated[str, _whole_string(r"^/(?:[^/\\\s\x00-\x1f\x7f][^\\\s\x00-\x1f\x7f]*)?$", 2048)]
type ActionUrl = Annotated[str, _whole_string(
    r"^(?:/(?:[^/\\\s\x00-\x1f\x7f][^\\\s\x00-\x1f\x7f]*)?|https?://[^/?#\s\\\x00-\x1f\x7f]+(?:[/?#][^\s\\\x00-\x1f\x7f]*)?)$", 2048,
)]


class NotificationModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False,
        json_schema_serialization_defaults_required=True,
    )


class GlobalNotificationScope(NotificationModel):
    kind: Literal["global"] = "global"


class PageNotificationScope(NotificationModel):
    kind: Literal["page"] = "page"
    path: LocalPath


class DialogNotificationScope(NotificationModel):
    kind: Literal["dialog"] = "dialog"
    id: Identifier


type NotificationScope = Annotated[
    GlobalNotificationScope | PageNotificationScope | DialogNotificationScope, Field(discriminator="kind")
]


type NotificationNode = Annotated[str, Field(min_length=1, max_length=128)]
type NotificationApp = Annotated[str, Field(min_length=1, max_length=256)]


class NotificationContext(NotificationModel):
    node: NotificationNode | None = None
    app: NotificationApp | None = None
    operation_id: Identifier | None = None


class NotificationLinkAction(NotificationModel):
    kind: Literal["link"] = "link"
    id: Identifier
    label: Annotated[str, Field(min_length=1, max_length=80)]
    url: ActionUrl
    new_tab: bool = False


class NotificationCommandAction(NotificationModel):
    kind: Literal["command"] = "command"
    id: Identifier
    label: Annotated[str, Field(min_length=1, max_length=80)]
    dismiss_on_success: bool = False


type NotificationAction = Annotated[NotificationLinkAction | NotificationCommandAction, Field(discriminator="kind")]


class NotificationPresentation(NotificationModel):
    timeout_ms: Annotated[int, Field(ge=0, le=86_400_000)] | None = None
    dismissible: bool | None = None
    priority: NotificationPriority | None = None
    density: Literal["compact", "comfortable"] | None = None
    variant: Literal["status", "console"] | None = None
    color: Literal["accent", "semantic"] | None = None


class NotificationCommon(NotificationModel):
    title: Annotated[str, Field(min_length=1, max_length=160)] | None = None
    details: Annotated[str, Field(min_length=1, max_length=16384)] | None = None
    context: NotificationContext = NotificationContext()
    scope: NotificationScope = GlobalNotificationScope()
    group_key: Identifier | None = None
    preset: Identifier | None = None
    presentation: NotificationPresentation = NotificationPresentation()
    actions: Annotated[tuple[NotificationAction, ...], Field(max_length=4)] = ()


class MessageNotification(NotificationCommon):
    kind: Literal["message"] = "message"
    message: MessageText
    tone: NotificationTone = "info"


class IndeterminateNotificationProgress(NotificationModel):
    kind: Literal["indeterminate"] = "indeterminate"


class DeterminateNotificationProgress(NotificationModel):
    kind: Literal["determinate"] = "determinate"
    value: Annotated[float, Field(ge=0, le=1)]


type ByteCount = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER)]


class ByteProgress(NotificationModel):
    kind: Literal["bytes"] = "bytes"
    transferred: ByteCount
    total: ByteCount | None


type NotificationProgress = Annotated[
    IndeterminateNotificationProgress | DeterminateNotificationProgress | ByteProgress, Field(discriminator="kind")
]


class OperationNotification(NotificationCommon):
    kind: Literal["operation"] = "operation"
    message: MessageText
    phase: OperationPhase = "running"
    progress: NotificationProgress | None = IndeterminateNotificationProgress()


type NotificationDefinition = Annotated[MessageNotification | OperationNotification, Field(discriminator="kind")]


class NotificationPayload(RootModel[NotificationDefinition]):
    pass


class NotificationEventBase(NotificationModel):
    version: Literal[1] = 1
    event_id: Identifier = Field(default_factory=lambda: str(uuid4()))
    owner_id: Identifier
    id: Identifier
    revision: NotificationRevision


class NotificationUpsertEvent(NotificationEventBase):
    kind: Literal["upsert"] = "upsert"
    notification: NotificationDefinition
    resurface: bool = False


class NotificationDismissEvent(NotificationEventBase):
    kind: Literal["dismiss"] = "dismiss"


class NotificationEvent(RootModel[Annotated[
    NotificationUpsertEvent | NotificationDismissEvent, Field(discriminator="kind")
]]):
    pass


class NotificationHistoryEntry(NotificationModel):
    id: Identifier
    notification: NotificationDefinition
    occurrences: Annotated[int, Field(ge=1)]
    created_at_ms: NotificationTimestamp
    updated_at_ms: NotificationTimestamp
    backend_revision: NotificationRevision | Literal[0] = 0
    source: Literal["local", "backend"]
    status: NotificationStatus


class NotificationHistory(NotificationModel):
    version: Literal[1] = 1
    owner_id: Identifier | None
    entries: Annotated[tuple[NotificationHistoryEntry, ...], Field(max_length=500)]


class NotificationCenterSettings(NotificationModel):
    position: NotificationPosition = "bottom-center"
    density: Literal["compact", "comfortable"] = "compact"
    max_visible: Annotated[int, Field(ge=1, le=10)] = 3
    max_queued: Annotated[int, Field(ge=0, le=200)] = 50
    history_limit: Annotated[int, Field(ge=1, le=500)] = 100
    history_ttl_ms: Annotated[int, Field(ge=1000, le=604_800_000)] = 86_400_000


class NotificationDeliveryPolicy(NotificationModel):
    timeout_ms: int
    dismissible: bool
    role: Literal["status", "alert"]
    priority: NotificationPriority


NOTIFICATION_POLICIES: Final[Mapping[ModWebNotificationType, NotificationDeliveryPolicy]] = MappingProxyType({
    "positive": NotificationDeliveryPolicy(timeout_ms=4_000, dismissible=False, role="status", priority="normal"),
    "negative": NotificationDeliveryPolicy(timeout_ms=0, dismissible=True, role="alert", priority="high"),
    "warning": NotificationDeliveryPolicy(timeout_ms=8_000, dismissible=False, role="alert", priority="high"),
    "info": NotificationDeliveryPolicy(timeout_ms=5_000, dismissible=False, role="status", priority="normal"),
    "ongoing": NotificationDeliveryPolicy(timeout_ms=0, dismissible=True, role="status", priority="normal"),
})


class NotificationCatalog(NotificationModel):
    common: NotificationCommon = NotificationCommon()
    settings: NotificationCenterSettings = NotificationCenterSettings()
    policies: dict[ModWebNotificationType, NotificationDeliveryPolicy]
    operation_tones: dict[OperationPhase, ModWebNotificationType]
    presets: dict[str, NotificationPresentation]


def notification_catalog() -> NotificationCatalog:
    """Export the same delivery rules used by server-side operation notifications."""
    return NotificationCatalog(
        policies=dict(NOTIFICATION_POLICIES),
        operation_tones={"running": "ongoing", "succeeded": "positive", "failed": "negative", "cancelled": "info"},
        presets={
            "default": NotificationPresentation(),
            "detailed": NotificationPresentation(density="comfortable"),
            "persistent": NotificationPresentation(timeout_ms=0, dismissible=True),
            "quiet": NotificationPresentation(priority="low"),
        },
    )
