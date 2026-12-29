from __future__ import annotations

import asyncio
import os
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

import pytest

from _file import file_stamp
from _mod_ops import ArchiveDataEntry, ArchiveEntry, ClientPackValidationError
from apps._app import App
from apps._config import AppVersion, App_Config, SteamUpdateConfig
from apps._installation_models import AppInstanceCreateRequest
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._settings import SettingsConflictError
from apps.sevendays import APP_REGISTRATION, Matchers, SevenDays
from apps.sevendays.client_pack import build_sevendays_client_pack_entries
from apps.sevendays.platform_config import (
    CrossPlatform,
    PLATFORM_PROFILE_NOTICE,
    SevenDaysPlatformConfig,
    configure_platform_file,
    load_platform_config,
    requires_disabled_crossplatform,
)
from checks.app_manage_helpers import managed_app
from checks.storage_helpers import concurrent_edit


@pytest.mark.parametrize(("version", "legacy"), [
    ("1.4", True), ("2.6", True), ("3.0", False), ("3.5.0", False),
    ("A20.7", True), ("Alpha 21.2", True),
])
def test_platform_policy_covers_release_boundary_and_alpha_versions(version: str, legacy: bool) -> None:
    assert requires_disabled_crossplatform(AppVersion(main=version)) is legacy


@pytest.mark.parametrize(("branch", "legacy"), [
    ("v1.4", True), ("v2.6", True), ("v3.0", False), ("v3.5.0", False),
    ("alpha20.7", True), ("alpha21.2", True), ("public", False), ("latest_experimental", False),
])
def test_selected_branch_takes_precedence_over_stale_runtime_version(branch: str, legacy: bool) -> None:
    assert requires_disabled_crossplatform(AppVersion(main="3.5"), branch_id=branch) is legacy


@pytest.mark.parametrize("version", [None, AppVersion(steam_build=123), AppVersion(main="unknown")])
def test_unknown_version_requires_a_recognised_branch(version: AppVersion | None) -> None:
    with pytest.raises(ValueError, match="Cannot determine"):
        requires_disabled_crossplatform(version)
    with pytest.raises(ValueError, match="Cannot determine"):
        requires_disabled_crossplatform(version, branch_id="custom-testing")


@pytest.mark.parametrize("tail", ["", "\r\n"])
def test_enforcement_preserves_comments_other_properties_and_line_endings(tmp_path: Path, tail: str) -> None:
    original = "# Retain this comment\r\nplatform=Steam\r\ncrossplatform= EOS \t\r\nserverplatforms=Steam,LAN," + tail
    pointer = tmp_path / "platform.cfg"
    pointer.write_bytes(original.encode())
    configure_platform_file(tmp_path, version=AppVersion(main="2.6"))
    expected = original.replace("crossplatform= EOS", "crossplatform= NONE").encode()
    assert pointer.read_bytes() == expected
    modified = pointer.stat().st_mtime_ns
    configure_platform_file(tmp_path, version=AppVersion(main="2.6"))
    assert pointer.stat().st_mtime_ns == modified


@pytest.mark.parametrize(("platforms", "expected"), [
    ("Steam,XBL,PSN,", "Steam,XBL,"),
    ("Steam,PSN", "Steam"),
    ("PSN,Steam,LAN", "Steam,LAN"),
    ("Steam, pSn ,XBL,PSN,LAN,", "Steam,XBL,LAN,"),
    ("Steam,PSN_Test,LAN,", "Steam,PSN_Test,LAN,"),
])
@pytest.mark.parametrize("backend", list(CrossPlatform))
def test_steam_setup_removes_only_psn(
    tmp_path: Path, platforms: str, expected: str, backend: CrossPlatform,
) -> None:
    pointer = tmp_path / "platform.cfg"
    prefix = "# serverplatforms=PSN,\r\nplatform=Steam\r\nserverplatforms=\t"
    pointer.write_bytes(f"{prefix}{platforms}  \r\ncrossplatform={backend}".encode())
    configure_platform_file(tmp_path, branch_id="v1.4")
    updated = f"{prefix}{expected}  \r\ncrossplatform=NONE".encode()
    assert pointer.read_bytes() == updated
    modified = pointer.stat().st_mtime_ns
    configure_platform_file(tmp_path, branch_id="v1.4")
    assert pointer.stat().st_mtime_ns == modified


