"""Browser contracts for the game chat relay."""

from enum import StrEnum
from operator import is_none
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from apps._install_types import AppInstallProfile, MinecraftLoader
from chat_contracts import (
    CHAT_COLOR_PATTERN,
    CHAT_HEARTBEAT_SECONDS,
    CHAT_HISTORY_LIMIT,
    MAX_CHAT_TIMESTAMP,
    WEB_CHAT_MESSAGE_MAX_LENGTH,
    ChatMediaPreviewKind,
)
from relay_notices import RelayNoticeBadgeTone
from .browser_contracts import BrowserIdentity

ChatColor = Annotated[str, Field(pattern=CHAT_COLOR_PATTERN)]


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
    tone: RelayNoticeBadgeTone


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
    id: str = Field(min_length=1)
    author: str
    avatar: str | None
    avatar_fallback: str | None
    color: ChatColor
    source: str
    source_kind: ChatSourceKind
    badges: tuple[ChatBadge, ...]
    timestamp: float = Field(ge=0, le=MAX_CHAT_TIMESTAMP)
    html: str
    copy_text: str
    reference: ChatReference | None
    assets: tuple[ChatAsset, ...]
    group_with_previous: bool
    addressed_to_viewer: bool


class ChatSnapshot(ChatModel):
    messages: tuple[ChatMessage, ...] = Field(max_length=CHAT_HISTORY_LIMIT)
    endpoint_count: int
    endpoints: tuple[str, ...]
    status: str
    players: str | None
    minecraft_loader: MinecraftLoader | None = Field(default=None, exclude_if=is_none)
    revision: int


class ChatConfiguration(ChatModel):
    identity: BrowserIdentity
    use_24_hour_time: bool
    title: str
    scope: str
    install_profile: AppInstallProfile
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
    model_config = ConfigDict(str_strip_whitespace=True)

    content: str = Field(min_length=1, max_length=WEB_CHAT_MESSAGE_MAX_LENGTH)
    reply_to_event_id: str | None = Field(default=None, min_length=1, max_length=256)
    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9-]+$")
