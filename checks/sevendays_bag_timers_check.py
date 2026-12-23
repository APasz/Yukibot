"""Bag timer settings, atomic runtime deployment, ownership, and XML scope."""

import asyncio
import json
import xml.etree.ElementTree as ET
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from typing import Literal, cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException

from _security import Access_Control
from _mod_ops import ClientPackSelection, ModArchiveEntry, build_client_pack_entries
from apps._config import (
    App_Config,
    AppVersion,
    ClientPackConfig,
    Mod_Config,
    ModClassificationOverride,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModType,
)
from apps._mod import Mod_Manager
from apps._mod_catalog import ModAction
from apps._settings import IntSettingSpec, Setting, Settings_Manager
from apps.sevendays import Mod_7D2D, SevenDays, SevenDays_Settings
from apps.sevendays.bag_timers import (
    BAG_TIMER_CONFIG_PATH,
    BAG_TIMER_DEFINITIONS,
    BAG_TIMER_MOD_NAME,
    MAX_ITEM_DROP_TIMER_MINUTES,
    MAX_TIMER_MINUTES,
    BagTimerKey,
    bag_timer_files,
    load_bag_timers,
    sync_bag_timer_mod,
)
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup
from checks import settings_check as settings_fixtures
from checks.settings_check import (
    _read_sevendays_properties,
    _sevendays_settings_manager,
    _write_sevendays_xml_files,
)
from node_api.app_operations import NodeAppOperationsService
from node_api.mod import NodeModEntry, NodeModMutationAction
from node_api.mod_service import NodeModService
from node_api.service import NodeApiService
from node_api.settings import NodeSettingEntry

_EXPECTED_GROUPS = {
    BagTimerKey.ZOMBIE_LOOT: (
        "EntityLootContainerRegular", "EntityLootContainerNurse", "EntityLootContainerLab",
        "EntityLootContainerUtility", "EntityLootContainerSoldier", "EntityLootContainerThug",
        "EntityLootContainerStrong", "EntityLootContainerBoss", "EntityLootContainerPlague",
    ),
    BagTimerKey.DROPPED_LOOT: (
        "DroppedLootContainer", "DroppedVehicleContainer", "DroppedLootContainerTwitch", "twitch_crate_template",
    ),
    BagTimerKey.PLAYER_BAG: ("Backpack",),
}


@pytest.fixture
def timer_root(tmp_path: Path) -> Path:
    _write_sevendays_xml_files(tmp_path, server_properties={"ServerName": "Before"})
    root = ET.Element("entity_classes")
    for name in (*chain.from_iterable(_EXPECTED_GROUPS.values()), "zombieTemplateMale", "item"):
        entity = ET.SubElement(root, "entity_class", name=name)
        ET.SubElement(entity, "property", name="TimeStayAfterDeath", value="2400" if name == "twitch_crate_template" else "3600")
    ET.SubElement(root, "entity_class", name="TwitchAction_SupplyWeapon1", extends="twitch_crate_template")
    ET.ElementTree(root).write(tmp_path / "Data/Config/entityclasses.xml")
    return tmp_path


@pytest.fixture
def harmony(timer_root: Path) -> None:
    folder = timer_root / "Mods/0_TFP_Harmony"
    folder.mkdir(parents=True)
    (folder / "ModInfo.xml").write_text('<xml><Name value="TFP_Harmony"/></xml>')
    for filename in ("0Harmony.dll", "TfpHarmony.dll"):
        (folder / filename).write_bytes(b"test dependency")


def _patch_path(root: Path) -> Path:
    return root / "Mods" / BAG_TIMER_MOD_NAME / "Config/entityclasses.xml"


def _manager(settings: SevenDays_Settings, version: str = "3.5") -> Settings_Manager:
    manager = _sevendays_settings_manager(settings)
    manager.config.version = AppVersion(main=version)
    return manager


def _timer(settings: SevenDays_Settings, key: BagTimerKey) -> Setting[int]:
    setting = settings.get_setting(key)
    assert setting is not None and isinstance(setting.spec, IntSettingSpec)
    return cast(Setting[int], setting)