def test_disabled_eos_rejects_stale_psn_until_repaired() -> None:
    original = "platform=Steam\ncrossplatform=NONE\nserverplatforms=Steam, pSn ,PSN_Test,\n"
    parsed = SevenDaysPlatformConfig.parse(original)
    with pytest.raises(ValueError, match="remove PSN from serverplatforms"):
        parsed.validate_compatibility(version=AppVersion(main="1.4"))
    repaired = SevenDaysPlatformConfig.parse(parsed.with_crossplatform(CrossPlatform.NONE))
    repaired.validate_compatibility(version=AppVersion(main="1.4"))
    assert repaired.content == original.replace(" pSn ,", "")
    enabled = SevenDaysPlatformConfig.parse(parsed.with_crossplatform(CrossPlatform.EOS))
    enabled.validate_compatibility(version=AppVersion(main="3.0"))


def test_psn_only_server_cannot_be_silently_emptied(tmp_path: Path) -> None:
    pointer = tmp_path / "platform.cfg"
    original = b"platform=Steam\ncrossplatform=EOS\nserverplatforms=PSN,\n"
    pointer.write_bytes(original)
    configure_platform_file(tmp_path, branch_id="public")
    assert pointer.read_bytes() == original
    with pytest.raises(ValueError, match="serverplatforms"):
        configure_platform_file(tmp_path, branch_id="v1.4")
    assert pointer.read_bytes() == original


def test_modern_enforcement_preserves_choice_and_new_backend_properties(tmp_path: Path) -> None:
    pointer = tmp_path / "platform.cfg"
    pointer.write_text("platform=Steam\ncrossplatform=NONE\nbackendplatform=Kraken\n", encoding="utf-8")
    before = pointer.read_bytes()
    configure_platform_file(tmp_path, version=AppVersion(main="3.0"))
    assert pointer.read_bytes() == before
    pointer.write_bytes(before.replace(b"NONE", b"EOS"))
    configure_platform_file(tmp_path, branch_id="public", previous_crossplatform=CrossPlatform.NONE)
    assert pointer.read_bytes() == before


@pytest.mark.parametrize("content", [
    "platform=Steam\n", "platform=Steam\ncrossplatform=other\n",
    "platform=Steam\ncrossplatform=EOS\ncrossplatform=NONE\n",
    "platform=Steam\n crossplatform=NONE\n", "platform=Steam\ncrossplatform=NONE # ignored?\n",
    "platform=Steam\ncrossplatform=NONE=EOS\n",
])
def test_invalid_platform_config_is_rejected_without_changing_the_file(tmp_path: Path, content: str) -> None:
    pointer = tmp_path / "platform.cfg"
    pointer.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        configure_platform_file(tmp_path, version=AppVersion(main="2.6"))
    assert pointer.read_text(encoding="utf-8") == content


def _platform_app(
    directory: Path, *, version: AppVersion | None = None, steam_update: SteamUpdateConfig | None = None,
) -> SevenDays:
    app = managed_app(SevenDays, App_Config(
        name="sevendays_test", instance_key="test", scope="sevendays", directory=directory, apps_dir=directory,
        version=version, steam_update=steam_update,
    ))
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    app.settings = None
    return app


