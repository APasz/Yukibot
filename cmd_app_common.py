"""State and selection rules for the Discord app manager."""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, overload

import hikari
from hikari_ui import EditorPageState

import config
from _security import Access_Control
from apps._app import App
from apps._config import RelayChannelSource

PAGE_SIZE = 25
STATE_VALUE_SEPARATOR = "~"
EMBED_SPACER = "᲼"
EMBED_SUBTEXT = "-# "
RELAY_TEXT_CHANNEL_TYPES = (hikari.ChannelType.GUILD_TEXT, hikari.ChannelType.GUILD_NEWS)
RELAY_VOICE_CHANNEL_TYPES = (hikari.ChannelType.GUILD_VOICE, hikari.ChannelType.GUILD_STAGE)


@dataclass(frozen=True, slots=True)
class EditorStatus:
    text: str
    is_error: bool = False


class RelayVoiceTargetService(Protocol):
    def voice_target(self, guild_id: hikari.Snowflakeish) -> config.VoiceTargetConfig | None: ...

    def voice_targets(self) -> Mapping[hikari.Snowflake, config.VoiceTargetConfig]: ...

    def set_voice_target_config(
        self,
        guild_id: hikari.Snowflakeish,
        *,
        voice_channel: hikari.Snowflakeish,
        primary_tts_channel: hikari.Snowflakeish,
        primary_tts_listen_enabled: bool | None = None,
        secondary_tts_channel: hikari.Snowflakeish | None = None,
        secondary_tts_listen_enabled: bool | None = None,
        relay_tts_enabled: bool | None = None,
    ) -> config.VoiceTargetConfig: ...


class AppManageActionKind(enum.StrEnum):
    BACK_LANDING = "bl"
    BACK_HOME = "bh"
    CLEAR_RELAY_CHANNEL = "cr"
    CLOSE = "cl"
    OPEN_APP = "oa"
    OPEN_RELAY = "or"
    PAGE = "pg"
    REFRESH = "rf"
    SAVE_RELAY_VOICE_CHANNEL = "sv"
    SAVE_RELAY_CHANNEL = "sr"
    TOGGLE_APP = "ta"
    TOGGLE_RELAY_ADVANCEMENTS = "ra"


class AppManageMode(enum.StrEnum):
    HOME = "hm"
    LANDING = "ld"
    RELAY = "rl"


APP_MANAGE_ACTION_LEVELS: dict[AppManageActionKind, Access_Control.LvL] = {
    AppManageActionKind.BACK_LANDING: Access_Control.LvL.user,
    AppManageActionKind.BACK_HOME: Access_Control.LvL.user,
    AppManageActionKind.CLEAR_RELAY_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.CLOSE: Access_Control.LvL.user,
    AppManageActionKind.OPEN_APP: Access_Control.LvL.user,
    AppManageActionKind.OPEN_RELAY: Access_Control.LvL.sudo,
    AppManageActionKind.PAGE: Access_Control.LvL.user,
    AppManageActionKind.REFRESH: Access_Control.LvL.user,
    AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.SAVE_RELAY_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_APP: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS: Access_Control.LvL.sudo,
}


@dataclass(frozen=True, slots=True)
class AppManageState:
    mode: AppManageMode
    page: int
    app_name: str | None = None

    @property
    def is_home(self) -> bool:
        return self.mode is AppManageMode.HOME

    @property
    def is_relay(self) -> bool:
        return self.mode is AppManageMode.RELAY


@dataclass(frozen=True, slots=True)
class PagedItems[ValueT]:
    visible: tuple[ValueT, ...]
    total_count: int
    page_state: EditorPageState


@dataclass(frozen=True, slots=True)
class LandingView:
    apps: PagedItems[App]


def paginate[T](values: Sequence[T], page: int) -> PagedItems[T]:
    count = len(values)
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    start = page * PAGE_SIZE
    return PagedItems(
        visible=tuple(values[start : start + PAGE_SIZE]),
        total_count=count,
        page_state=EditorPageState(page=page, total_pages=pages),
    )


def app_override_channels(app: App) -> tuple[hikari.Snowflake, ...]:
    if app.chat_channel_overrides:
        return app.chat_channel_overrides
    return app.chat_channels if app.chat_channel_source is RelayChannelSource.INSTANCE else ()


def cached_guild_channel(bot: hikari.GatewayBot, channel_id: hikari.Snowflake) -> hikari.GuildChannel | None:
    return bot.cache.get_guild_channel(channel_id) or bot.cache.get_thread(channel_id)


@overload
def coerce_status(status: None) -> None: ...


@overload
def coerce_status(status: EditorStatus | str) -> EditorStatus: ...


def coerce_status(status: EditorStatus | str | None) -> EditorStatus | None:
    if status is None or isinstance(status, EditorStatus):
        return status
    return EditorStatus(text=status, is_error=status.casefold().startswith("error:"))
