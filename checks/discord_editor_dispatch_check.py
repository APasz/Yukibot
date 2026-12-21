from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import hikari
import pytest
from hikari_ui import EditorRequest, EditorResponse

from _manager import App_Manager
from _security import Access_Control
from apps._app import App
from cmd_app_manage import (
    AppManageActionKind,
    AppManageMode,
    AppManageService,
    AppManageState,
)
from cmd_voice import (
    VoiceAdminActionKind,
    VoiceAdminEditorService,
    VoiceAdminSection,
    VoiceAdminState,
    VoiceSettingsActionKind,
    VoiceSettingsEditorService,
    VoiceSettingsSection,
    _voice_entry_selection_value,
    _voice_pronunciation_value,
    _voice_admin_state_value,
)
from cmd_voice_common import PronunciationFormat, PronunciationOverride, TextSubstitutionRule
from cmd_voice_service import VoiceTTSService


def _request(action: str, *, values: tuple[str, ...] = ()) -> EditorRequest:
    interaction = Mock(
        spec=hikari.ComponentInteraction,
        message=SimpleNamespace(id=hikari.Snowflake(456)),
        channel_id=hikari.Snowflake(789),
        guild_id=hikari.Snowflake(100),
        create_modal_response=AsyncMock(),
    )
    return EditorRequest(
        interaction=interaction,
        action=action,
        scope_id=hikari.Snowflake(456),
        user_id=hikari.Snowflake(123),
        locale=hikari.Locale.EN_GB,
        values=values,
    )


