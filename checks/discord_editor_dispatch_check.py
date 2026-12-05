from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import hikari
import pytest
from hikari_ui import EditorRequest, EditorResponse

from apps._app import App
from cmd_app_manage import (
    AppManageActionKind,
    AppManageMode,
    AppManageService,
    AppManageState,
    _state_value,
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


@pytest.mark.parametrize("mode", [AppManageMode.SETTINGS, AppManageMode.SETTING_CHOICES])
@pytest.mark.parametrize("setting_exists", [False, True])
def test_refresh_returns_reloaded_settings_state_and_status(mode: AppManageMode, setting_exists: bool) -> None:
    service = AppManageService()
    app = Mock(spec=App, name="test-app")
    app.name = "test-app"
    app.friendly = "Test App"
    app.settings = Mock()
    setting = Mock(key="difficulty")
    app.settings.app.settings_page_options = (setting,)
    manager = Mock()
    manager.get.return_value = app
    state = AppManageState(mode=mode, page=3, app_name=app.name, selected_setting_index=0)
    req = _request(service._action_codec.build(AppManageActionKind.REFRESH, page=state.page, value=_state_value(state)))
    expected = EditorResponse.update("settings")
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=Mock()),
        patch.object(service, "_require_bot", return_value=Mock()),
        patch.object(service, "_selected_setting", return_value=setting if setting_exists else None),
        patch.object(service, "_build_editor_response", return_value=expected) as render,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is expected
    app.settings.load.assert_called_once_with(123)
    assert render.call_count == 1
    assert render.call_args.kwargs["status"] == "Test App settings reloaded from disk."
    assert render.call_args.kwargs["current_guild_id"] == 100
    next_state = render.call_args.kwargs["state"]
    missing_choice = mode is AppManageMode.SETTING_CHOICES and not setting_exists
    assert next_state.mode is (AppManageMode.SETTINGS if missing_choice else mode)
    assert next_state.page == (0 if missing_choice else 3)


def test_close_app_editor_releases_its_lock_without_resolving_an_app() -> None:
    service = AppManageService()
    manager = Mock()
    req = _request(
        service._action_codec.build(
            AppManageActionKind.CLOSE, value=_state_value(AppManageState(mode=AppManageMode.LANDING, page=0))
        )
    )
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=Mock()),
        patch.object(service, "_require_bot", return_value=Mock()),
        patch.object(service, "_release_app_lock") as release,
        patch.object(service, "_clear_pending_upload_request") as clear,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert result.content == "App manager closed."
    release.assert_called_once_with(message_id=hikari.Snowflake(456))
    clear.assert_called_once_with(channel_id=hikari.Snowflake(789), user_id=hikari.Snowflake(123))
    manager.get.assert_not_called()


def test_app_creation_opens_modal_before_an_instance_exists() -> None:
    service = AppManageService()
    manager = Mock()
    manager.list_create_scopes.return_value = ("minecraft",)
    state = AppManageState(mode=AppManageMode.CREATE, page=0)
    req = _request(
        service._action_codec.build(AppManageActionKind.SELECT_CREATE_SCOPE, value=_state_value(state)),
        values=("minecraft",),
    )
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=Mock()),
        patch.object(service, "_require_bot", return_value=Mock()),
        patch.object(service, "_open_create_modal", new_callable=AsyncMock) as open_modal,
    ):
        assert asyncio.run(service._on_editor_action(req, {})) is None

    assert open_modal.await_args is not None
    assert open_modal.await_args.kwargs["state"].app_name == "minecraft"
    manager.get.assert_not_called()


@pytest.mark.parametrize(
    "kind",
    [
        AppManageActionKind.OPEN_RELAY,
        AppManageActionKind.SAVE_RELAY_CHANNEL,
        AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL,
        AppManageActionKind.CLEAR_RELAY_CHANNEL,
        AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS,
    ],
)
def test_relay_actions_report_an_app_removed_while_the_editor_was_open(kind: AppManageActionKind) -> None:
    service = AppManageService()
    manager = Mock()
    manager.get.side_effect = ValueError("App no longer exists.")
    mode = AppManageMode.HOME if kind is AppManageActionKind.OPEN_RELAY else AppManageMode.RELAY
    state = AppManageState(mode=mode, page=0, app_name="removed-app")
    req = _request(service._action_codec.build(kind, value=_state_value(state)), values=("789",))
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=Mock()),
        patch.object(service, "_require_bot", return_value=Mock()),
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert result.content == "App no longer exists."
    manager.get.assert_called_once_with("removed-app")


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