def test_configs_exposes_profile_notice_and_prevents_reenabling_retired_eos(tmp_path: Path) -> None:
    app = _platform_app(tmp_path, version=AppVersion(main="2.6"))
    pointer = tmp_path / "platform.cfg"
    original = "platform=Steam\ncrossplatform=NONE\n"
    pointer.write_text(original, encoding="utf-8")
    root = next(root for root in app.config_file_roots if root.id == "platform")
    assert root.write_notice == PLATFORM_PROFILE_NOTICE
    assert "restart" not in root.write_notice.lower()
    with pytest.raises(ValueError, match="Set crossplatform=NONE"):
        app.write_config_file("platform/platform.cfg", original.replace("NONE", "EOS"))
    with pytest.raises(ValueError, match="remove PSN from serverplatforms"):
        app.write_config_file("platform/platform.cfg", original + "serverplatforms=Steam,PSN,\n")
    assert pointer.read_text(encoding="utf-8") == original
    app.cfg.version = AppVersion(main="3.0")
    app.write_config_file("platform/platform.cfg", original.replace("NONE", "EOS"))
    assert pointer.read_text(encoding="utf-8").endswith("crossplatform=EOS\n")


def test_alpha_installation_uses_its_steam_branch_before_a_runtime_version_is_known(tmp_path: Path) -> None:
    branch = SteamUpdateConfig(app_id=294420).with_selected_branch("alpha21.2", add_if_missing=True)
    app = _platform_app(tmp_path, steam_update=branch)
    with pytest.raises(ValueError, match="Set crossplatform=NONE"):
        app._validate_platform_config_content("platform=Steam\ncrossplatform=EOS\n")
    app._validate_platform_config_content("platform=Steam\ncrossplatform=NONE\n")


def test_version_detection_does_not_restore_stale_logs_after_a_steam_build_change(tmp_path: Path) -> None:
    app = _platform_app(tmp_path, version=AppVersion(steam_build=456, steam_branch="public"))
    with patch("apps.sevendays.detect_sevendays_version", return_value=AppVersion(main="2.6")) as detect:
        assert app.detect_installed_version() is None
        detect.assert_not_called()
        app.cfg.version = AppVersion(main="3.5", steam_build=456, steam_branch="public")
        assert app.detect_installed_version() == AppVersion(main="2.6")
        detect.assert_called_once()


def test_install_hook_enforces_policy_before_registration(tmp_path: Path) -> None:
    pointer = tmp_path / "platform.cfg"
    pointer.write_text("platform=Steam\ncrossplatform=EOS\n", encoding="utf-8")
    hook = APP_REGISTRATION.template.post_steam_install
    assert hook is not None
    request = AppInstanceCreateRequest(scope="sevendays", instance_key="test", friendly_name="Test", subfolder="test", steam_branch="v2.6")
    asyncio.run(hook(tmp_path, request))
    assert b"crossplatform=NONE" in pointer.read_bytes()


@pytest.mark.parametrize(("version", "backend"), [
    ("2.6", CrossPlatform.NONE), ("3.0", CrossPlatform.NONE), ("3.0", CrossPlatform.EOS),
])
def test_startup_repairs_stale_psn_only_when_eos_is_disabled(
    tmp_path: Path, version: str, backend: CrossPlatform,
) -> None:
    app = _platform_app(tmp_path, version=AppVersion(main=version))
    matchers = Mock(spec=Matchers)
    app._matchers = matchers
    pointer = tmp_path / "platform.cfg"
    original = f"platform=Steam\r\ncrossplatform={backend}\r\nserverplatforms=Steam,XBL,PSN,LAN,\r\n"
    pointer.write_bytes(original.encode())
    expected = original.replace("PSN,", "") if backend is CrossPlatform.NONE else original

    asyncio.run(app._prepare_startup_platform_config())
    assert pointer.read_bytes() == expected.encode()
    matchers.reset_startup.assert_called_once_with(SevenDaysPlatformConfig.parse(expected))
    modified = file_stamp(pointer)
    asyncio.run(app._prepare_startup_platform_config())
    assert file_stamp(pointer) == modified


def test_startup_preserves_concurrent_platform_edits(tmp_path: Path) -> None:
    app = _platform_app(tmp_path, version=AppVersion(main="2.6"))
    pointer = tmp_path / "platform.cfg"
    original = b"platform=Steam\ncrossplatform=NONE\nserverplatforms=Steam,PSN,\n"
    pointer.write_bytes(original)
    with concurrent_edit(pointer, original.replace(b"PSN,", b"XBL,LAN,")), pytest.raises(SettingsConflictError):
        asyncio.run(app.start())


