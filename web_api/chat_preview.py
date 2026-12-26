"""Typed sample events for the root-only development preview."""

from typing import TYPE_CHECKING, Annotated, Literal, assert_never

from pydantic import AfterValidator, BeforeValidator, Field, HttpUrl, StrictBool, StringConstraints, field_validator

from chat_contracts import CHAT_HISTORY_LIMIT, WEB_CHAT_MESSAGE_MAX_LENGTH, ChatAuthorKind, ChatEndpointKind, ChatReferenceKind
from relay_notices import (
    AppLifecycleNotice,
    AppLifecycleState,
    BotLifecycleNotice,
    BotLifecycleStage,
    GameDeathKind,
    GameDeathNotice,
    GameEventNotice,
    GameProgressKind,
    GameProgressNotice,
    MaintenanceNotice,
    MaintenanceStage,
    PlayerSessionAction,
    PlayerSessionNotice,
    RelayNotice,
    RelayNoticeSeverity,
    RelayNoticeSource,
    notice_embed_spec,
)
from restart_targets import RestartTarget

from .chat_models import ChatGrouping, ChatMessage, ChatModel, is_chat_media_url

if TYPE_CHECKING:
    from chat_hub import ChatEvent


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _validate_media_url(value: str) -> str:
    """Preserve the original spelling for matching URLs in the message body."""
    if not is_chat_media_url(value):
        raise ValueError("Use a complete http:// or https:// URL.")
    HttpUrl(value)
    return value


_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=WEB_CHAT_MESSAGE_MAX_LENGTH)]
_OptionalText = Annotated[_Text | None, BeforeValidator(_blank_to_none)]
_Duration = Annotated[int, Field(strict=True, ge=0)]
_Colour = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
_URL = Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(_validate_media_url)]
_OptionalURL = Annotated[_URL | None, BeforeValidator(_blank_to_none)]
_SOURCE = {
    ChatEndpointKind.APP: RelayNoticeSource.APP_LOG,
    ChatEndpointKind.DISCORD_CHANNEL: RelayNoticeSource.DISCORD,
    ChatEndpointKind.DISCORD_TTS: RelayNoticeSource.DISCORD,
    ChatEndpointKind.WEB_SESSION: RelayNoticeSource.WEB,
    ChatEndpointKind.SYSTEM: RelayNoticeSource.BOT,
}


class PreviewText(ChatModel):
    kind: Literal["text"]
    content: _Text


class PreviewEmbed(ChatModel):
    kind: Literal["embed"]
    title: _Text
    description: _Text


class PreviewSession(ChatModel):
    kind: Literal["session"]
    action: PlayerSessionAction


class PreviewDeath(ChatModel):
    kind: Literal["death"]
    cause: GameDeathKind
    detail: _Text


class _EmbeddableNotice(ChatModel):
    with_embed: StrictBool = True


class PreviewProgress(_EmbeddableNotice):
    kind: Literal["progress"]
    progress: GameProgressKind
    label: _Text
    title: _Text


class PreviewGameEvent(ChatModel):
    kind: Literal["event"]
    severity: RelayNoticeSeverity
    label: _Text
    detail: _OptionalText = None


class PreviewApp(_EmbeddableNotice):
    kind: Literal["app"]
    state: AppLifecycleState
    uptime: _Duration | None = None
    summary: _OptionalText = None


class PreviewMaintenance(ChatModel):
    kind: Literal["maintenance"]
    stage: MaintenanceStage
    target: RestartTarget
    minutes: _Duration | None = None
    scheduled_time: _OptionalText = None


class PreviewBot(ChatModel):
    kind: Literal["bot"]
    stage: BotLifecycleStage
    debug: StrictBool
    uptime: _Duration | None = None
    summary: _OptionalText = None


class PreviewReference(ChatModel):
    kind: Literal[ChatReferenceKind.REPLY, ChatReferenceKind.FORWARD]
    author: _Text
    content: _Text