@pytest.mark.parametrize("version", ["1.4", "2.6", "3.3", "3.5"])
@pytest.mark.usefixtures("harmony")
def test_dashboard_drafts_save_reload_and_revert_independently(timer_root: Path, version: str) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml", version_getter=lambda: AppVersion(main=version))
    manager = _manager(settings, version)
    options = {setting.key: setting for setting in settings.options if setting.group is SevenDaysSettingGroup.BAG_TIMERS}
    assert set(options) == set(BagTimerKey)
    assert all(manager.label_text(setting, 123) == "Use default" for setting in options.values())
    settings.save()
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    assert not (timer_root / "Mods" / BAG_TIMER_MOD_NAME).exists()
    original_entities = (timer_root / "Data/Config/entityclasses.xml").read_bytes()

    expected = dict(zip(BagTimerKey, (120, 45, 180, 30), strict=True))
    for key, minutes in expected.items():
        manager.update_setting(123, options[key], str(minutes))
    assert not _patch_path(timer_root).exists()
    manager.save(123)
    assert load_bag_timers(timer_root) == expected
    assert not set(BagTimerKey).intersection(_read_sevendays_properties(settings.pointer))
    assert (timer_root / "Data/Config/entityclasses.xml").read_bytes() == original_entities
    loaded = SevenDays_Settings(settings.pointer, version_getter=lambda: AppVersion(main=version))
    assert {key: _timer(loaded, key).value for key in BagTimerKey} == expected

    manager.update_setting(123, options[BagTimerKey.DROPPED_LOOT], "Use default")
    manager.save(123)
    assert len(ET.parse(_patch_path(timer_root)).getroot()) == 2
    assert BagTimerKey.DROPPED_LOOT not in load_bag_timers(timer_root)
    for option in options.values():
        manager.update_setting(123, option, "Use default")
    manager.save(123)
    assert load_bag_timers(timer_root) == {}
    assert len(ET.parse(_patch_path(timer_root)).getroot()) == 0


def test_patches_have_the_requested_scope_and_convert_minutes(timer_root: Path) -> None:
    timers = dict(zip(_EXPECTED_GROUPS, (121, 47, 181), strict=True))
    files = bag_timer_files(timer_root, timers)
    root = ET.fromstring(files[_patch_path(timer_root)])
    xml_definitions = tuple(definition for definition in BAG_TIMER_DEFINITIONS if definition.entity_names)
    assert {definition.key: definition.entity_names for definition in xml_definitions} == _EXPECTED_GROUPS
    for element, definition in zip(root, xml_definitions, strict=True):
        assert element.tag == "set"
        assert element.attrib["xpath"] == definition.xpath
        assert element.text == str(timers[definition.key] * 60)
        assert "zombieTemplateMale" not in element.attrib["xpath"]
        assert "@name='item'" not in element.attrib["xpath"]


def test_older_versions_can_omit_specialized_zombie_bag_definitions(timer_root: Path) -> None:
    pointer = timer_root / "Data/Config/entityclasses.xml"
    tree = ET.parse(pointer)
    root = tree.getroot()
    older_bags = {"EntityLootContainerRegular", "EntityLootContainerStrong", "EntityLootContainerBoss"}
    for entity in tuple(root):
        name = entity.get("name")
        if name in _EXPECTED_GROUPS[BagTimerKey.ZOMBIE_LOOT] and name not in older_bags:
            root.remove(entity)
    tree.write(pointer)
    files = bag_timer_files(timer_root, {key: 90 for key in _EXPECTED_GROUPS})
    patches = ET.fromstring(files[_patch_path(timer_root)])
    assert len(patches) == 3
    assert all(element.text == "5400" for element in patches)


def test_ul_defaults_are_preserved_until_explicitly_overridden(timer_root: Path) -> None:
    settings = settings_fixtures.UndeadLegacySettingTests._settings(timer_root)
    manager = _manager(settings, "2.6")
    settings.save()
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    timer = _timer(settings, BagTimerKey.ZOMBIE_LOOT)
    manager.update_setting(123, timer, "150")
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.ZOMBIE_LOOT: 150}
    assert ET.parse(_patch_path(timer_root)).getroot()[0].text == "9000"


