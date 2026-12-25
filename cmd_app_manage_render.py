from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import hikari
from hikari_ui import (
    EditorButton,
    EditorLayout,
    EditorPageState,
    EditorSelectOption,
    PagedActionCodec,
)

from _discord import DC_Relay
from _manager import App_Manager, ManagedApp, manager_default_chat_channels
from _security import Access_Control
from apps._app import App
from cmd_app_common import (
    APP_MANAGE_ACTION_LEVELS,
    EMBED_SPACER,
    EMBED_SUBTEXT,
    RELAY_TEXT_CHANNEL_TYPES,
    RELAY_VOICE_CHANNEL_TYPES,
    AppManageActionKind,
    AppManageMode,
    AppManageState,
    EditorStatus,
    LandingView,
    RelayVoiceTargetService,
    app_override_channels,
    cached_guild_channel,
    paginate,
)
from config import VoiceTargetConfig
from web_api.workspace_shell import WorkspaceSection
from web_dash.links import current_node_app_url


@dataclass(frozen=True, slots=True)
class GuildScopedChannelSummary:
    current: hikari.Snowflake | None
    others: tuple[hikari.Snowflake, ...]


class AppManageRenderHost(Protocol):
    _action_codec: PagedActionCodec[AppManageActionKind]
    _voice_target_service: RelayVoiceTargetService | None

    def _build_state_action(self, kind: AppManageActionKind, state: AppManageState) -> str: ...


def _component_text(value: str, /, *, limit: int = 100) -> str:
    stripped: str = value.strip()
    if len(stripped) <= limit:
        return stripped
    if limit <= 3:
        return stripped[:limit]
    return stripped[: limit - 3].rstrip() + "..."


def _display_value(values: Sequence[str]) -> str:
    return "\n".join(values) if values else "None"


def _editor_title(title: str, *, status: EditorStatus | None) -> str:
    return f"Error | {title}" if status is not None and status.is_error else title


def _portal_links(app: App) -> Iterator[tuple[str, WorkspaceSection]]:
    """Share link labels with the picker without building URLs for every app."""
    if app.supports_settings:
        yield "Settings in Portal", WorkspaceSection.SETTINGS
    if app.mod_catalog is not None:
        yield "Mods in Portal", WorkspaceSection.MODS


def _app_extra_capability_labels(app: App) -> tuple[str, ...]:
    labels: list[str] = []
    if (chat_label := app.chat_relay_support.capability_label) is not None:
        labels.append(chat_label)
    labels.extend(label for label, _ in _portal_links(app))
    return tuple(labels)


def _app_option_description(app: App) -> str:
    return ", ".join(_app_extra_capability_labels(app)) or "No extra actions"


def _app_status_lines(app: App) -> tuple[str, ...]:
    return app.manager_status_lines


def _app_summary_line(app: ManagedApp) -> str:
    if app.check_running():
        return "Running"
    return app.cfg.enabled_txt


def _all_apps(manager: App_Manager) -> tuple[App, ...]:
    return tuple(sorted(manager.apps.values(), key=lambda app: app.friendly.casefold()))


def _channel_display(channel_id: hikari.Snowflake | None) -> str:
    if channel_id is None:
        return "unset"
    return f"<#{int(channel_id)}>"


def _channels_display(channel_ids: Sequence[hikari.Snowflake]) -> str:
    if not channel_ids:
        return "unset"
    return ", ".join(f"<#{int(channel_id)}>" for channel_id in channel_ids)


def _relay_summary_display(summary: GuildScopedChannelSummary) -> str:
    return f"{_channel_display(summary.current)} | {_channels_display(summary.others)}"


def _cached_channel_guild_id(manager: App_Manager, channel_id: hikari.Snowflake) -> hikari.Snowflake | None:
    if manager.bot is None:
        return None
    channel = cached_guild_channel(manager.bot, channel_id) or DC_Relay._channel_objects.get(channel_id)
    return channel.guild_id if isinstance(channel, hikari.GuildChannel) else None


def _guild_scoped_channel_summary(
    channels: Mapping[hikari.Snowflake, hikari.Snowflake | None],
    current_guild_id: hikari.Snowflakeish | None,
) -> GuildScopedChannelSummary:
    current = None
    if current_guild_id is not None:
        current = next((channel for channel, guild in channels.items() if guild == current_guild_id), None)
    return GuildScopedChannelSummary(current, tuple(channel for channel in channels if channel != current))