@pytest.mark.parametrize(
    ("kind", "section", "field"),
    [
        (VoiceAdminActionKind.SELECT_SUBSTITUTION, VoiceAdminSection.SUBSTITUTIONS, "substitution_source"),
        (VoiceAdminActionKind.SELECT_PRONUNCIATION, VoiceAdminSection.PRONUNCIATIONS, "pronunciation_value"),
        (VoiceAdminActionKind.SELECT_PROTECTED, VoiceAdminSection.PROTECTED, "protected_token"),
        (VoiceAdminActionKind.SELECT_LINK_HOST, VoiceAdminSection.LINKS, "link_host"),
    ],
)
@pytest.mark.parametrize("exists", [True, False])
def test_voice_admin_entry_selection_resolves_bounded_values_and_rejects_removed_entries(
    kind: VoiceAdminActionKind, section: VoiceAdminSection, field: str, exists: bool
) -> None:
    service = VoiceAdminEditorService()
    source = "café" * 60
    voice = "custom-voice"
    pronunciation = PronunciationOverride(PronunciationFormat.TEXT, "spoken")
    voice_tts = Mock(spec=VoiceTTSService)
    voice_tts.global_text_substitutions.return_value = {source: TextSubstitutionRule(source, "spoken")} if exists else {}
    voice_tts.all_global_pronunciations.return_value = {voice: {source: pronunciation}} if exists else {}
    voice_tts.global_protected_text_tokens.return_value = [source] if exists else []
    voice_tts.voice_link_host_labels.return_value = {source: "spoken"} if exists else {}
    selected_key = _voice_pronunciation_value(voice, source) if kind is VoiceAdminActionKind.SELECT_PRONUNCIATION else source
    state = VoiceAdminState(section=section, page=0)
    req = _request(
        service._action_codec.build(kind, value=_voice_admin_state_value(state)),
        values=(_voice_entry_selection_value(selected_key),),
    )
    selection = service._selection_state_for_message(456)
    setattr(selection, field, "previous")
    with (
        patch.object(service, "_require_acl", return_value=Mock(perm_check=AsyncMock())),
        patch.object(service, "_require_voice_tts", return_value=voice_tts),
        patch.object(service, "_action_response", new_callable=AsyncMock, return_value=EditorResponse.update("selected")) as render,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert getattr(selection, field) == (selected_key if exists else "previous")
    assert render.await_count == int(exists)
    if not exists:
        assert "no longer exists" in result.content


@pytest.mark.parametrize(
    ("kind", "section", "field"),
    [
        (VoiceSettingsActionKind.SELECT_SUBSTITUTION, VoiceSettingsSection.SUBSTITUTIONS, "substitution_source"),
        (VoiceSettingsActionKind.SELECT_PRONUNCIATION, VoiceSettingsSection.PRONUNCIATIONS, "pronunciation_source"),
    ],
)
@pytest.mark.parametrize("exists", [True, False])
def test_personal_entry_selection_resolves_bounded_values_and_rejects_removed_entries(
    kind: VoiceSettingsActionKind, section: VoiceSettingsSection, field: str, exists: bool
) -> None:
    service = VoiceSettingsEditorService()
    source = "café" * 60
    voice_tts = Mock(spec=VoiceTTSService)
    voice_tts.user_text_substitutions.return_value = {source: TextSubstitutionRule(source, "spoken")} if exists else {}
    voice_tts.user_pronunciations.return_value = (
        {source: PronunciationOverride(PronunciationFormat.TEXT, "spoken")} if exists else {}
    )
    voice_tts.user_voice_variant.return_value = ("custom-voice", None)
    req = _request(service._action_codec.build(kind, value=section.value), values=(_voice_entry_selection_value(source),))
    selection = service._selection_state_for_message(456)
    setattr(selection, field, "previous")
    with (
        patch.object(service, "_require_acl", return_value=Mock(perm_check=AsyncMock())),
        patch.object(service, "_require_voice_tts", return_value=voice_tts),
        patch.object(
            service, "_build_editor_response", new_callable=AsyncMock, return_value=EditorResponse.update("selected")
        ) as render,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert getattr(selection, field) == (source if exists else "previous")
    assert render.await_count == int(exists)
    if not exists:
        assert "no longer exists" in result.content


@pytest.mark.parametrize("mode", ["st", "sc", "md", "ct"])
def test_retired_app_views_cannot_be_refreshed(mode: str) -> None:
    service = AppManageService()
    req = _request(service._action_codec.build(AppManageActionKind.REFRESH, value=f"{mode}~test-app"))
    result = asyncio.run(service._on_editor_action(req, {}))
    assert result is not None and result.content == "App manager state is invalid."


@pytest.mark.parametrize(
    ("mode", "actions"),
    [
        ("ld", ("ca",)),
        ("hm", ("da", "om", "os", "ua")),
        ("ct", ("cs", "cm", "ci")),
        ("st", ("ss", "ws", "us", "rv", "oc", "sa", "bs")),
        ("md", ("dm", "mw", "rm", "ru", "sm", "tc", "td", "tm")),
    ],
)
def test_retired_app_buttons_are_rejected_before_dispatch(mode: str, actions: tuple[str, ...]) -> None:
    service = AppManageService()
    app_name = "" if mode == "ld" else "test-app"
    for action in actions:
        req = _request(f"{action}|0|{mode}~{app_name}")
        assert not asyncio.run(service._authorise_editor_action(req, {})), action


def _app_component(service: AppManageService, action: str, *, expired: bool = False) -> Mock:
    editor = service._editor
    created_at = editor.clock()
    if expired:
        assert editor.timeout is not None
        created_at -= editor.timeout
    return Mock(
        spec=hikari.ComponentInteraction,
        custom_id=editor.codec.build(action, scope_id=123, user_id=123),
        user=SimpleNamespace(id=hikari.Snowflake(123)),
        member=None,
        message=SimpleNamespace(id=hikari.Snowflake(456), created_at=created_at),
        locale=hikari.Locale.EN_GB,
        values=(),
        create_initial_response=AsyncMock(),
        edit_initial_response=AsyncMock(),
    )


@pytest.mark.parametrize("expired", [False, True])
def test_app_editor_closes_or_expires_without_resolving_an_app(expired: bool) -> None:
    service = AppManageService()
    manager = Mock(spec=App_Manager)
    acl = Mock(spec=Access_Control)
    acl.can.return_value = True
    action = service._action_codec.build(AppManageActionKind.CLOSE)
    interaction = _app_component(service, action, expired=expired)
    assert asyncio.run(service.route_component(interaction, bot=Mock(), acl=acl, manager=manager))
    editor = service._editor
    expected = editor.strings_for_locale(hikari.Locale.EN_GB).expired if expired else "App manager closed."
    assert interaction.create_initial_response.await_args.args == (hikari.ResponseType.MESSAGE_UPDATE, expected)
    assert interaction.create_initial_response.await_args.kwargs["components"] == []
    assert editor.session_store.get_session_deadline(interaction.message.id) is None
    manager.get.assert_not_called()


@pytest.mark.parametrize("allowed", [False, True])
def test_discord_app_toggle_checks_permissions_before_mutating_the_app(allowed: bool) -> None:
    service = AppManageService()
    app = SimpleNamespace(name="test", friendly="Test", cfg=SimpleNamespace(enabled=True))
    manager = Mock(spec=App_Manager, apps={app.name: app})
    acl = Mock(spec=Access_Control)
    acl.can.return_value = allowed
    state = AppManageState(mode=AppManageMode.HOME, page=0, app_name=app.name)
    interaction = _app_component(service, service._build_state_action(AppManageActionKind.TOGGLE_APP, state))
    with patch.object(service, "_action_response", return_value=EditorResponse.update("Disabled.")) as render:
        assert asyncio.run(service.route_component(interaction, bot=Mock(), acl=acl, manager=manager))

    acl.can.assert_called_once_with(123, Access_Control.LvL.sudo)
    if allowed:
        manager.toggle.assert_called_once_with(app.name, False)
        assert render.call_args.kwargs["status"] == "Test: Disabled."
    else:
        manager.toggle.assert_not_called()
        render.assert_not_called()


@pytest.mark.parametrize(
    ("mode", "kind"),
    [
        (AppManageMode.HOME, AppManageActionKind.REFRESH),
        (AppManageMode.HOME, AppManageActionKind.TOGGLE_APP),
        (AppManageMode.HOME, AppManageActionKind.OPEN_RELAY),
        (AppManageMode.RELAY, AppManageActionKind.REFRESH),
        (AppManageMode.RELAY, AppManageActionKind.SAVE_RELAY_CHANNEL),
        (AppManageMode.RELAY, AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL),
        (AppManageMode.RELAY, AppManageActionKind.CLEAR_RELAY_CHANNEL),
        (AppManageMode.RELAY, AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS),
    ],
)
def test_removed_app_closes_without_following_a_lookup_alias(mode: AppManageMode, kind: AppManageActionKind) -> None:
    service = AppManageService()
    manager = Mock(spec=App_Manager, apps={})
    state = AppManageState(mode=mode, page=0, app_name="removed")
    req = _request(service._build_state_action(kind, state), values=("789",))
    result = asyncio.run(service._on_editor_action(req, {"manager": manager, "acl": Mock(spec=Access_Control)}))
    assert result is not None and result.components == []
    assert result.content == "This app is no longer available."
    manager.get.assert_not_called()
    manager.toggle.assert_not_called()


@pytest.mark.parametrize("kind", [
    AppManageActionKind.SAVE_RELAY_CHANNEL,
    AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL,
    AppManageActionKind.CLEAR_RELAY_CHANNEL,
])
def test_relay_lookup_does_not_modify_a_replaced_instance(kind: AppManageActionKind) -> None:
    service = AppManageService()
    voice = Mock()
    service.set_voice_target_service(voice)
    channels = (hikari.Snowflake(101),)
    app = Mock(spec=App, supports_chat_relay=True, chat_channels=channels, chat_channel_overrides=channels)
    app.name = "example"
    manager = Mock(spec=App_Manager, apps={app.name: app}, default_chat_channels=(), default_chat_channel=None)
    state = AppManageState(mode=AppManageMode.RELAY, page=0, app_name=app.name)
    req = _request(service._build_state_action(kind, state), values=("202",))

    async def resolve(*, bot: hikari.GatewayBot, channel_id: hikari.Snowflake) -> hikari.GuildChannel:
        if channel_id == 101:
            manager.apps[app.name] = Mock(spec=App)
        elif kind is AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL:
            return Mock(spec=hikari.GuildVoiceChannel, guild_id=req.interaction.guild_id, type=hikari.ChannelType.GUILD_VOICE)
        return Mock(spec=hikari.GuildTextChannel, guild_id=req.interaction.guild_id, type=hikari.ChannelType.GUILD_TEXT)

    with patch.object(AppManageService, "_resolve_channel", side_effect=resolve):
        result = asyncio.run(service._on_editor_action(req, {
            "manager": manager, "acl": Mock(spec=Access_Control), "bot": Mock(spec=hikari.GatewayBot),
        }))
    assert result is not None and result.content == "This app is no longer available."
    manager.set_app_chat_channels.assert_not_called()
    voice.set_voice_target_config.assert_not_called()


@pytest.mark.parametrize(("kind", "channel_type"), [
    (AppManageActionKind.SAVE_RELAY_CHANNEL, hikari.ChannelType.GUILD_VOICE),
    (AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL, hikari.ChannelType.GUILD_TEXT),
])
def test_relay_channel_type_must_match_the_picker(kind: AppManageActionKind, channel_type: hikari.ChannelType) -> None:
    service = AppManageService()
    voice = Mock()
    service.set_voice_target_service(voice)
    manager = Mock(spec=App_Manager, default_chat_channels=(), default_chat_channel=None)
    state = AppManageState(mode=AppManageMode.RELAY, page=0)
    req = _request(service._build_state_action(kind, state), values=("202",))
    channel = Mock(spec=hikari.GuildChannel, guild_id=req.interaction.guild_id, type=channel_type)
    with patch.object(service, "_resolve_channel", return_value=channel):
        result = asyncio.run(service._on_editor_action(req, {
            "manager": manager, "acl": Mock(spec=Access_Control), "bot": Mock(spec=hikari.GatewayBot),
        }))
    assert result is not None and "channel from this server" in str(result.content)
    manager.set_default_chat_channels.assert_not_called()
    voice.set_voice_target_config.assert_not_called()


def test_voice_admin_permission_failure_precedes_modal_or_service_mutations() -> None:
    service = VoiceAdminEditorService()
    voice_tts = Mock(spec=VoiceTTSService)
    acl = Mock()
    acl.perm_check = AsyncMock(side_effect=PermissionError("denied"))
    req = _request(service._action_codec.build(VoiceAdminActionKind.ADD_MODEL))
    with (
        patch.object(service, "_require_acl", return_value=acl),
        patch.object(service, "_require_voice_tts", return_value=voice_tts),
    ):
        with pytest.raises(PermissionError, match="denied"):
            asyncio.run(service._on_editor_action(req, {}))

    cast(AsyncMock, req.interaction.create_modal_response).assert_not_awaited()
    assert not voice_tts.mock_calls


def test_voice_admin_rejects_invalid_state_before_removing_a_model() -> None:
    service = VoiceAdminEditorService()
    voice_tts = Mock(spec=VoiceTTSService)
    acl = Mock(perm_check=AsyncMock())
    req = _request(service._action_codec.build(VoiceAdminActionKind.REMOVE_MODEL, value="invalid"), values=("model",))
    with (
        patch.object(service, "_require_acl", return_value=acl),
        patch.object(service, "_require_voice_tts", return_value=voice_tts),
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert result.content == "Voice admin state is invalid."
    assert not voice_tts.mock_calls


@pytest.mark.parametrize(
    "kind", [VoiceAdminActionKind.CLEAR_GUILD_VOICE_CHANNEL, VoiceAdminActionKind.CLEAR_PRIMARY_TTS_CHANNEL]
)
def test_clearing_required_voice_channels_discards_pending_configuration(kind: VoiceAdminActionKind) -> None:
    service = VoiceAdminEditorService()
    voice_tts = Mock(spec=VoiceTTSService)
    acl = Mock(perm_check=AsyncMock())
    state = VoiceAdminState(section=VoiceAdminSection.CHANNELS, page=0)
    selection = service._selection_state_for_message(456)
    selection.pending_voice_channel_id = 1
    selection.pending_primary_tts_channel_id = 2
    selection.pending_secondary_tts_channel_id = 3
    req = _request(service._action_codec.build(kind, value=_voice_admin_state_value(state)))
    with (
        patch.object(service, "_require_acl", return_value=acl),
        patch.object(service, "_require_voice_tts", return_value=voice_tts),
        patch.object(
            service, "_build_editor_response", new_callable=AsyncMock, return_value=EditorResponse.update("cleared")
        ),
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    voice_tts.remove_voice_target_config.assert_called_once_with(hikari.Snowflake(100))
    assert selection.pending_voice_channel_id is None
    assert selection.pending_primary_tts_channel_id is None
    assert selection.pending_secondary_tts_channel_id is None