def test_timers_loaded_before_version_discovery_are_available_afterwards(timer_root: Path) -> None:
    saved = timer_root / BAG_TIMER_CONFIG_PATH
    saved.parent.mkdir()
    saved.write_text('{"PlayerBagTimer": 240}')
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    timer = _timer(settings, BagTimerKey.PLAYER_BAG)
    assert timer.value == 240
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.PLAYER_BAG: 240}


def test_dashboard_contract_exposes_editable_minutes_with_a_default_choice(timer_root: Path) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    users = timer_root / "users.json"
    users.write_text('{"admin": [123]}')
    acl = Access_Control(users)
    snapshot = manager.snapshot(123)
    for key in BagTimerKey:
        setting = settings.get_setting(key)
        assert setting is not None
        entry = NodeAppOperationsService._setting_entry(
            setting, acl=acl, actor_user_id=123, settings_manager=manager, snapshot=snapshot,
        )
        assert entry.group_label == "Bag Timers"
        assert entry.type_name == "int"
        assert entry.can_edit and entry.allows_text_input and not entry.strict_choice
        assert entry.current_input_value == entry.default_text == "Use default"
        assert entry.choices[0].label == "Use default"
        assert entry.uses_slider and entry.input_unit == "minutes"
        expected = (1, 2, 5, 10, 20, 30, 45, 60, 120, 240) if key is BagTimerKey.ITEM_DROP else (
            10, 20, 30, 45, 60, 120, 240, 360, 720, 1440,
        )
        assert tuple(int(choice.raw_value) for choice in entry.choices) == (-1, *expected)
        assert entry.choices[-1].label == ("4h" if key is BagTimerKey.ITEM_DROP else "24h")
        assert NodeSettingEntry.from_mapping(entry.to_mapping()) == entry
        legacy = entry.to_mapping()
        legacy.pop("uses_slider")
        legacy.pop("input_unit")
        assert not NodeSettingEntry.from_mapping(legacy).uses_slider
        for invalid in (None, "true", 1):
            with pytest.raises(ValueError):
                NodeSettingEntry.from_mapping({**legacy, "uses_slider": invalid})
        assert entry.description is not None


@pytest.mark.parametrize("value", ["0", "-2", "1.5", "forever", str(MAX_TIMER_MINUTES + 1)])
def test_invalid_durations_are_rejected_before_creating_files(timer_root: Path, value: str) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml", version_getter=lambda: AppVersion(main="3.5"))
    manager = _manager(settings)
    with pytest.raises((ValueError, IndexError)):
        manager.update_setting(123, _timer(settings, BagTimerKey.ZOMBIE_LOOT), value)
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()


@pytest.mark.parametrize("stored", [
    '{"ZombieLootbagTimer": 0}', '{"UnknownTimer": 60}', '{"PlayerBagTimer": true}', '[]',
    '{"ItemDropTimer": 17477}', '{"ItemDropTimer": -1}', '{"ItemDropTimer": true}',
])
def test_invalid_persisted_state_fails_loudly(timer_root: Path, stored: str) -> None:
    pointer = timer_root / BAG_TIMER_CONFIG_PATH
    pointer.parent.mkdir()
    pointer.write_text(stored)
    with pytest.raises(ValueError):
        load_bag_timers(timer_root)


@pytest.mark.parametrize("minutes", [1, MAX_TIMER_MINUTES])
def test_duration_boundaries_round_trip_through_settings_and_xml(timer_root: Path, minutes: int) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    manager.update_setting(123, _timer(settings, BagTimerKey.PLAYER_BAG), str(minutes))
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.PLAYER_BAG: minutes}
    assert ET.parse(_patch_path(timer_root)).getroot()[0].text == str(minutes * 60)


@pytest.mark.parametrize("minutes", [1, MAX_ITEM_DROP_TIMER_MINUTES])
@pytest.mark.usefixtures("harmony")
def test_item_drop_duration_boundaries_and_runtime_deployment(timer_root: Path, minutes: int) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    timer = _timer(settings, BagTimerKey.ITEM_DROP)
    manager.update_setting(123, timer, str(minutes))
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.ITEM_DROP: minutes}
    assert len(ET.parse(_patch_path(timer_root)).getroot()) == 0
    runtime = _patch_path(timer_root).parent.parent / "Yukibot.BagTimers.dll"
    assert runtime.read_bytes()[:2] == b"MZ"
    before = runtime.stat().st_mtime_ns
    sync_bag_timer_mod(timer_root)
    assert runtime.stat().st_mtime_ns == before
    runtime.write_bytes(b"corrupted")
    sync_bag_timer_mod(timer_root)
    assert runtime.read_bytes()[:2] == b"MZ"
    manager.update_setting(123, timer, "Use default")
    manager.save(123)
    assert load_bag_timers(timer_root) == {}
    assert runtime.is_file()