def _relay_summaries(
    channels: Sequence[hikari.Snowflake],
    *,
    manager: App_Manager,
    current_guild_id: hikari.Snowflakeish | None,
    targets: Mapping[hikari.Snowflake, VoiceTargetConfig],
) -> tuple[GuildScopedChannelSummary, GuildScopedChannelSummary]:
    """Resolve each text channel once for both summaries, preserving configured order."""
    text: dict[hikari.Snowflake, hikari.Snowflake | None] = {}
    voice: dict[hikari.Snowflake, hikari.Snowflake] = {}
    for channel_id in channels:
        if channel_id in text:
            continue
        guild_id = _cached_channel_guild_id(manager, channel_id)
        text[channel_id] = guild_id
        if guild_id is None:
            continue
        target = targets.get(guild_id)
        if target and target.relay_tts_enabled and target.primary_tts_channel == channel_id:
            voice.setdefault(target.voice_channel, guild_id)
    return (
        _guild_scoped_channel_summary(text, current_guild_id),
        _guild_scoped_channel_summary(voice, current_guild_id),
    )


def _default_relay_lines(
    manager: App_Manager,
    *,
    current_guild_id: hikari.Snowflakeish | None = None,
    voice_target_service: RelayVoiceTargetService | None = None,
) -> tuple[str, ...]:
    text, voice = _relay_summaries(
        manager_default_chat_channels(manager),
        manager=manager,
        current_guild_id=current_guild_id,
        targets=voice_target_service.voice_targets() if voice_target_service is not None else {},
    )
    return f"Text: {_relay_summary_display(text)}", f"Voice: {_relay_summary_display(voice)}"


def _app_relay_lines(
    app: App,
    manager: App_Manager,
    *,
    current_guild_id: hikari.Snowflakeish | None = None,
    voice_target_service: RelayVoiceTargetService | None = None,
) -> tuple[str, ...]:
    targets: Mapping[hikari.Snowflake, VoiceTargetConfig] = (
        voice_target_service.voice_targets() if voice_target_service is not None else {}
    )
    override_text, override_voice = _relay_summaries(
        app_override_channels(app), manager=manager, current_guild_id=current_guild_id, targets=targets
    )
    default_text, default_voice = _relay_summaries(
        manager_default_chat_channels(manager), manager=manager, current_guild_id=current_guild_id, targets=targets
    )
    lines = [
        f"Support: {app.chat_relay_support.display_value}",
        f"Text: {_relay_summary_display(override_text)}",
        f"Voice: {_relay_summary_display(override_voice)}",
        f"Default: {_channel_display(default_text.current)} | {_channel_display(default_voice.current)}",
    ]
    if app.relay_advancements_enabled is not None:
        lines.append(
            f"{app.relay_advancement_term_plural}: {'Enabled' if app.relay_advancements_enabled else 'Disabled'}"
        )
    return tuple(lines)


def render_landing(
    host: AppManageRenderHost,
    *,
    layout: EditorLayout,
    actor_user_id: int,
    acl: Access_Control,
    manager: App_Manager,
    state: AppManageState,
    status: EditorStatus | None,
    current_guild_id: hikari.Snowflakeish | None = None,
) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
    view = build_landing_view(manager=manager, state=state)
    embed = hikari.Embed(
        title=_editor_title("App Manager", status=status),
        color=0x4B5563,
    )
    embed.description = (
        "Browse apps and relay defaults." if view.apps.visible else "Use the Portal to create an instance."
    )
    embed.add_field(
        name="Relay",
        value=_display_value(
            _default_relay_lines(
                manager,
                current_guild_id=current_guild_id,
                voice_target_service=host._voice_target_service,
            )
        ),
        inline=True,
    )
    embed.add_field(name="Apps", value=f"{len(manager.apps)} loaded", inline=True)
    embed.add_field(name=EMBED_SPACER, value=EMBED_SPACER, inline=True)
    can_manage_relay = acl.can(actor_user_id, APP_MANAGE_ACTION_LEVELS[AppManageActionKind.OPEN_RELAY])

    if view.apps.visible:
        layout.add_text_select(
            host._build_state_action(
                AppManageActionKind.OPEN_APP,
                AppManageState(mode=AppManageMode.LANDING, page=view.apps.page_state.page),
            ),
            options=[
                EditorSelectOption(
                    label=_component_text(app.friendly),
                    value=app.name,
                    description=_component_text(_app_option_description(app)),
                )
                for app in view.apps.visible
            ],
            placeholder="Choose an app to manage",
        )
    layout.add_buttons(
        EditorButton(
            host._build_state_action(AppManageActionKind.OPEN_RELAY, state),
            "Manage Relay",
            style=hikari.ButtonStyle.PRIMARY,
            is_disabled=not can_manage_relay,
        ),
    )

    prev_action = None
    next_action = None
    if view.apps.page_state.total_pages > 1:
        prev_action = host._build_state_action(
            AppManageActionKind.PAGE,
            AppManageState(mode=AppManageMode.LANDING, page=max(0, view.apps.page_state.page - 1)),
        )
        next_action = host._build_state_action(
            AppManageActionKind.PAGE,
            AppManageState(
                mode=AppManageMode.LANDING,
                page=min(view.apps.page_state.total_pages - 1, view.apps.page_state.page + 1),
            ),
        )
    layout.page_footer(
        host._action_codec.build(AppManageActionKind.CLOSE, page=0),
        page_state=view.apps.page_state,
        prev_action=prev_action,
        next_action=next_action,
    )
    return embed, layout.build()