def test_startup_rejects_an_outdated_identity_provider_even_without_a_repair(tmp_path: Path) -> None:
    app = _platform_app(tmp_path, version=AppVersion(main="3.0"))
    pointer = tmp_path / "platform.cfg"
    pointer.write_bytes(b"platform=Steam\ncrossplatform=NONE\n")
    edited = b"platform=Steam\ncrossplatform=EOS\n"

    with (
        patch.object(app, "_validate_platform_config", side_effect=lambda _: pointer.write_bytes(edited)),
        pytest.raises(SettingsConflictError),
    ):
        asyncio.run(app._prepare_startup_platform_config())
    assert pointer.read_bytes() == edited


@pytest.mark.parametrize(("original", "message"), [
    (b"platform=Steam\ncrossplatform=EOS\nserverplatforms=Steam,PSN,\n", "Set crossplatform=NONE"),
    (b"platform=Steam\ncrossplatform=NONE\nserverplatforms=PSN,\n", "Add another platform"),
])
def test_startup_rejects_existing_incompatible_config_without_launch_or_migration(
    tmp_path: Path, original: bytes, message: str,
) -> None:
    app = _platform_app(tmp_path, version=AppVersion(main="2.6"))
    (tmp_path / "platform.cfg").write_bytes(original)
    with patch.object(app, "_std_launch", new_callable=AsyncMock) as launch, pytest.raises(ValueError, match=message):
        asyncio.run(app.start())
    launch.assert_not_awaited()
    assert (tmp_path / "platform.cfg").read_bytes() == original


def _matcher(content: str) -> tuple[Any, Matchers]:
    app = cast(Any, object.__new__(SevenDays))
    app._profile_storage_lock = Lock()
    app.name = "sevendays_test"
    app._tail_matchers = set()
    app._console_response_matchers = set()
    app._console_response_resetters = set()
    app._server_ready = asyncio.Event()
    app._startup_error = None
    matcher = Matchers(app)
    matcher.reset_startup(SevenDaysPlatformConfig.parse(content))
    return app, matcher


@pytest.mark.parametrize("reverse", [False, True])
def test_readiness_requires_world_and_every_enabled_registration_in_any_order(reverse: bool) -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=EOS\n")
        await matcher.match_ready("INF StartAsServer")
        assert not app._server_ready.is_set()
        lines = ["INF StartGame done", "INF [Steamworks.NET] GameServer.LogOn successful", "INF [EOS] Server registered, session: abc, 56 attributes"]
        if reverse:
            lines.reverse()
        for index, line in enumerate(lines):
            await matcher.match_ready(line)
            assert app._server_ready.is_set() is (index == len(lines) - 1)
        app._server_ready.clear()
        matcher.reset_startup(SevenDaysPlatformConfig.parse("platform=Steam\ncrossplatform=NONE\n"))
        await matcher.match_ready("INF StartGame done")
        assert not app._server_ready.is_set()
        await matcher.match_ready("INF [Steamworks.NET] GameServer.LogOn successful")
        assert app._server_ready.is_set()
    asyncio.run(exercise())


def test_registration_failure_after_world_loading_does_not_report_started() -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=EOS\n")
        await matcher.match_ready("INF StartGame done")
        await matcher.match_ready("ERR [EOS] Failed registering session on backend: MissingFeature")
        await matcher.match_ready("INF [Steamworks.NET] GameServer.LogOn successful")
        assert not app._server_ready.is_set()
        with pytest.raises(RuntimeError, match="MissingFeature"):
            await App.wait_for_ready_event(
                app, app._server_ready, timeout_seconds=1, ready_label="server readiness",
                failure_reason=lambda: app._startup_error,
            )
    asyncio.run(exercise())