@pytest.mark.parametrize("value", ["0", "-2", "1.5", "true", str(MAX_ITEM_DROP_TIMER_MINUTES + 1)])
def test_item_drop_native_countdown_limit_is_enforced(timer_root: Path, value: str) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    with pytest.raises(ValueError):
        manager.update_setting(123, _timer(settings, BagTimerKey.ITEM_DROP), value)
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()


def test_xml_timers_do_not_deploy_a_code_mod(timer_root: Path) -> None:
    files = bag_timer_files(timer_root, {BagTimerKey.PLAYER_BAG: 60})
    assert not any(path.suffix == ".dll" for path in files)


@pytest.mark.usefixtures("harmony")
def test_item_drops_do_not_require_xml_entity_timer_targets(timer_root: Path) -> None:
    (timer_root / "Data/Config/entityclasses.xml").unlink()
    files = bag_timer_files(timer_root, {BagTimerKey.ITEM_DROP: 60})
    assert len(ET.fromstring(files[_patch_path(timer_root)])) == 0


@pytest.mark.usefixtures("harmony")
def test_failed_runtime_write_rolls_back_the_whole_settings_transaction(timer_root: Path) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    manager.update_setting(123, _timer(settings, BagTimerKey.ITEM_DROP), "30")
    before = settings.pointer.read_bytes()
    original_replace = Path.replace

    def fail_runtime(source: Path, target: Path) -> Path:
        if target.name == "Yukibot.BagTimers.dll":
            raise OSError("runtime write failure")
        return original_replace(source, target)

    with patch.object(Path, "replace", new=fail_runtime), pytest.raises(OSError, match="runtime write failure"):
        manager.save(123)
    assert settings.pointer.read_bytes() == before
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    assert not _patch_path(timer_root).exists()
    assert manager.has_pending_changes(123)
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.ITEM_DROP: 30}


@pytest.mark.parametrize("filename", ["ModInfo.xml", "0Harmony.dll", "TfpHarmony.dll"])
@pytest.mark.usefixtures("harmony")
def test_missing_item_drop_dependencies_fail_before_saving(timer_root: Path, filename: str) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    manager.update_setting(123, _timer(settings, BagTimerKey.ITEM_DROP), "30")
    before = settings.pointer.read_bytes()
    (timer_root / "Mods/0_TFP_Harmony" / filename).unlink()
    with pytest.raises(ValueError, match="enabled 0_TFP_Harmony"):
        manager.save(123)
    assert settings.pointer.read_bytes() == before
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    assert not _patch_path(timer_root).exists()
    assert manager.has_pending_changes(123)


@pytest.mark.parametrize("placement", ["disabled", "client"])
@pytest.mark.usefixtures("harmony")
def test_disabled_harmony_prevents_start_with_saved_item_override(timer_root: Path, placement: str) -> None:
    source = timer_root / BAG_TIMER_CONFIG_PATH
    source.parent.mkdir()
    source.write_text('{"ItemDropTimer": 30}')
    info = timer_root / "Mods/0_TFP_Harmony/ModInfo.xml"
    info.rename(info.with_suffix(f".xml.{placement}"))
    with pytest.raises(ValueError, match="enabled 0_TFP_Harmony"):
        sync_bag_timer_mod(timer_root)
    assert source.read_text() == '{"ItemDropTimer": 30}'
    assert not _patch_path(timer_root).exists()


@pytest.mark.parametrize("metadata", ["<invalid", "<wrong/>", '<xml><Name value="AnotherMod"/></xml>'])
@pytest.mark.usefixtures("harmony")
def test_invalid_harmony_metadata_is_rejected(timer_root: Path, metadata: str) -> None:
    (timer_root / "Mods/0_TFP_Harmony/ModInfo.xml").write_text(metadata)
    with pytest.raises(ValueError, match="enabled 0_TFP_Harmony"):
        bag_timer_files(timer_root, {BagTimerKey.ITEM_DROP: 30})