def render_home(
    host: AppManageRenderHost,
    *,
    layout: EditorLayout,
    actor_user_id: int,
    acl: Access_Control,
    manager: App_Manager,
    state: AppManageState,
    status: EditorStatus | None,
    current_guild_id: hikari.Snowflakeish | None = None,
) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
    assert state.app_name is not None
    app = manager.apps[state.app_name]

    embed = hikari.Embed(
        title=_editor_title(f"{app.friendly} Manager", status=status),
        color=app.manage_embed_color,
    )
    embed.description = "\n".join(
        [
            _app_summary_line(app),
            f"{EMBED_SUBTEXT}{_app_option_description(app)}",
        ]
    )
    embed.add_field(name="App", value=_display_value(_app_status_lines(app)), inline=False)
    if app.supports_chat_relay:
        embed.add_field(
            name="Relay",
            value=_display_value(
                _app_relay_lines(
                    app,
                    manager,
                    current_guild_id=current_guild_id,
                    voice_target_service=host._voice_target_service,
                )
            ),
            inline=False,
        )

    layout.add_button(
        host._build_state_action(AppManageActionKind.TOGGLE_APP, state),
        "Disable App" if app.cfg.enabled else "Enable App",
        style=hikari.ButtonStyle.PRIMARY,
        is_disabled=not acl.can(actor_user_id, APP_MANAGE_ACTION_LEVELS[AppManageActionKind.TOGGLE_APP]),
    )
    if app.supports_chat_relay:
        layout.next_row().add_button(
            host._build_state_action(AppManageActionKind.OPEN_RELAY, state),
            "Manage Relay",
            style=hikari.ButtonStyle.PRIMARY,
            is_disabled=not acl.can(actor_user_id, APP_MANAGE_ACTION_LEVELS[AppManageActionKind.OPEN_RELAY]),
        )
    layout.page_footer(
        host._action_codec.build(AppManageActionKind.CLOSE, page=state.page),
        page_state=EditorPageState(page=0, total_pages=1),
        extra_buttons=(EditorButton(host._build_state_action(AppManageActionKind.REFRESH, state), "Refresh"),),
    )
    rows = layout.build()
    # Native links have no action or custom ID.
    for label, tab in _portal_links(app):
        rows[0].add_link_button(current_node_app_url(app.name, tab=tab), label=label)
    return embed, rows