@pytest.mark.parametrize(
    ("kind", "operation_name", "requires_stopped_app"),
    [
        (AppManageActionKind.TOGGLE_MOD, "toggle_mod", True),
        (AppManageActionKind.TOGGLE_COREMOD, "toggle_coremod", False),
        (AppManageActionKind.TOGGLE_DOWNLOADABLE, "toggle_downloadable", False),
    ],
)
def test_mod_toggles_preserve_mutation_guards(
    kind: AppManageActionKind, operation_name: str, requires_stopped_app: bool
) -> None:
    service = AppManageService()
    app = Mock(spec=App)
    app.name = "test-app"
    app.friendly = "Test App"
    mod = Mock()
    mod.name = "mod"
    mod.friendly = "Mod"
    app.has_mod_manager = Mock()
    app.mods = Mock()
    manager = Mock()
    manager.get.return_value = app
    acl = Mock()
    state = AppManageState(mode=AppManageMode.MODS, page=0, app_name=app.name)
    req = _request(service._action_codec.build(kind, value=_state_value(state)))
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=acl),
        patch.object(service, "_require_bot", return_value=Mock()),
        patch.object(service, "manage_lock_reason", return_value=None),
        patch.object(service, "_build_mods_view", return_value=SimpleNamespace(selected_mod=mod)),
        patch.object(service, "_build_editor_response", return_value=EditorResponse.update("toggled")),
        patch("cmd_app_manage.require_app_stopped_for_mod_mutation") as require_stopped,
        patch(f"cmd_app_manage.{operation_name}", new_callable=AsyncMock, return_value=mod) as operation,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    assert require_stopped.call_count == int(requires_stopped_app)
    operation.assert_awaited_once_with(app.has_mod_manager, "mod", acl=acl, actor_user_id=123)


@pytest.mark.parametrize("kind", [AppManageActionKind.UPDATE_SETTING, AppManageActionKind.REUSE_SETTING])
def test_setting_updates_preserve_recent_values_and_public_notices(kind: AppManageActionKind) -> None:
    service = AppManageService()
    app = Mock(spec=App)
    app.name = "test-app"
    app.friendly = "Test App"
    app.settings = Mock()
    setting = Mock(label="Difficulty")
    view = SimpleNamespace(selected_setting=setting)
    manager = Mock()
    manager.get.return_value = app
    state = AppManageState(mode=AppManageMode.SETTINGS, page=0, app_name=app.name, selected_setting_index=0)
    req = _request(service._action_codec.build(kind, value=_state_value(state)), values=("choice",))
    with (
        patch.object(service, "_require_manager", return_value=manager),
        patch.object(service, "_require_acl", return_value=Mock()),
        patch.object(service, "_require_bot", return_value=Mock()),
        patch.object(service, "_build_settings_view", return_value=view),
        patch.object(service, "_state_for_setting", return_value=state),
        patch.object(service, "_build_editor_response", return_value=EditorResponse.update("updated")),
        patch("cmd_app_manage._setting_can_edit", return_value=True),
        patch("cmd_app_manage._setting_recent_value_at", return_value="recent choice"),
        patch("cmd_app_manage._setting_display_value", return_value="selected choice"),
        patch("cmd_app_manage._public_setting_update_text", return_value="notice"),
        patch("cmd_app_manage._send_public_action_notice", new_callable=AsyncMock) as notice,
    ):
        result = asyncio.run(service._on_editor_action(req, {}))

    assert result is not None
    reuse_recent = kind is AppManageActionKind.REUSE_SETTING
    app.settings.update_setting.assert_called_once_with(
        123, setting, "recent choice" if reuse_recent else "choice", remember_input=True
    )
    assert notice.await_count == int(reuse_recent)