def test_ownership_migration_failure_prevents_readiness() -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=NONE\n")
        await matcher.match_ready("ERR [Yukibot Profiles] FATAL: Unsupported ownership readers")
        await matcher.match_ready("INF StartGame done")
        await matcher.match_ready("INF [Steamworks.NET] GameServer.LogOn successful")
        assert not app._server_ready.is_set()
        assert "profile ownership migration failed" in app._startup_error
    asyncio.run(exercise())


def test_vanilla_pack_keeps_mod_layout_and_includes_current_client_backend(tmp_path: Path) -> None:
    mod = tmp_path / "mod"
    mod.mkdir()
    (mod / "ModInfo.xml").write_text("<xml />", encoding="utf-8")
    pointer = tmp_path / "platform.cfg"
    pointer.write_text("platform=Steam\ncrossplatform=NONE\nbackendplatform=Kraken\nserverplatforms=Steam,PSN,LAN,\n", encoding="utf-8")
    stamp = file_stamp(pointer)
    entry = ArchiveEntry(source_path=mod, archive_path=PurePosixPath("ExampleMod"))
    entries = build_sevendays_client_pack_entries(tmp_path, (entry,), game_version=None, branch_id="public")
    assert entries[0] is entry
    generated = {entry.archive_path.as_posix(): entry.content for entry in entries if isinstance(entry, ArchiveDataEntry)}
    assert generated["overrides/platform.cfg"] == b"platform=Steam\r\ncrossplatform=NONE\r\nbackendplatform=Kraken\r\n"
    assert file_stamp(pointer) == stamp
    assert b"player profile IDs" in generated["README-7D2D-Platforms.txt"]


@pytest.mark.parametrize(("content", "error"), [
    ("crossplatform=EOS\nserverplatforms=Steam,PSN,", "Set crossplatform=NONE"),
    ("crossplatform=NONE\nserverplatforms=PSN, pSn ,", "Add another platform"),
])
def test_client_pack_rejects_platforms_that_startup_cannot_repair(tmp_path: Path, content: str, error: str) -> None:
    pointer = tmp_path / "platform.cfg"
    pointer.write_text(f"platform=Steam\n{content}\n", encoding="utf-8")
    stamp = file_stamp(pointer)
    with pytest.raises(ClientPackValidationError, match=error):
        build_sevendays_client_pack_entries(tmp_path, (), game_version=AppVersion(main="2.6"))
    assert file_stamp(pointer) == stamp


def test_legacy_validation_explains_profile_change() -> None:
    with pytest.raises(ValueError, match="player profile IDs"):
        SevenDaysPlatformConfig.parse("platform=Steam\ncrossplatform=EOS\n").validate_compatibility(version=AppVersion(main="1.4"))


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_platform_rewrite_uses_the_parsed_assignment_and_preserves_case_and_formatting(newline: str, tmp_path: Path) -> None:
    original = newline.join(("# crossplatform=EOS", "platform=steam", "crossplatform=\t eos  ", "backendplatform=Kraken", ""))
    pointer = tmp_path / "platform.cfg"
    pointer.write_bytes(original.encode())
    configure_platform_file(tmp_path, branch_id="v2.6")
    assert pointer.read_bytes() == original.replace("\t eos  ", "\t NONE  ").encode()


def test_oversized_platform_file_is_rejected_before_parsing(tmp_path: Path) -> None:
    pointer = tmp_path / "platform.cfg"
    original = b"#" * (MAX_CONFIG_FILE_BYTES + 1)
    pointer.write_bytes(original)
    with pytest.raises(ValueError, match="exceeds"):
        load_platform_config(tmp_path)
    assert pointer.read_bytes() == original


def test_platform_reader_rejects_special_files_before_opening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    os.mkfifo(tmp_path / "platform.cfg")
    monkeypatch.setattr(Path, "open", lambda *_args, **_kwargs: pytest.fail("Attempted to open a special file"))
    with pytest.raises(ValueError, match="regular file"):
        load_platform_config(tmp_path)