@pytest.mark.usefixtures("harmony")
def test_returning_to_default_allows_missing_harmony(timer_root: Path) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    timer = _timer(settings, BagTimerKey.ITEM_DROP)
    manager.update_setting(123, timer, "30")
    manager.save(123)
    (timer_root / "Mods/0_TFP_Harmony/0Harmony.dll").unlink()
    manager.update_setting(123, timer, "Use default")
    manager.save(123)
    sync_bag_timer_mod(timer_root)
    assert load_bag_timers(timer_root) == {}


def test_configuration_directories_are_rejected_explicitly(timer_root: Path) -> None:
    (timer_root / BAG_TIMER_CONFIG_PATH).mkdir(parents=True)
    with pytest.raises(ValueError, match="must be a regular file"):
        load_bag_timers(timer_root)


@pytest.mark.parametrize("metadata", [
    '<wrong><Name value="Yukibot_BagTimers"/></wrong>',
    '<xml><Name value="Yukibot_BagTimers"/><Name value="AnotherMod"/></xml>',
])
def test_invalid_mod_identity_is_not_overwritten(timer_root: Path, metadata: str) -> None:
    info = _patch_path(timer_root).parent.parent / "ModInfo.xml"
    info.parent.mkdir(parents=True)
    info.write_text(metadata)
    with pytest.raises(ValueError, match="another mod"):
        bag_timer_files(timer_root, {BagTimerKey.PLAYER_BAG: 60})
    assert info.read_text() == metadata


def test_failed_save_rolls_back_game_settings_and_timer_artifacts(timer_root: Path) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml", version_getter=lambda: AppVersion(main="3.5"))
    manager = _manager(settings)
    manager.update_setting(123, _timer(settings, BagTimerKey.PLAYER_BAG), "180")
    before = settings.pointer.read_bytes()
    original_replace = Path.replace

    def fail_patch(source: Path, target: Path) -> Path:
        if target == _patch_path(timer_root):
            raise OSError("test write failure")
        return original_replace(source, target)

    with patch.object(Path, "replace", new=fail_patch), pytest.raises(OSError, match="test write failure"):
        manager.save(123)
    assert settings.pointer.read_bytes() == before
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    assert not _patch_path(timer_root).exists()
    assert manager.has_pending_changes(123)
    manager.save(123)
    assert load_bag_timers(timer_root) == {BagTimerKey.PLAYER_BAG: 180}


def test_missing_targets_and_foreign_mod_folders_are_not_silently_overwritten(timer_root: Path) -> None:
    entity_path = timer_root / "Data/Config/entityclasses.xml"
    entity_path.write_text("<entity_classes/>")
    with pytest.raises(ValueError, match="unsupported"):
        bag_timer_files(timer_root, {BagTimerKey.PLAYER_BAG: 60})
    assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
    mod = timer_root / "Mods" / BAG_TIMER_MOD_NAME
    mod.mkdir(parents=True)
    (mod / "ModInfo.xml").write_text('<xml><Name value="AnotherMod"/></xml>')
    with pytest.raises(ValueError, match="another mod"):
        bag_timer_files(timer_root, {})


def test_launch_restores_generated_xml_from_saved_settings(timer_root: Path) -> None:
    saved = timer_root / BAG_TIMER_CONFIG_PATH
    saved.parent.mkdir()
    saved.write_text(json.dumps({BagTimerKey.PLAYER_BAG: 240}))
    sync_bag_timer_mod(timer_root)
    expected = _patch_path(timer_root).read_bytes()
    _patch_path(timer_root).write_text("<configs/>")
    sync_bag_timer_mod(timer_root)
    assert _patch_path(timer_root).read_bytes() == expected
    before = _patch_path(timer_root).stat().st_mtime_ns
    sync_bag_timer_mod(timer_root)
    assert _patch_path(timer_root).stat().st_mtime_ns == before