def render_relay(
    host: AppManageRenderHost,
    *,
    layout: EditorLayout,
    actor_user_id: int,
    acl: Access_Control,
    manager: App_Manager,
    state: AppManageState,
    status: EditorStatus | None,
    current_guild_id: hikari.Snowflakeish | None = None,
) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
    can_manage_relay = acl.can(actor_user_id, APP_MANAGE_ACTION_LEVELS[AppManageActionKind.SAVE_RELAY_CHANNEL])
    if state.app_name is None:
        embed = hikari.Embed(
            title=_editor_title("Default Relay", status=status),
            color=0x4B5563,
        )
        description_lines = [
            "Default relay routing.",
            f"{EMBED_SUBTEXT}Apps use this server's default unless they have a custom channel here.",
        ]
        if current_guild_id is None:
            description_lines.append(f"{EMBED_SUBTEXT}Open this editor in a server to manage guild relay channels.")
        else:
            description_lines.append(f"{EMBED_SUBTEXT}Selections below only change relay routing for this server.")
            if host._voice_target_service is None:
                description_lines.append(f"{EMBED_SUBTEXT}Voice relay editing is unavailable on this node.")
        embed.description = "\n".join(description_lines)
        embed.add_field(
            name="Relay",
            value=_display_value(
                _default_relay_lines(
                    manager,
                    current_guild_id=current_guild_id,
                    voice_target_service=host._voice_target_service,
                )
            ),
            inline=False,
        )
        if can_manage_relay and current_guild_id is not None:
            layout.add_channel_select(
                host._build_state_action(AppManageActionKind.SAVE_RELAY_CHANNEL, state),
                channel_types=RELAY_TEXT_CHANNEL_TYPES,
                placeholder="Choose default relay text channel for this server",
            )
            if host._voice_target_service is not None:
                layout.add_channel_select(
                    host._build_state_action(AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL, state),
                    channel_types=RELAY_VOICE_CHANNEL_TYPES,
                    placeholder="Choose default relay voice channel for this server",
                )
            layout.next_row().add_buttons(
                EditorButton(
                    host._build_state_action(AppManageActionKind.CLEAR_RELAY_CHANNEL, state),
                    "Remove This Guild Default",
                    style=hikari.ButtonStyle.SECONDARY,
                )
            )
        layout.page_footer(
            host._action_codec.build(AppManageActionKind.CLOSE, page=0),
            page_state=EditorPageState(page=0, total_pages=1, is_subpage=True),
            back_action=host._build_state_action(
                AppManageActionKind.BACK_LANDING,
                AppManageState(mode=AppManageMode.LANDING, page=state.page),
            ),
            back_label="Back",
            extra_buttons=(EditorButton(host._build_state_action(AppManageActionKind.REFRESH, state), "Refresh"),),
        )
        return embed, layout.build()

    app = manager.apps[state.app_name]
    embed = hikari.Embed(
        title=_editor_title(f"{app.friendly} Relay", status=status),
        color=app.manage_embed_color,
    )
    description_lines = [
        _app_summary_line(app),
        f"{EMBED_SUBTEXT}Relay routing for this app.",
    ]
    if current_guild_id is None:
        description_lines.append(f"{EMBED_SUBTEXT}Open this editor in a server to manage guild relay channels.")
    else:
        description_lines.append(f"{EMBED_SUBTEXT}Selections below only change relay routing for this server.")
        if host._voice_target_service is None:
            description_lines.append(f"{EMBED_SUBTEXT}Voice relay editing is unavailable on this node.")
    embed.description = "\n".join(description_lines)
    embed.add_field(name="App", value=_display_value(_app_status_lines(app)), inline=False)
    if not app.supports_chat_relay:
        embed.add_field(name="Relay", value="Unsupported", inline=False)
    else:
        embed.add_field(
            name="Relay",
            value=_display_value(
                _app_relay_lines(
                    app,
                    manager,
                    current_guild_id=current_guild_id,
                    voice_target_service=host._voice_target_service,
                )
            ),
            inline=False,
        )
    if can_manage_relay and app.supports_chat_relay:
        relay_buttons: list[EditorButton] = []
        if current_guild_id is not None:
            layout.add_channel_select(
                host._build_state_action(AppManageActionKind.SAVE_RELAY_CHANNEL, state),
                channel_types=RELAY_TEXT_CHANNEL_TYPES,
                placeholder=f"Choose relay text channel for {app.friendly}",
            )
            if host._voice_target_service is not None:
                layout.add_channel_select(
                    host._build_state_action(AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL, state),
                    channel_types=RELAY_VOICE_CHANNEL_TYPES,
                    placeholder=f"Choose relay voice channel for {app.friendly}",
                )
            relay_buttons.append(
                EditorButton(
                    host._build_state_action(AppManageActionKind.CLEAR_RELAY_CHANNEL, state),
                    "Remove This Guild Relay",
                    style=hikari.ButtonStyle.SECONDARY,
                )
            )
        if app.supports_relay_advancements:
            relay_buttons.append(
                EditorButton(
                    host._build_state_action(AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS, state),
                    (
                        f"Disable {app.relay_advancement_term_plural}"
                        if app.relay_advancements_enabled
                        else f"Enable {app.relay_advancement_term_plural}"
                    ),
                    style=hikari.ButtonStyle.SECONDARY,
                )
            )
        if relay_buttons:
            layout.next_row().add_buttons(*relay_buttons)
    layout.page_footer(
        host._action_codec.build(AppManageActionKind.CLOSE, page=0),
        page_state=EditorPageState(page=0, total_pages=1, is_subpage=True),
        back_action=host._build_state_action(
            AppManageActionKind.BACK_HOME,
            AppManageState(mode=AppManageMode.HOME, page=state.page, app_name=app.name),
        ),
        back_label="Back",
        extra_buttons=(EditorButton(host._build_state_action(AppManageActionKind.REFRESH, state), "Refresh"),),
    )
    return embed, layout.build()


def build_landing_view(*, manager: App_Manager, state: AppManageState) -> LandingView:
    return LandingView(apps=paginate(_all_apps(manager), state.page))