@pytest.mark.parametrize(("mounted", "requested", "stale_version", "legacy"), [
    ("v2.6", "public", "3.5", True), ("v3.5.0", "v2.6", "2.6", False),
    ("alpha21.2", "public", "3.5", True), ("", "v2.6", "2.6", True),
    (None, "v3.5", "2.6", True), (None, "v2.6", "3.5", False),
])
def test_installed_mounted_branch_controls_config_validation_and_client_exports(
    tmp_path: Path, mounted: str | None, requested: str, stale_version: str, legacy: bool,
) -> None:
    manifest = tmp_path / "steamapps/appmanifest_294420.acf"
    manifest.parent.mkdir()
    beta_key = f'"BetaKey" "{mounted}"' if mounted else ""
    mounted_config = f'"MountedConfig" {{ {beta_key} }}' if mounted is not None else ""
    manifest.write_text(
        f'"AppState" {{ "appid" "294420" {mounted_config} '
        f'"UserConfig" {{ "betakey" "{requested}" }} }}', encoding="utf-8",
    )
    app = _platform_app(tmp_path, version=AppVersion(main=stale_version), steam_update=SteamUpdateConfig(app_id=294420))
    content = "platform=Steam\ncrossplatform=EOS\n"
    (tmp_path / "platform.cfg").write_text(content, encoding="utf-8")
    if legacy:
        with pytest.raises(ValueError, match="Set crossplatform=NONE"):
            app._validate_platform_config_content(content)
        with pytest.raises(ClientPackValidationError, match="Set crossplatform=NONE"):
            build_sevendays_client_pack_entries(tmp_path, (), game_version=app.cfg.version)
    else:
        app._validate_platform_config_content(content)
        entries = build_sevendays_client_pack_entries(tmp_path, (), game_version=app.cfg.version)
        assert any(isinstance(entry, ArchiveDataEntry) and b"crossplatform=EOS" in entry.content for entry in entries)


@pytest.mark.parametrize("message", [
    "INF Chat: StartGame done", "INF Chat: [Steamworks.NET] GameServer.LogOn successful",
    "INF Chat: [EOS] Server registered, session: fake", "INF Chat: [EOS] Failed registering session on backend: fake",
    "INF Chat: [Yukibot Profiles] FATAL: fake",
])
def test_chat_messages_cannot_supply_startup_signals(message: str) -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=EOS\n")
        await matcher.match_ready(message)
        assert not app._server_ready.is_set()
        assert app._startup_error is None
    asyncio.run(exercise())


@pytest.mark.parametrize("message", [
    "ERR [Steamworks.NET] Could not initialize GameServer", "WRN [Steamworks.NET] GameServer.LogOn timed out",
])
def test_actual_steam_startup_failures_are_reported_without_waiting_for_timeout(message: str) -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=NONE\n")
        await matcher.match_ready(message)
        assert app._startup_error is not None
        assert message in app._startup_error
    asyncio.run(exercise())


def test_disabled_platform_errors_do_not_poison_startup_or_running_state() -> None:
    async def exercise() -> None:
        app, matcher = _matcher("platform=Steam\ncrossplatform=NONE\n")
        await matcher.match_ready("ERR [EOS] Failed registering session on backend: ignored")
        await matcher.match_ready("2026-12-16T00:00:00 10.001 INF StartGame done")
        await matcher.match_ready("2026-12-16T00:00:01 11.001 INF [Steamworks.NET] GameServer.LogOn successful, SteamID=123")
        assert app._server_ready.is_set()
        await matcher.match_ready("WRN [Steamworks.NET] GameServer.LogOn timed out")
        assert app._startup_error is None
    asyncio.run(exercise())


def test_ready_event_does_not_hide_a_process_exit() -> None:
    async def exercise() -> None:
        app, _matcher_obj = _matcher("platform=Steam\ncrossplatform=NONE\n")
        app._server_ready.set()
        app.check_running = lambda: False
        with pytest.raises(RuntimeError, match="stopped before reporting"):
            await App.wait_for_ready_event(app, app._server_ready, timeout_seconds=1, ready_label="startup")
    asyncio.run(exercise())