def test_unrelated_settings_saves_do_not_rewrite_timer_files(timer_root: Path) -> None:
    settings = SevenDays_Settings(timer_root / "serverconfig.xml")
    manager = _manager(settings)
    manager.update_setting(123, _timer(settings, BagTimerKey.PLAYER_BAG), "180")
    manager.save(123)
    pointers = (
        timer_root / BAG_TIMER_CONFIG_PATH,
        _patch_path(timer_root),
        _patch_path(timer_root).parent.parent / "ModInfo.xml",
    )
    before = {pointer: pointer.stat().st_mtime_ns for pointer in pointers}
    name = settings.get_setting("ServerName")
    assert name is not None
    manager.update_setting(123, name, "After")
    manager.save(123)
    assert _read_sevendays_properties(settings.pointer)["ServerName"] == "After"
    assert {pointer: pointer.stat().st_mtime_ns for pointer in pointers} == before


def test_unused_timers_allow_an_existing_shared_mods_directory(timer_root: Path) -> None:
    with TemporaryDirectory() as directory:
        shared_mods = Path(directory)
        unrelated = shared_mods / "AnotherMod.xml"
        unrelated.write_text("unrelated")
        (timer_root / "Mods").symlink_to(shared_mods, target_is_directory=True)
        settings = SevenDays_Settings(timer_root / "serverconfig.xml")
        manager = _manager(settings)
        manager.save(123)
        sync_bag_timer_mod(timer_root)
        assert unrelated.read_text() == "unrelated"
        assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
        assert not (shared_mods / BAG_TIMER_MOD_NAME).exists()


