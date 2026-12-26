"""Browser contracts for the game chat relay."""

from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from chat_contracts import (
    CHAT_HEARTBEAT_SECONDS,
    CHAT_HISTORY_LIMIT,
    WEB_CHAT_MESSAGE_MAX_LENGTH,
    ChatMediaPreviewKind,
)
from mod_web_theme import BadgeTone
from .browser_contracts import BrowserIdentity


def is_chat_media_url(url: str) -> bool:
    """Require an explicit HTTP(S) host without rewriting the relay's URL."""
    if not url.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlsplit(url)
        _ = parsed.port  # urlsplit defers port validation until access.
        return bool(parsed.hostname) and not any(char.isspace() for char in parsed.netloc)
    except ValueError:
        return False


class ChatModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChatBadge(ChatModel):
    text: str
    tone: BadgeTone


class ChatAsset(ChatModel):
    label: str
    url: str | None
    kind: ChatMediaPreviewKind | None = None


class ChatReference(ChatModel):
    label: str
    html: str


type ChatSourceKind = Literal["system", "game", "discord", "web"]


class ChatGrouping(StrEnum):
    FIRST = "first"
    NOTICE = "notice"
    EMBED = "embed"
    SYSTEM = "system"
    AUTHOR = "author"
    SOURCE = "source"
    TIME = "time"
    GROUPED = "grouped"


class ChatMessage(ChatModel):
    id: str
    author: str
    avatar: str | None
    color: str
    source: str
    source_kind: ChatSourceKind
    badges: tuple[ChatBadge, ...]
    timestamp: float
    html: str
    copy_text: str
    reference: ChatReference | None
    assets: tuple[ChatAsset, ...]
    group_with_previous: bool


class ChatSnapshot(ChatModel):
    messages: tuple[ChatMessage, ...]
    endpoint_count: int
    endpoints: tuple[str, ...]
    status: str
    players: str | None
    revision: int


class ChatConfiguration(ChatModel):
    identity: BrowserIdentity
    use_24_hour_time: bool
    title: str
    node: str
    color: str | None
    map_url: str | None
    app_url: str
    can_send: bool
    max_message_length: int = WEB_CHAT_MESSAGE_MAX_LENGTH
    history_limit: int = CHAT_HISTORY_LIMIT
    heartbeat_seconds: float = CHAT_HEARTBEAT_SECONDS
    snapshot: ChatSnapshot


class ChatSend(ChatModel):
    content: str = Field(min_length=1, max_length=WEB_CHAT_MESSAGE_MAX_LENGTH)
    reply_to_event_id: str | None = Field(default=None, min_length=1, max_length=256)
    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9-]+$")

    @field_validator("content")
    @classmethod
    def nonblank_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a chat message first.")
        return value