class ChatPreview(ChatModel):
    """Construct an isolated event. The caller cannot supply a relay destination."""

    id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")]
    timestamp: Annotated[int, Field(strict=True, ge=0, le=253_402_300_799)]
    app_name: _Text
    app_color: _Colour
    source: ChatEndpointKind
    source_label: _OptionalText = None
    author_kind: ChatAuthorKind
    author: _Text
    author_color: Annotated[_Colour | None, BeforeValidator(_blank_to_none)] = None
    avatar: _OptionalURL = None
    reference: PreviewReference | None = None
    link_url: _OptionalURL = None
    link_label: _OptionalText = None
    attachment_url: _OptionalURL = None
    attachment_name: _OptionalText = None
    body: Annotated[
        PreviewText | PreviewEmbed | PreviewSession | PreviewDeath | PreviewProgress
        | PreviewGameEvent | PreviewApp | PreviewMaintenance | PreviewBot,
        Field(discriminator="kind"),
    ]

    def _notice(self) -> RelayNotice | None:
        source = _SOURCE[self.source]
        body = self.body
        match body:
            case PreviewText() | PreviewEmbed():
                return None
            case PreviewSession():
                return PlayerSessionNotice(action=body.action, source=source)
            case PreviewDeath():
                return GameDeathNotice(death_kind=body.cause, detail_text=body.detail, source=source)
            case PreviewProgress():
                return GameProgressNotice(progress_kind=body.progress, label=body.label, title=body.title, source=source)
            case PreviewGameEvent():
                return GameEventNotice(label=body.label, detail=body.detail, severity=body.severity, source=source)
            case PreviewApp():
                return AppLifecycleNotice(
                    state=body.state, uptime_seconds=body.uptime, summary=body.summary,
                    source=RelayNoticeSource.APP_MANAGER if self.source is ChatEndpointKind.APP else source,
                )
            case PreviewMaintenance():
                return MaintenanceNotice(
                    stage=body.stage, target=body.target, lead_minutes=body.minutes,
                    scheduled_time_text=body.scheduled_time, source=source,
                )
            case PreviewBot():
                return BotLifecycleNotice(
                    stage=body.stage, debug_mode=body.debug, uptime_seconds=body.uptime, summary=body.summary, source=source,
                )
            case _:
                assert_never(body)

    def event(self) -> "ChatEvent":
        from chat_hub import ChatAttachment, ChatAuthor, ChatEmbed, ChatEndpointId, ChatEvent, ChatLink, ChatMessageReference

        room = f"chat_preview:{self.app_name}"
        endpoint = room
        if self.source is ChatEndpointKind.DISCORD_CHANNEL:
            endpoint = f"chat_preview:{self.source_label or ''}"
        color = self.author_color
        if color is None and self.source is ChatEndpointKind.APP:
            color = self.app_color
        notice = self._notice()
        spec = self.body if isinstance(self.body, PreviewEmbed) else None
        if isinstance(self.body, _EmbeddableNotice) and self.body.with_embed and notice is not None:
            spec = notice_embed_spec(notice, app_name=self.app_name, author_name=self.author)
        embed = ChatEmbed(title=spec.title, description=spec.description, color=int(self.app_color[1:], 16)) if spec else None
        reference = self.reference
        attachment = self.attachment_url
        return ChatEvent(
            id=self.id,
            created_at=self.timestamp,
            room_id=room,
            source=ChatEndpointId(kind=self.source, value=endpoint),
            source_label=self.source_label,
            author=ChatAuthor(
                kind=self.author_kind, display_name=self.author, color_hex=color,
                avatar_uri=self.avatar,
            ),
            content=self.body.content if isinstance(self.body, PreviewText) else "",
            notice=notice,
            embed=embed,
            reference_kind=reference.kind if reference else ChatReferenceKind.NONE,
            reference=ChatMessageReference(author_display_name=reference.author, content=reference.content) if reference else None,
            links=(ChatLink(url=self.link_url, label=self.link_label),) if self.link_url else (),
            attachments=(ChatAttachment(uri=attachment, name=self.attachment_name or attachment),) if attachment else (),
        )


class ChatPreviewConversation(ChatModel):
    events: tuple[ChatPreview, ...] = Field(min_length=1, max_length=CHAT_HISTORY_LIMIT)

    @field_validator("events")
    @classmethod
    def unique_ids(cls, events: tuple[ChatPreview, ...]) -> tuple[ChatPreview, ...]:
        if len({event.id for event in events}) != len(events):
            raise ValueError("Preview event IDs must be unique.")
        return events


class ChatPreviewResult(ChatModel):
    message: ChatMessage
    grouping: ChatGrouping
    event_json: str