def test_start_blocks_settings_io_until_cancelled_worker_finishes(
    timer_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = object.__new__(SevenDays)
    app._profile_storage_lock = Lock()
    app.directory = timer_root
    app._maintenance_lock = asyncio.Lock()
    app._overhaul_installation = None
    settings = SevenDays_Settings(timer_root / "serverconfig.xml", maintenance_lock=app._maintenance_lock)
    manager = _manager(settings)
    app.cfg = manager.config
    app.settings = manager
    manager.update_setting(123, _timer(settings, BagTimerKey.PLAYER_BAG), "180")
    started, release, stopped = Event(), Event(), Event()

    def sync(directory: Path) -> None:
        started.set()
        try:
            assert release.wait(3)
            sync_bag_timer_mod(directory)
        finally:
            stopped.set()

    monkeypatch.setattr("apps.sevendays.sync_bag_timer_mod", sync)
    monkeypatch.setattr(app, "_prepare_startup_platform_config", AsyncMock())

    async def exercise() -> None:
        task = asyncio.create_task(app.start())
        try:
            async with asyncio.timeout(2):
                while not started.is_set():
                    await asyncio.sleep(0.005)
            with pytest.raises(RuntimeError, match="already in progress"):
                manager.save(123)
            with pytest.raises(RuntimeError, match="already in progress"):
                manager.load(123)
            assert not (timer_root / BAG_TIMER_CONFIG_PATH).exists()
            assert manager.has_pending_changes(123)
            with pytest.raises(RuntimeError, match="already in progress"):
                await app.start()
            task.cancel()
            await asyncio.sleep(0.03)
            assert not task.done()
            assert app._maintenance_lock.locked()
        finally:
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert stopped.is_set()
        assert not app._maintenance_lock.locked()
        manager.save(123)
        assert load_bag_timers(timer_root) == {BagTimerKey.PLAYER_BAG: 180}

    asyncio.run(exercise())


@pytest.mark.parametrize("phase", ["launch", "runtime_log"])
def test_cancelled_start_finishes_cleanup_before_releasing_settings(
    timer_root: Path, monkeypatch: pytest.MonkeyPatch, phase: Literal["launch", "runtime_log"],
) -> None:
    app = object.__new__(SevenDays)
    app._profile_storage_lock = Lock()
    app.directory = timer_root
    app.cfg = _manager(SevenDays_Settings(timer_root / "serverconfig.xml")).config
    app.name = app.cfg.name
    app.server_log = None
    app.file_stdout = timer_root / "stdout.log"
    app._maintenance_lock = asyncio.Lock()
    app._overhaul_installation = None
    app._server_ready = asyncio.Event()
    app._running = False
    started, cleanup_started, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def block(*args: object, **kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    async def cleanup() -> None:
        cleanup_started.set()
        await release_cleanup.wait()

    cleanup_mock = AsyncMock(side_effect=cleanup)
    terminate = AsyncMock()
    monkeypatch.setattr(app, "check_running", lambda: True)
    monkeypatch.setattr(app, "_configure_telnet_client", AsyncMock())
    monkeypatch.setattr(app, "_prepare_startup_platform_config", AsyncMock())
    monkeypatch.setattr(app, "_std_launch", AsyncMock(side_effect=block if phase == "launch" else None))
    monkeypatch.setattr(app, "_cleanup_runtime_components", cleanup_mock)
    monkeypatch.setattr(app, "_terminate", terminate)
    monkeypatch.setattr("apps.sevendays._discover_sevendays_runtime_log", AsyncMock(side_effect=block))

    async def exercise() -> None:
        task = asyncio.create_task(app.start())
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            await asyncio.wait_for(cleanup_started.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()
            assert app._maintenance_lock.locked()
        finally:
            task.cancel()
            release_cleanup.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not app._running
        assert not app._maintenance_lock.locked()
        cleanup_mock.assert_awaited_once()
        terminate.assert_awaited_once()

    asyncio.run(exercise())


@pytest.fixture
def managed_timer_mod(timer_root: Path) -> Mod_7D2D:
    for pointer, contents in bag_timer_files(timer_root, {BagTimerKey.PLAYER_BAG: 60}).items():
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_bytes(contents)
    return Mod_7D2D(Mod_Config(name=BAG_TIMER_MOD_NAME, directory=timer_root / "Mods"))


@pytest.fixture
def timer_mod_manager(timer_root: Path, managed_timer_mod: Mod_7D2D) -> Mod_Manager:
    return Mod_Manager(
        App_Config(
            name="bag-timers", instance_key="bag-timers", scope="sevendays", directory=timer_root,
            apps_dir=timer_root / "metadata", mods_dir=managed_timer_mod.directory,
        ),
        mod_cls=Mod_7D2D, db_path=timer_root / "moddb.jsonl",
    )


def test_managed_mod_is_yukibot_and_excluded_from_client_packs(managed_timer_mod: Mod_7D2D) -> None:
    mod = managed_timer_mod
    assert mod.mod_type is ModType.YUKIBOT
    assert mod.download_block_reason is None
    assert mod.downloadable and mod.is_protected
    assert not mod.cfg.client_pack.included_in_client
    assert not mod.client_pack_eligible
    entry = NodeModService._mod_entry(mod)
    for payload in (entry, NodeModEntry.from_mapping(entry.to_mapping())):
        assert payload.mod_type is ModType.YUKIBOT
        assert payload.supports_action(ModAction.DOWNLOAD)
        assert payload.supports_action(ModAction.UPDATE_PROPERTIES)
        assert not payload.supports_action(ModAction.TOGGLE_COREMOD)
        assert not payload.supports_action(ModAction.ENABLE)
        assert not payload.supports_action(ModAction.DISABLE)
        assert not payload.supports_action(ModAction.DELETE)
    with pytest.raises(ValueError, match="managed in Settings"):
        mod.require_file_mutation()


@pytest.mark.parametrize("action", [NodeModMutationAction.ENABLE, NodeModMutationAction.DISABLE, NodeModMutationAction.DELETE])
def test_managed_mod_file_actions_return_a_conflict_without_changing_files(
    managed_timer_mod: Mod_7D2D, action: NodeModMutationAction, timer_root: Path,
) -> None:
    from checks.node_api_check import _build_app

    users = timer_root / "users.json"
    users.write_text('{"sudo": [42]}')
    service = NodeApiService()
    service.set_acl(Access_Control(users))
    manager = Mock(reload_mods=AsyncMock(), get=Mock(return_value=managed_timer_mod))
    original = managed_timer_mod.mod_info_enabled_path.read_bytes()
    with pytest.raises(HTTPException, match="managed in Settings") as raised:
        asyncio.run(service.mutate_mod(app=_build_app(manager), mod_name=managed_timer_mod.name, action=action, actor_user_id=42))
    assert raised.value.status_code == 409
    assert managed_timer_mod.mod_info_enabled_path.read_bytes() == original
    manager.remove.assert_not_called()
    manager.set_enabled.assert_not_called()


def test_legacy_shared_classification_is_migrated_once(
    timer_mod_manager: Mod_Manager, managed_timer_mod: Mod_7D2D,
) -> None:
    async def check() -> None:
        manager = timer_mod_manager
        identities = managed_timer_mod.metadata_identities(scope=manager.scope)
        manager.shared_metadata.set(
            identities=identities, friendly_name="Custom Bag Timers", mod_pages=(),
            classification_override=ModClassificationOverride(
                mod_type=ModType.BUILTIN, download_block_reason=ModDownloadBlockReason.BUILTIN,
            ),
        )
        manager.shared_metadata.save_if_dirty()
        await manager.load_mods()
        shared = manager.shared_metadata.resolve(identities)
        assert shared is not None and shared.classification_override is not None
        assert shared.classification_override.mod_type is ModType.YUKIBOT
        assert shared.classification_override.download_block_reason is None
        persisted = manager.shared_metadata.path.read_bytes()
        await manager.reload_mods()
        assert manager.shared_metadata.path.read_bytes() == persisted
        assert manager.get(BAG_TIMER_MOD_NAME).friendly == "Custom Bag Timers"

    asyncio.run(check())


@pytest.mark.parametrize("legacy_override", [False, True])
@pytest.mark.parametrize("included", [None, False, True])
def test_legacy_builtin_bag_timers_migrate_without_losing_inclusion(
    timer_root: Path, legacy_override: bool, included: bool | None,
) -> None:
    cfg = Mod_Config(
        name=BAG_TIMER_MOD_NAME,
        directory=timer_root / "Mods",
        mod_type=ModType.BUILTIN,
        download_block_reason=ModDownloadBlockReason.BUILTIN,
        classification_override=(
            ModClassificationOverride(mod_type=ModType.BUILTIN, download_block_reason=ModDownloadBlockReason.BUILTIN)
            if legacy_override else None
        ),
        client_pack=ClientPackConfig() if included is None else ClientPackConfig(included_in_client=included),
    )
    mod = Mod_7D2D(cfg)
    reloaded = Mod_7D2D(Mod_Config(**json.loads(mod.cfg.model_dump_json())))
    assert reloaded.mod_type is ModType.YUKIBOT
    assert reloaded.downloadable
    assert reloaded.cfg.client_pack.included_in_client is (included is True)


def test_managed_client_pack_inclusion_persists_and_controls_pack_contents(
    timer_mod_manager: Mod_Manager,
) -> None:
    async def check() -> None:
        manager = timer_mod_manager
        await manager.load_mods()
        selection = ClientPackSelection()

        def client_pack_names() -> list[str]:
            return [
                entry.mod_name
                for entry in build_client_pack_entries(manager, selection, client_overrides_dir=None)
                if isinstance(entry, ModArchiveEntry)
            ]

        assert not client_pack_names()
        await manager.update_properties(
            BAG_TIMER_MOD_NAME,
            mod_type=ModType.YUKIBOT,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
            client_pack=ClientPackConfig(included_in_client=True),
        )
        await manager.reload_mods()
        mod = manager.get(BAG_TIMER_MOD_NAME)
        assert mod.mod_type is ModType.YUKIBOT
        assert mod.client_pack_eligible
        assert client_pack_names() == [mod.name]
        with pytest.raises(ValueError, match="cannot be converted"):
            await manager.set_coremod(mod, True)
        for mod_type in (ModType.REGULAR, ModType.CLIENT):
            with pytest.raises(ValueError, match="Detected mod types"):
                await manager.update_properties(
                    mod, mod_type=mod_type, download_block_reason=None,
                    metadata_overrides=ModMetadataOverrides(),
                )
        await manager.update_client_pack_configs({mod.name: ClientPackConfig(included_in_client=False)})
        await manager.reload_mods()
        assert not client_pack_names()

    asyncio.run(check())


def test_managed_paths_reject_symlinks_outside_the_installation(timer_root: Path) -> None:
    with TemporaryDirectory() as temporary:
        (timer_root / ".yukibot").symlink_to(temporary, target_is_directory=True)
        with pytest.raises(ValueError, match="escapes"):
            load_bag_timers(timer_root)
