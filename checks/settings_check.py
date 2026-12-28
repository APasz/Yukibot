from __future__ import annotations

import json
import operator
import tomllib
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Mapping, MutableMapping
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import Mock, call, patch

from _security import Access_Control, Power_Level
from apps._config import App_Config, AppVersion
from apps._settings import (
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    FloatSettingSpec,
    ForcedSettingState,
    IntSettingSpec,
    Setting,
    Setting_Group,
    Setting_Label,
    SettingStateForceRule,
    SettingsConflictError,
    Settings_Manager,
    StringSettingSpec,
)
from apps.ats import ATS_Settings
from apps._structured_settings import SetValue
from apps.beammp import BeamMP_Settings
from apps.ets import ETS_Settings
from apps.factorio import Factorio_Settings
from apps.gmod import Gmod_Settings
from apps.minecraft import Minecraft_Settings
from apps.sevendays import SevenDays, SevenDays_Settings, _world_directories
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST, UNDEAD_LEGACY_RELEASE, UndeadLegacyInstallation
from apps.sevendays.overhaul_settings import UNDEAD_LEGACY_SOURCE, SevenDaysSettingGroup
from node_api.app_operations import NodeAppOperationsService
from node_api.settings import NodeSettingEntry


class _TestSettingGroup(Setting_Group):
    network = "Network"
    proxy = "Proxy"


def _write_sevendays_xml_files(
    root: Path,
    *,
    server_properties: Mapping[str, str],
    trader_biomes: Mapping[str, str] | None = None,
) -> tuple[Path, Path]:
    trader_biome_map = {
        "trader_rekt": "forest",
        "trader_jen": "burntforest",
        "trader_bob": "desert",
        "trader_hugh": "snow",
        "trader_joel": "wasteland",
    }
    if trader_biomes is not None:
        trader_biome_map.update(trader_biomes)

    server_pointer = root / "serverconfig.xml"
    server_xml = "\n".join(
        f'    <property name="{name}" value="{value}"/>' for name, value in server_properties.items()
    )
    server_pointer.write_text(
        f'<?xml version="1.0"?>\n<ServerSettings>\n{server_xml}\n</ServerSettings>\n',
        encoding="utf-8",
    )

    rwgmixer_pointer = root / "Data" / "Config" / "rwgmixer.xml"
    rwgmixer_pointer.parent.mkdir(parents=True, exist_ok=True)
    rwgmixer_xml = "\n".join(
        (
            f'    <prefab_spawn_adjust partial_name="{partial_name}" biomeTags="{biome}" '
            'bias="20" min_count="2" max_count="4"/>'
        )
        for partial_name, biome in trader_biome_map.items()
    )
    rwgmixer_pointer.write_text(
        f'<?xml version="1.0"?>\n<rwgmixer>\n{rwgmixer_xml}\n</rwgmixer>\n',
        encoding="utf-8",
    )
    return server_pointer, rwgmixer_pointer


def _sevendays_config(root: Path) -> App_Config:
    return App_Config(name="sevendays_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="sevendays")


def _sevendays_settings_manager(settings: SevenDays_Settings) -> Settings_Manager:
    return Settings_Manager(_sevendays_config(settings.pointer.parent), settings)


def _sevendays_startup_app(root: Path, version: str) -> SevenDays:
    cfg = _sevendays_config(root)
    cfg.version = AppVersion(main=version)
    with patch("apps._app.config.DIR_LOG", root / "logs"), patch("apps._app.Mod_Manager"):
        return SevenDays(Mock(), Mock(), cfg)


def _read_sevendays_properties(pointer: Path) -> dict[str, str]:
    return {
        element.attrib["name"]: element.attrib["value"]
        for element in ET.parse(pointer).getroot().findall("property")
    }


def _write_computercraft_config(root: Path, *, level_name: str = "world") -> Path:
    pointer = root / level_name / "serverconfig" / "computercraft-server.toml"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        "\n".join((
            "[http]",
            "enabled = true",
            "websocket_enabled = true",
            "",
            "[http.proxy]",
            'type = "HTTP"',
            'host = "" # Proxy hostname',
            "port = 8080",
            "",
            "[[http.rules]]",
            'host = "$private"',
            'action = "deny"',
            "",
            "[[http.rules]]",
            'host = "*"',
            'action = "allow"',
            "",
            "[peripheral]",
            "command_block_enabled = false",
            "modem_range = 64",
            "modem_high_altitude_range = 384",
            "modem_range_during_storm = 64",
            "modem_high_altitude_range_during_storm = 384",
            'unmanaged_setting = "preserved"',
        )),
        encoding="utf-8",
    )
    return pointer


def _factorio_settings_with_instance_config(root: Path) -> tuple[Factorio_Settings, App_Config, Path]:
    pointer = root / "data" / "server-settings.json"
    pointer.parent.mkdir()
    pointer.write_text("{}", encoding="utf-8")
    cfg = App_Config(name="factorio_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="factorio")
    instances = root / "instances.json"
    instances.write_text(json.dumps({"alpha": {"enabled": True}, "other": {"enabled": False}}))
    return Factorio_Settings(pointer, saves_directory=root / "saves", cfg=cfg), cfg, instances


class SettingTests(unittest.TestCase):
    def test_slider_presets_do_not_bypass_integer_input_validation(self) -> None:
        for strict in (False, True):
            spec = IntSettingSpec(
                ChoiceSpec(ChoiceOption("1", "One"), ChoiceOption("10", "Ten"), strict=strict), slider=True,
            )
            for invalid in ("+1", "1_0", " 10", "10\n"):
                with self.subTest(strict=strict, invalid=invalid):
                    with self.assertRaises(ValueError):
                        spec.parse_input(invalid)
                    with self.assertRaises(ValueError):
                        spec.parse_loaded_input(invalid)
            self.assertEqual(spec.parse_input("One"), 1)
            self.assertEqual(spec.parse_input("01"), 1)

    def test_slider_presets_preserve_numeric_parsing_and_allow_custom_values(self) -> None:
        choices = ChoiceSpec(ChoiceOption("-1", "Default"), ChoiceOption("60", "1h"), strict=False)
        setting = Setting(
            IntSettingSpec(choices, slider=True, input_unit="minutes", allow_negative=True),
            "Timer", "timer", [], default=-1,
        )
        for raw_value, expected in (("Default", -1), ("1h", 60), ("75", 75), ("1", 1), ("10000", 10000)):
            with self.subTest(raw_value=raw_value):
                setting.update(raw_value)
                self.assertEqual(setting.require_value(), expected)
                self.assertEqual(setting.serialise_value(), str(expected))

    def test_slider_choices_fail_early_for_invalid_presets(self) -> None:
        for choices in (
            None,
            ChoiceSpec(ChoiceOption("1")),
            ChoiceSpec(ChoiceOption("1", "First"), ChoiceOption("01", "Second")),
            ChoiceSpec(ChoiceOption("1", "Same"), ChoiceOption("2", "Same")),
            ChoiceSpec(ChoiceOption("1", "Same"), ChoiceOption("2", "same")),
            ChoiceSpec(ChoiceOption("1", "2"), ChoiceOption("2", "1")),
            ChoiceSpec(ChoiceOption("1", "02"), ChoiceOption("2", "Second")),
            ChoiceSpec(ChoiceOption("1", "2.0"), ChoiceOption("2", "Second")),
            ChoiceSpec(ChoiceOption("1", " First "), ChoiceOption("2", "Second")),
            ChoiceSpec(ChoiceOption("1"), ChoiceOption("invalid")),
            ChoiceSpec(ChoiceOption("1"), ChoiceOption("11")),
        ):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                IntSettingSpec(choices, slider=True, max_value=10)
        choices = ChoiceSpec(ChoiceOption("1"), ChoiceOption("2"))
        with self.assertRaisesRegex(ValueError, "visible numeric"):
            IntSettingSpec(choices, slider=True, do_hide=Power_Level.admin)
        with self.assertRaisesRegex(ValueError, "paragraph"):
            Setting(IntSettingSpec(choices, slider=True), "Count", "count", [], default=1, paragraph=True)

    def test_float_sliders_accept_fractional_presets_and_reject_non_finite_stops(self) -> None:
        spec = FloatSettingSpec(
            ChoiceSpec(ChoiceOption("0.5", "Half"), ChoiceOption("2", "Double"), strict=False), slider=True,
        )
        self.assertEqual(spec.parse_input("Half"), 0.5)
        self.assertEqual(spec.parse_input("1.25"), 1.25)
        for invalid in ("nan", "inf", "-inf"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "finite"):
                FloatSettingSpec(ChoiceSpec(ChoiceOption("0"), ChoiceOption(invalid)), slider=True)
            with self.subTest(input_value=invalid), self.assertRaisesRegex(ValueError, "finite"):
                spec.parse_input(invalid)
            with self.subTest(typed_value=invalid), self.assertRaisesRegex(ValueError, "finite"):
                spec.validate_value(float(invalid))

    def test_strict_numeric_sliders_round_trip_noncanonical_preset_spellings(self) -> None:
        integer = Setting(
            IntSettingSpec(ChoiceSpec(ChoiceOption("01", "One"), ChoiceOption("02", "Two")), slider=True),
            "Count", "count", [], default=1,
        )
        fractional = Setting(
            FloatSettingSpec(ChoiceSpec(ChoiceOption("0.50", "Half"), ChoiceOption("2.00", "Double")), slider=True),
            "Scale", "scale", [], default=0.5,
        )
        for setting, edit, expected in ((integer, "2", 2), (fractional, "2.0", 2.0)):
            with self.subTest(setting=setting.key):
                setting.update(edit)
                self.assertEqual(setting.require_value(), expected)
                setting.load_value(setting.serialise_value())
                self.assertEqual(setting.require_value(), expected)

    def test_required_text_rejects_blank_direct_updates_without_losing_loaded_value(self) -> None:
        setting = Setting(StringSettingSpec(), "Name", "name", [], default="Name")
        setting.load_value("Loaded")
        for blank in ("", " ", "\n"):
            with self.subTest(blank=blank), self.assertRaisesRegex(ValueError, "must not be empty"):
                setting.update(blank)
            self.assertEqual(setting.value, "Loaded")

    def test_invalid_setting_logs_identify_the_key_without_exposing_the_value(self) -> None:
        setting = Setting(IntSettingSpec(is_sensitive=True), "Secret", "secret", [], default=0)
        for parse in (setting.update, setting.load_value):
            with self.subTest(parse=parse), self.assertLogs("apps._settings", level="WARNING") as captured:
                with self.assertRaises(ValueError):
                    parse("private-invalid-value")
            self.assertIn("key=secret", " ".join(captured.output))
            self.assertNotIn("private-invalid-value", " ".join(captured.output))

    def test_settings_manager_rejects_blank_required_text_without_losing_the_previous_draft(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={"ServerName": "Before"})
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            name = settings.get_setting("ServerName")
            assert name is not None
            manager.update_setting(42, name, "Pending")

            for blank in ("", " ", "\n"):
                with self.subTest(blank=blank), self.assertRaisesRegex(ValueError, "must not be empty"):
                    manager.update_setting(42, name, blank)

            self.assertEqual(name.value, "Before")
            self.assertEqual(manager.current_input_value(name, 42), "Pending")

    def test_unloaded_settings_cannot_be_serialised_or_persisted(self) -> None:
        setting = Setting(IntSettingSpec(), "Count", "count", [], default=10)
        with self.assertRaisesRegex(ValueError, "not been loaded"):
            setting.serialise_value()
        data: dict[str, object] = {}
        with self.assertRaisesRegex(ValueError, "not been loaded"):
            setting.set(data)
        self.assertEqual(data, {})

    def test_failed_reload_preserves_loaded_values_and_user_drafts(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "server.properties"
            pointer.write_text("max-players=20\nwhite-list=false\nmotd=Old\n")
            settings = Minecraft_Settings(pointer)
            manager = Settings_Manager(
                App_Config(name="minecraft_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="minecraft"),
                settings,
            )
            maximum, motd = settings.get_setting("max-players"), settings.get_setting("motd")
            assert maximum is not None and motd is not None
            manager.update_setting(42, motd, "Pending")
            pointer.write_text("max-players=99\nwhite-list=invalid\nmotd=New\n")

            with self.assertRaises(ValueError):
                manager.load(42)

            self.assertEqual(maximum.value, 20)
            self.assertEqual(motd.value, "Old")
            self.assertEqual(manager.current_input_value(motd, 42), "Pending")

    def test_missing_minecraft_properties_reset_to_defaults_and_can_be_saved(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer = Path(temporary) / "server.properties"
            pointer.write_text("motd=Custom\nmax-players=8\n")
            settings = Minecraft_Settings(pointer)
            pointer.write_text("# Properties removed externally\n")

            settings.load()

            maximum = settings.get_setting("max-players")
            assert maximum is not None
            self.assertEqual(maximum.value, maximum.default)
            maximum.update("42")
            settings.save()
            self.assertIn("max-players=42\n", pointer.read_text())
            self.assertIn("# Properties removed externally", pointer.read_text())

    def test_missing_sevendays_properties_reset_to_defaults_and_can_be_saved(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer, _ = _write_sevendays_xml_files(root, server_properties={"GameDifficulty": "4"})
            settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))
            _write_sevendays_xml_files(root, server_properties={"GameName": "MyGame"})

            settings.load()

            difficulty = settings.get_setting("GameDifficulty")
            assert difficulty is not None
            self.assertEqual(difficulty.value, difficulty.default)
            difficulty.update("5")
            settings.save()
            persisted = {node.get("name"): node.get("value") for node in ET.parse(pointer).getroot()}
            self.assertEqual(persisted["GameDifficulty"], "5")
            self.assertNotIn("TraderRektBiome", persisted)

    def test_trader_biomes_only_use_the_world_generator_config(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={"TraderRektBiome": "unknown"})
            settings = SevenDays_Settings(pointer)
            trader = settings.get_setting("TraderRektBiome")
            assert trader is not None
            self.assertEqual(trader.value, "forest")
            settings.save()
            self.assertIn('name="TraderRektBiome" value="unknown"', pointer.read_text())

    def test_duplicate_managed_properties_fail_on_load_and_save(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            minecraft_pointer = root / "server.properties"
            minecraft_pointer.write_text("max-players=20\n")
            minecraft = Minecraft_Settings(minecraft_pointer)
            sevendays_pointer, _ = _write_sevendays_xml_files(root, server_properties={"GameName": "MyGame"})
            sevendays = SevenDays_Settings(sevendays_pointer)
            minecraft_pointer.write_text("max-players=20\nmax-players=30\n")
            tree = ET.parse(sevendays_pointer)
            ET.SubElement(tree.getroot(), "property", name="GameName", value="Another")
            tree.write(sevendays_pointer)

            for settings in (minecraft, sevendays):
                original = settings.pointer.read_bytes()
                for operation in (settings.load, settings.save):
                    with self.subTest(app=type(settings).__name__, operation=operation.__name__):
                        with self.assertRaisesRegex(ValueError, "Duplicate"):
                            operation()
                        self.assertEqual(settings.pointer.read_bytes(), original)

    def test_sevendays_file_replacement_failure_rolls_back_both_config_files(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, mixer = _write_sevendays_xml_files(Path(temporary), server_properties={"ServerName": "Before"})
            settings = SevenDays_Settings(pointer)
            name = settings.get_setting("ServerName")
            assert name is not None
            name.update("After")
            original_server, original_mixer = pointer.read_bytes(), mixer.read_bytes()
            original_replace = Path.replace

            def replace(source: Path, target: Path) -> Path:
                if target == mixer:
                    raise OSError("write failed")
                return original_replace(source, target)

            with patch.object(Path, "replace", new=replace), self.assertRaisesRegex(OSError, "write failed"):
                settings.save()

            self.assertEqual(pointer.read_bytes(), original_server)
            self.assertEqual(mixer.read_bytes(), original_mixer)

    def test_choice_labels_are_accepted_and_displayed(self) -> None:
        setting: Setting[bool] = Setting[bool](
            BoolSettingSpec(ChoiceSpec(ChoiceOption("true", "Public"), ChoiceOption("false", "Private"))),
            Setting_Label.visibility,
            "public",
            ["visibility"],
            default=False,
        )

        setting.update("Public")

        self.assertIs(setting.value, True)
        self.assertEqual(setting.choice_label_for_value(), "Public")
        self.assertEqual(setting.display_value(), "Public (True)")

    def test_bool_setting_serialises_to_lowercase_true_false(self) -> None:
        setting: Setting[bool] = Setting[bool](
            BoolSettingSpec(), Setting_Label.visibility, "public", ["visibility"], default=False
        )

        setting.update("true")
        self.assertEqual(setting.serialise_value(), "true")

        setting.update("false")
        self.assertEqual(setting.serialise_value(), "false")

    def test_bool_settings_default_to_enabled_disabled_choices(self) -> None:
        setting: Setting[bool] = Setting[bool](BoolSettingSpec(), "Auto Pause", "FG.DSAutoPause", [], default=False)

        self.assertEqual(
            setting.choice_items(),
            (("Enabled", "true"), ("Disabled", "false")),
        )

    def test_setting_groups_sort_before_setting_labels(self) -> None:
        class _GroupedSettings(App_Settings):
            def _load(self) -> None:
                return None

            def save(self) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "settings.json"
            pointer.write_text("{}", encoding="utf-8")
            settings = _GroupedSettings(
                pointer,
                [
                    Setting(StringSettingSpec(), "Zulu", "ungrouped", [], default=""),
                    Setting(
                        StringSettingSpec(),
                        "Zulu",
                        "http-zulu",
                        [],
                        default="",
                        group=_TestSettingGroup.network,
                    ),
                    Setting(
                        StringSettingSpec(),
                        "Alpha",
                        "http-alpha",
                        [],
                        default="",
                        group=_TestSettingGroup.network,
                    ),
                    Setting(
                        StringSettingSpec(),
                        "Alpha",
                        "proxy-alpha",
                        [],
                        default="",
                        group=_TestSettingGroup.proxy,
                    ),
                ],
            )

        self.assertEqual(
            [setting.key for setting in settings.options],
            ["ungrouped", "http-alpha", "http-zulu", "proxy-alpha"],
        )

    def test_spec_based_setting_exposes_sensitive_and_blank_metadata(self) -> None:
        setting: Setting[str] = Setting[str](
            StringSettingSpec(allow_blank=True, is_sensitive=True),
            "Admin Password",
            "admin-password",
            [],
            default="",
        )

        self.assertTrue(setting.allows_blank_input)
        self.assertTrue(setting.is_sensitive)
        self.assertIsNone(setting.do_hide)
        setting.update("")
        self.assertEqual(setting.value, "")

    def test_setting_can_opt_into_hidden_value_policy_separately_from_sensitivity(self) -> None:
        setting: Setting[str] = Setting[str](
            StringSettingSpec(
                allow_blank=True,
                is_sensitive=True,
                do_hide=Power_Level.sudo,
            ),
            "Admin Password",
            "admin-password",
            [],
            default="",
        )

        self.assertTrue(setting.is_sensitive)
        self.assertEqual(setting.do_hide, Power_Level.sudo)

    def test_spec_based_bool_setting_supports_custom_choice_labels(self) -> None:
        setting: Setting[bool] = Setting[bool](
            BoolSettingSpec(ChoiceSpec(ChoiceOption("true", "Public"), ChoiceOption("false", "Private"))),
            Setting_Label.visibility,
            "public",
            [],
            default=False,
        )

        setting.update("Private")
        self.assertIs(setting.value, False)
        self.assertEqual(setting.choice_label_for_value(), "Private")

    def test_recent_inputs_track_recency_for_freeform_string_settings(self) -> None:
        setting = Setting(StringSettingSpec(allow_blank=True), Setting_Label.motd, "motd", [], default="")

        setting.update("alpha", remember_input=True)
        setting.update("beta", remember_input=True)
        setting.update("alpha", remember_input=True)

        self.assertEqual(setting.recent_inputs, ("alpha", "beta"))

    def test_recent_inputs_keep_last_twenty_five_values(self) -> None:
        setting = Setting(IntSettingSpec(), "View Distance", "view-distance", [], default=10)

        for value in range(30):
            setting.update(str(value), remember_input=True)

        self.assertEqual(len(setting.recent_inputs), 25)
        self.assertEqual(setting.recent_inputs[0], "29")
        self.assertEqual(setting.recent_inputs[-1], "5")

    def test_hidden_settings_do_not_track_recent_inputs(self) -> None:
        setting = Setting(
            StringSettingSpec(allow_blank=True, do_hide=Power_Level.admin),
            "Admin Token",
            "admin-token",
            [],
            default="",
        )

        setting.update("alpha", remember_input=True)

        self.assertFalse(setting.supports_recent_inputs)
        self.assertEqual(setting.recent_inputs, ())

    def test_int_setting_spec_rejects_negative_values_by_default(self) -> None:
        setting = Setting(IntSettingSpec(), "Spawn Protection", "spawn-protection", [], default=16)

        with self.assertRaisesRegex(ValueError, "Invalid value"):
            setting.update("-1")

    def test_int_setting_spec_can_allow_negative_values(self) -> None:
        setting = Setting(
            IntSettingSpec(allow_negative=True),
            "Offset",
            "offset",
            [],
            default=0,
        )

        setting.update("-1")

        self.assertEqual(setting.value, -1)

    def test_setting_default_is_normalised_and_exposed(self) -> None:
        setting = Setting(
            BoolSettingSpec(),
            "Whitelist",
            "white-list",
            [],
            default=True,
        )

        self.assertIs(setting.default, True)

    def test_freeform_string_settings_allow_blank_input_without_extra_flag(self) -> None:
        setting = Setting(StringSettingSpec(allow_blank=True), "Level Seed", "level-seed", [], default="")

        self.assertTrue(setting.allows_blank_input)
        setting.update("")
        self.assertEqual(setting.value, "")

    def test_settings_default_to_non_paragraph_and_can_opt_in(self) -> None:
        default_setting = Setting(StringSettingSpec(allow_blank=True), "Server Name", "server-name", [], default="")
        paragraph_setting = Setting(
            StringSettingSpec(allow_blank=True),
            Setting_Label.motd,
            "motd",
            [],
            default="",
            paragraph=True,
        )

        self.assertFalse(default_setting.paragraph)
        self.assertTrue(paragraph_setting.paragraph)

    def test_string_settings_do_not_allow_blank_input_by_default(self) -> None:
        setting = Setting(StringSettingSpec(), "Level Name", "level-name", [], default="world")

        self.assertFalse(setting.allows_blank_input)

    def test_setting_get_normalises_loaded_values(self) -> None:
        setting = Setting(BoolSettingSpec(), "Whitelist", "white-list", [], default=False)

        value = setting.get({"white-list": "true"})

        self.assertIs(value, True)
        self.assertIs(setting.value, True)

    def test_setting_get_uses_default_when_value_missing(self) -> None:
        setting = Setting(IntSettingSpec(), "Max Players", "max_players", [], default=8)

        value = setting.get({})

        self.assertEqual(value, 8)
        self.assertEqual(setting.value, 8)

    def test_loaded_int_values_outside_declared_range_are_rejected(self) -> None:
        setting = Setting(
            IntSettingSpec(min_value=2, max_value=8), "Max Players", "max_players", [], default=4,
        )
        setting.load_value("6")
        for value in ("1", "9"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "Invalid stored value"):
                    setting.get({"max_players": value})
                with self.assertRaisesRegex(ValueError, "Invalid stored value"):
                    setting.load_value(value)
                self.assertEqual(setting.value, 6)

    def test_setting_can_enforce_inclusive_app_version_bounds(self) -> None:
        setting = Setting(
            StringSettingSpec(allow_blank=True),
            "Gameplay Flag",
            "gameplay-flag",
            [],
            default="",
            min_app_version=AppVersion(main="1.1.0", build=100),
            max_app_version=AppVersion(main="1.1.0", build=200),
        )

        self.assertFalse(setting.supports_app_version(None))
        self.assertFalse(setting.supports_app_version(AppVersion(main="1.1.0", build=99)))
        self.assertTrue(setting.supports_app_version(AppVersion(main="1.1.0", build=100)))
        self.assertTrue(setting.supports_app_version(AppVersion(main="1.1.0", build=150)))
        self.assertFalse(setting.supports_app_version(AppVersion(main="1.1.0", build=201)))

    def test_app_settings_filter_unsupported_settings_by_current_version(self) -> None:
        class _VersionAwareSettings(App_Settings):
            def _load(self) -> None:
                return None

            def save(self) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "settings.json"
            pointer.write_text("{}", encoding="utf-8")
            always_setting = Setting(StringSettingSpec(allow_blank=True), "Always", "always", [], default="")
            gated_setting = Setting(
                StringSettingSpec(allow_blank=True),
                "Experimental",
                "experimental",
                [],
                default="",
                min_app_version=AppVersion(main="1.1.0", build=100),
            )
            settings = _VersionAwareSettings(
                pointer,
                [always_setting, gated_setting],
                version_getter=lambda: AppVersion(main="1.1.0", build=150),
            )

            self.assertEqual([setting.key for setting in settings.options], ["always", "experimental"])
            self.assertIs(settings.get_setting("experimental"), gated_setting)

            settings.set_version_getter(lambda: AppVersion(main="1.0.9"))

            self.assertEqual([setting.key for setting in settings.options], ["always"])
            self.assertIsNone(settings.get_setting("experimental"))

    def test_setting_bounds_allow_a_build_minimum_and_main_version_maximum(self) -> None:
        setting = Setting(
            BoolSettingSpec(), "Feature", "feature", [], default=False,
            min_app_version=AppVersion(main="2.6", build=10), max_app_version=AppVersion(main="2.6"),
        )

        self.assertFalse(setting.supports_app_version(AppVersion(main="2.6", build=9)))
        self.assertTrue(setting.supports_app_version(AppVersion(main="2.6", build=14)))
        self.assertFalse(setting.supports_app_version(AppVersion(main="3.0")))

    def test_settings_manager_discards_drafts_for_now_unsupported_settings(self) -> None:
        class _VersionAwareSettings(App_Settings):
            def _load(self) -> None:
                return None

            def save(self) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "settings.json"
            pointer.write_text("{}", encoding="utf-8")
            config = App_Config(
                name="dummy",
                instance_key="alpha",
                directory=Path(temp_dir),
                apps_dir=Path(temp_dir),
                scope="dummy",
                version=AppVersion(main="1.1.0", build=150),
            )
            gated_setting = Setting(
                StringSettingSpec(allow_blank=True),
                "Experimental",
                "experimental",
                [],
                default="",
                min_app_version=AppVersion(main="1.1.0", build=100),
            )
            settings = _VersionAwareSettings(pointer, [gated_setting])
            manager = Settings_Manager(config, settings)

            manager.update_setting(actor_user_id=42, setting=gated_setting, value="enabled")
            self.assertEqual(manager.pending_change_count(42), 1)

            config.version = AppVersion(main="1.0.9")

            self.assertEqual(manager.pending_change_count(42), 0)
            with self.assertRaisesRegex(ValueError, "no longer available"):
                manager.update_setting(actor_user_id=42, setting=gated_setting, value="enabled")
            self.assertEqual(manager.pending_change_count(42), 0)

    def test_settings_manager_applies_forced_setting_states(self) -> None:
        class _JsonSettings(App_Settings):
            def _load(self) -> None:
                data = json.loads(self.pointer.read_text(encoding="utf-8"))
                for setting in self.options:
                    setting.get(data)

            def save(self) -> None:
                data: dict[str, object] = {}
                for setting in self.options:
                    setting.set(data)
                self.pointer.write_text(json.dumps(data, indent=4), encoding="utf-8")

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pointer = root / "settings.json"
            pointer.write_text(
                json.dumps(
                    {
                        "visibility": {"public": False},
                        "require_user_verification": False,
                    },
                    indent=4,
                ),
                encoding="utf-8",
            )
            public_setting = Setting(
                BoolSettingSpec(ChoiceSpec(ChoiceOption("true", "Public"), ChoiceOption("false", "Private"))),
                Setting_Label.visibility,
                "public",
                ["visibility"],
                default=False,
                forced_state_rules=(
                    SettingStateForceRule(
                        True,
                        ForcedSettingState("require_user_verification", True),
                    ),
                ),
            )
            verification_setting = Setting(
                BoolSettingSpec(),
                "Require User Verification",
                "require_user_verification",
                [],
                default=False,
            )
            settings = _JsonSettings(pointer, [public_setting, verification_setting])
            manager = Settings_Manager(
                App_Config(
                    name="dummy",
                    instance_key="alpha",
                    directory=root,
                    apps_dir=root,
                    scope="dummy",
                ),
                settings,
            )

            manager.update_setting(actor_user_id=42, setting=public_setting, value="Public")

            self.assertEqual(manager.pending_change_count(42), 2)
            self.assertTrue(manager.has_pending_value(42, public_setting))
            self.assertTrue(manager.has_pending_value(42, verification_setting))
            self.assertIs(manager.value_for(verification_setting, 42), True)

            manager.save(42)

            saved = json.loads(pointer.read_text(encoding="utf-8"))
            self.assertIs(saved["visibility"]["public"], True)
            self.assertIs(saved["require_user_verification"], True)

    def test_forced_setting_state_is_removed_when_trigger_is_cleared(self) -> None:
        class _JsonSettings(App_Settings):
            def _load(self) -> None:
                data = json.loads(self.pointer.read_text(encoding="utf-8"))
                for setting in self.options:
                    setting.get(data)

            def save(self) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pointer = root / "settings.json"
            pointer.write_text(
                json.dumps(
                    {
                        "visibility": {"public": False},
                        "require_user_verification": False,
                    },
                    indent=4,
                ),
                encoding="utf-8",
            )
            public_setting = Setting(
                BoolSettingSpec(ChoiceSpec(ChoiceOption("true", "Public"), ChoiceOption("false", "Private"))),
                Setting_Label.visibility,
                "public",
                ["visibility"],
                default=False,
                forced_state_rules=(
                    SettingStateForceRule(
                        True,
                        ForcedSettingState("require_user_verification", True),
                    ),
                ),
            )
            verification_setting = Setting(
                BoolSettingSpec(),
                "Require User Verification",
                "require_user_verification",
                [],
                default=False,
            )
            settings = _JsonSettings(pointer, [public_setting, verification_setting])
            manager = Settings_Manager(
                App_Config(
                    name="dummy",
                    instance_key="alpha",
                    directory=root,
                    apps_dir=root,
                    scope="dummy",
                ),
                settings,
            )

            manager.update_setting(actor_user_id=42, setting=public_setting, value="Public")
            manager.update_setting(actor_user_id=42, setting=public_setting, value="Private")

            self.assertEqual(manager.pending_change_count(42), 0)
            self.assertFalse(manager.has_pending_value(42, public_setting))
            self.assertFalse(manager.has_pending_value(42, verification_setting))
            self.assertIs(manager.value_for(verification_setting, 42), False)

    def test_app_settings_exact_key_lookup_precedes_label_alias(self) -> None:
        class _LookupSettings(App_Settings):
            def _load(self) -> None:
                return None

            def save(self) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "settings.json"
            pointer.write_text("{}", encoding="utf-8")
            exact_key_setting = Setting(
                StringSettingSpec(allow_blank=True),
                "Factorio Password",
                "password",
                [],
                default="",
                power_level=Power_Level.root,
            )
            label_alias_setting = Setting(
                StringSettingSpec(allow_blank=True),
                "Password",
                "game_password",
                [],
                default="",
                power_level=Power_Level.sudo,
            )

            settings = _LookupSettings(pointer, [exact_key_setting, label_alias_setting])

            self.assertIs(settings.get_setting("password"), exact_key_setting)
            self.assertIs(settings.get_setting("game_password"), label_alias_setting)

    def test_settings_group_order_for_base_games(self) -> None:
        truck_groups = ["Server & Access", "Traffic", "Driving & Collisions", "Visibility"]
        for adapter, config, groups in (
            (ETS_Settings, "max_players: 8\n", truck_groups),
            (ATS_Settings, "max_players: 8\n", truck_groups),
            (Factorio_Settings, "{}", ["Server & Access", "Saves", "Pausing", "Network", "Factorio Account"]),
            (Minecraft_Settings, "level-name=world\n", ["Server & Access", "World", "Gameplay"]),
            (BeamMP_Settings, "[General]\n", [None]),
            (Gmod_Settings, "{}", [None]),
        ):
            with self.subTest(game=adapter.__name__), TemporaryDirectory() as temp:
                pointer = Path(temp) / "settings"
                pointer.write_text(config, encoding="utf-8")
                settings = adapter(pointer).settings_page_options
                self.assertEqual([group for group, _ in groupby(item.group for item in settings)], groups)

    def test_truck_player_sliders_reject_unsupported_values_on_load_and_edit(self) -> None:
        for settings_type in (ETS_Settings, ATS_Settings):
            with self.subTest(game=settings_type.__name__), TemporaryDirectory() as temp:
                pointer = Path(temp) / "server_config.sii"
                pointer.write_text("max_players: 20\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "max_players"):
                    settings_type(pointer)
                pointer.write_text("max_players: 8\n", encoding="utf-8")
                settings = settings_type(pointer)
                players = settings.get_setting("max_players")
                assert players is not None
                self.assertTrue(players.spec.slider)
                self.assertEqual(players.value, 8)
                self.assertEqual(tuple(int(value) for _, value in players.choice_items()), tuple(range(1, 9)))
                for invalid in ("0", "9", "1.5"):
                    with self.assertRaises(ValueError):
                        players.update(invalid)
                players.update("3")
                settings.save()
                settings.load()
                self.assertEqual(players.value, 3)
                self.assertIn("max_players: 3", pointer.read_text(encoding="utf-8"))

    def test_count_sliders_preserve_custom_values_across_saves(self) -> None:
        cases = (
            (BeamMP_Settings, "[General]\n", "MaxPlayers", (1, 2, 4, 8, 16, 32, 64), 65),
            (BeamMP_Settings, "[General]\n", "MaxCars", (1, 2, 3, 4, 6, 8, 10), 5),
            (Gmod_Settings, "{}", "max_players", (1, 4, 8, 16, 32, 64, 128), 48),
            (Minecraft_Settings, "level-name=world\n", "max-players", (*range(1, 9), 16, 64, 128, 256), 20),
            (Minecraft_Settings, "level-name=world\n", "spawn-protection", (0, 4, 8, 16, 32, 64, 128), 12),
        )
        for settings_type, source, key, stops, custom in cases:
            with self.subTest(key=key), TemporaryDirectory() as temp:
                pointer = Path(temp) / "settings"
                pointer.write_text(source, encoding="utf-8")
                settings = settings_type(pointer)
                item = settings.get_setting(key)
                assert item is not None
                self.assertTrue(item.spec.slider)
                self.assertEqual(tuple(int(raw) for _, raw in item.choice_items()), stops)
                self.assertIsNone(item.choice_label_for_value(custom))
                item.update(str(custom))
                settings.save()
                settings.load()
                self.assertEqual(item.value, custom)

    def test_beammp_rejects_zero_counts_on_load_and_edit(self) -> None:
        for key, label in (("MaxPlayers", "Max Players"), ("MaxCars", "Max Cars Per Player")):
            with self.subTest(key=key), TemporaryDirectory() as temp:
                pointer = Path(temp) / "ServerConfig.toml"
                pointer.write_text(f"[General]\n{key} = 0\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, f"{label}.*at least 1"):
                    BeamMP_Settings(pointer)
                pointer.write_text(f"[General]\n{key} = 1\n", encoding="utf-8")
                item = BeamMP_Settings(pointer).get_setting(key)
                assert item is not None
                with self.assertRaisesRegex(ValueError, "at least 1"):
                    item.update("0")
                self.assertEqual(item.value, 1)

    def test_minecraft_view_slider_saves_presets_and_custom_values_without_units(self) -> None:
        with TemporaryDirectory() as temp:
            pointer = Path(temp) / "server.properties"
            pointer.write_text("view-distance=19\n", encoding="utf-8")
            settings = Minecraft_Settings(pointer)
            distance = settings.get_setting("view-distance")
            assert distance is not None
            self.assertTrue(distance.spec.slider)
            self.assertEqual(distance.value, 19)
            for text, expected in (("24 chunks", 24), ("19", 19), ("64", 64)):
                with self.subTest(value=text):
                    distance.update(text)
                    settings.save()
                    settings.load()
                    self.assertEqual(distance.value, expected)
                    self.assertIn(f"view-distance={expected}\n", pointer.read_text(encoding="utf-8"))

    def test_sevendays_sliders_preserve_custom_percentages_limits_and_version_gates(self) -> None:
        keys = ("BlockDamagePlayer", "BlockDamageAI", "BlockDamageAIBM", "XPMultiplier", "LootAbundance")
        with TemporaryDirectory() as temp:
            pointer, _ = _write_sevendays_xml_files(
                Path(temp), server_properties={"ServerMaxAllowedViewDistance": "99", **dict.fromkeys(keys, "137")},
            )
            version = AppVersion(main="2.6")
            with self.assertRaisesRegex(ValueError, "View Distance"):
                SevenDays_Settings(pointer, version_getter=lambda: version)
            pointer, _ = _write_sevendays_xml_files(
                Path(temp), server_properties={"ServerMaxAllowedViewDistance": "12", **dict.fromkeys(keys, "137")},
            )
            settings = SevenDays_Settings(pointer, version_getter=lambda: version)
            distance = settings.get_setting("ServerMaxAllowedViewDistance")
            assert distance is not None
            self.assertTrue(distance.spec.slider)
            self.assertEqual(distance.value, 12)
            for invalid in ("5", "13"):
                with self.assertRaises(ValueError):
                    distance.update(invalid)
            for key in keys:
                setting = settings.get_setting(key)
                assert setting is not None
                self.assertTrue(setting.spec.slider)
                self.assertEqual(setting.value, 137)
                for text, expected in (("150%", 150), ("0%", 0), ("1000", 1000), ("137", 137)):
                    setting.update(text)
                    self.assertEqual(setting.value, expected)
                with self.assertRaises(ValueError):
                    setting.update("-1")
            settings.save()
            settings.load()
            persisted = _read_sevendays_properties(pointer)
            for key in keys:
                self.assertEqual(persisted[key], "137")
            version = AppVersion(main="3.0")
            for key in keys:
                self.assertIsNone(settings.get_setting(key))

    def test_minecraft_settings_round_trip_extended_server_properties(self) -> None:
        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "server.properties"
            pointer.write_text(
                "\n".join(
                    [
                        "allow-flight=true",
                        "enable-command-block=false",
                        "force-gamemode=false",
                        "gamemode=survival",
                        "level-name=world",
                        "level-seed=",
                        "max-players=10",
                        "motd=A Minecraft Server",
                        "white-list=false",
                        "enforce-whitelist=false",
                        "pvp=true",
                        "spawn-protection=16",
                        "view-distance=16",
                        "difficulty=easy",
                    ]
                ),
                encoding="utf-8",
            )

            settings = Minecraft_Settings(pointer)
            for key, value in {
                "allow-flight": "false",
                "enable-command-block": "true",
                "force-gamemode": "true",
                "gamemode": "creative",
                "level-name": "skyblock",
                "level-seed": "8675309",
                "white-list": "true",
                "enforce-whitelist": "true",
                "pvp": "false",
                "view-distance": "12",
                "spawn-protection": "Disabled",
            }.items():
                setting = settings.get_setting(key)
                if setting is None:
                    raise AssertionError(f"Missing setting {key}")
                setting.update(value)

            settings.save()

            saved = pointer.read_text(encoding="utf-8")
            self.assertIn("allow-flight=false", saved)
            self.assertIn("enable-command-block=true", saved)
            self.assertIn("force-gamemode=true", saved)
            self.assertIn("gamemode=creative", saved)
            self.assertIn("level-name=skyblock", saved)
            self.assertIn("level-seed=8675309", saved)
            self.assertIn("white-list=true", saved)
            self.assertIn("enforce-whitelist=true", saved)
            self.assertIn("pvp=false", saved)
            self.assertIn("view-distance=12", saved)
            self.assertIn("spawn-protection=0", saved)

    def test_minecraft_settings_round_trip_computercraft_server_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pointer = root / "server.properties"
            pointer.write_text("level-name=world\n", encoding="utf-8")
            computer_craft_pointer = _write_computercraft_config(root)

            settings = Minecraft_Settings(pointer)
            updates = {
                "computercraft.http.enabled": "false",
                "computercraft.http.websocket_enabled": "false",
                "computercraft.http.proxy.type": "SOCKS5",
                "computercraft.http.proxy.host": "proxy.example.test",
                "computercraft.http.proxy.port": "1080",
                "computercraft.peripheral.command_block_enabled": "true",
                "computercraft.peripheral.modem_range": "128",
                "computercraft.peripheral.modem_high_altitude_range": "512",
                "computercraft.peripheral.modem_range_during_storm": "96",
                "computercraft.peripheral.modem_high_altitude_range_during_storm": "256",
            }
            for key, value in updates.items():
                setting = settings.get_setting(key)
                if setting is None:
                    raise AssertionError(f"Missing setting {key}")
                setting.update(value)

            original_properties = pointer.read_bytes()
            original_computercraft = computer_craft_pointer.read_bytes()
            field, = settings.structured_fields()
            self.assertEqual((field.group_label, field.source_label), ("HTTP & Proxy", "ComputerCraft"))
            self.assertEqual(
                {option.group for option in settings.options if option.source_label == field.source_label},
                {"HTTP & Proxy", "Peripherals"},
            )
            changes = {field.key: SetValue(op="set", value=[
                {"source_index": 0, "host": "10.0.0.0/8", "action": "allow"},
                {"source_index": 1, "host": "*.example.test", "action": "deny"},
            ])}
            original_replace = Path.replace

            def replace(source: Path, target: Path) -> Path:
                if target == pointer:
                    raise OSError("write failed")
                return original_replace(source, target)

            with patch.object(Path, "replace", new=replace), self.assertRaisesRegex(OSError, "write failed"):
                settings.save_structured(changes)
            self.assertEqual(pointer.read_bytes(), original_properties)
            self.assertEqual(computer_craft_pointer.read_bytes(), original_computercraft)

            settings.save_structured(changes)

            saved_source = computer_craft_pointer.read_text(encoding="utf-8")
            saved = tomllib.loads(saved_source)
            self.assertEqual(
                saved,
                {
                    "http": {
                        "enabled": False,
                        "websocket_enabled": False,
                        "proxy": {
                            "type": "SOCKS5",
                            "host": "proxy.example.test",
                            "port": 1080,
                        },
                        "rules": [
                            {"host": "10.0.0.0/8", "action": "allow"},
                            {"host": "*.example.test", "action": "deny"},
                        ],
                    },
                    "peripheral": {
                        "command_block_enabled": True,
                        "modem_range": 128,
                        "modem_high_altitude_range": 512,
                        "modem_range_during_storm": 96,
                        "modem_high_altitude_range_during_storm": 256,
                        "unmanaged_setting": "preserved",
                    },
                },
            )
            self.assertIn('# Proxy hostname', saved_source)

    def test_minecraft_world_switch_requires_reload_before_computercraft_edits(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "server.properties"
            pointer.write_text("level-name=world\n")
            old_config = _write_computercraft_config(root)
            new_config = _write_computercraft_config(root, level_name="new-world")
            original_config = old_config.read_bytes()
            settings = Minecraft_Settings(pointer)
            manager = Settings_Manager(
                App_Config(name="minecraft_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="minecraft"),
                settings,
            )
            level_name = settings.get_setting("level-name")
            http_enabled = settings.get_setting("computercraft.http.enabled")
            assert level_name is not None and http_enabled is not None
            manager.update_setting(42, level_name, "new-world")
            manager.update_setting(42, http_enabled, "false")

            with self.assertRaisesRegex(ValueError, "reload settings before editing ComputerCraft"):
                manager.save(42)

            self.assertEqual(pointer.read_text(), "level-name=world\n")
            self.assertEqual(old_config.read_bytes(), original_config)
            self.assertEqual(new_config.read_bytes(), original_config)
            self.assertEqual(manager.pending_change_count(42), 2)
            self.assertIs(http_enabled.value, True)

            manager.update_setting(42, http_enabled, "true")
            manager.save(42)
            self.assertIn("level-name=new-world\n", pointer.read_text())
            self.assertIsNone(settings.get_setting(http_enabled.key))
            with self.assertRaisesRegex(ValueError, "no longer available"):
                manager.update_setting(42, http_enabled, "false")

            manager.load(42)
            reloaded_http = settings.get_setting(http_enabled.key)
            assert reloaded_http is not None
            manager.update_setting(42, reloaded_http, "false")
            manager.save(42)

            self.assertIs(tomllib.loads(new_config.read_text())["http"]["enabled"], False)
            self.assertEqual(old_config.read_bytes(), original_config)

    def test_computercraft_uses_the_exact_world_folder_name(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "server.properties"
            pointer.write_text("level-name=world \\u0020\n")
            computer_craft_pointer = _write_computercraft_config(root, level_name="world  ")
            settings = Minecraft_Settings(pointer)
            http_enabled = settings.get_setting("computercraft.http.enabled")
            assert http_enabled is not None
            http_enabled.update("false")

            settings.save()

            self.assertIs(tomllib.loads(computer_craft_pointer.read_text())["http"]["enabled"], False)

    def test_minecraft_settings_hide_computercraft_controls_without_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            pointer = Path(temp_dir) / "server.properties"
            pointer.write_text("level-name=world\n", encoding="utf-8")

            settings = Minecraft_Settings(pointer)

            self.assertIsNone(settings.get_setting("computercraft.http.enabled"))
            self.assertFalse(settings.structured_fields())
            self.assertNotIn(
                "computercraft.http.enabled",
                {setting.key for setting in settings.options},
            )

    def test_sevendays_settings_register_and_save_extended_server_config(self) -> None:
        property_values = {
            "ServerName": "Mr and Mrs Cream",
            "ServerDescription": "A 7 Days to Die server",
            "ServerPassword": "hugs",
            "ServerVisibility": "2",
            "ServerMaxWorldTransferSpeedKiBs": "1200",
            "ServerMaxPlayerCount": "3",
            "ServerReservedSlots": "0",
            "ServerAdminSlots": "0",
            "PlayerSafeZoneLevel": "5",
            "PlayerSafeZoneHours": "5",
            "BuildCreate": "false",
            "PersistentPlayerProfiles": "false",
            "BedrollDeadZoneSize": "15",
            "BedrollExpiryTime": "45",
            "MaxChunkAge": "-1",
            "AllowSpawnNearFriend": "2",
            "MaxSpawnedZombies": "64",
            "MaxSpawnedAnimals": "50",
            "ServerMaxAllowedViewDistance": "12",
            "LandClaimCount": "5",
            "LandClaimSize": "41",
            "LandClaimDeadZone": "30",
            "LandClaimExpiryTime": "7",
            "LandClaimDecayMode": "0",
            "LandClaimOnlineDurabilityModifier": "4",
            "LandClaimOfflineDurabilityModifier": "4",
            "LandClaimOfflineDelay": "0",
            "EACEnabled": "true",
            "GameWorld": "East Yebixi Mountains",
            "WorldGenSeed": "asdf",
            "WorldGenSize": "6144",
            "GameName": "7 Days To Dai With Nai",
            "GameDifficulty": "1",
            "BlockDamagePlayer": "100",
            "BlockDamageAI": "100",
            "BlockDamageAIBM": "100",
            "XPMultiplier": "110",
            "DayNightLength": "90",
            "DayLightLength": "18",
            "BiomeProgression": "true",
            "StormFreq": "100",
            "DeathPenalty": "1",
            "DropOnDeath": "1",
            "DropOnQuit": "0",
            "CameraRestrictionMode": "0",
            "JarRefund": "0",
            "EnemySpawnMode": "true",
            "EnemyDifficulty": "0",
            "ZombieFeralSense": "0",
            "ZombieMove": "0",
            "ZombieMoveNight": "3",
            "ZombieFeralMove": "3",
            "ZombieBMMove": "3",
            "AISmellMode": "3",
            "BloodMoonFrequency": "10",
            "BloodMoonRange": "0",
            "BloodMoonWarning": "6",
            "BloodMoonEnemyCount": "8",
            "LootAbundance": "100",
            "LootRespawnDays": "7",
            "AirDropFrequency": "72",
            "AirDropMarker": "true",
            "PartySharedKillRange": "200",
            "PlayerKillingMode": "3",
            "QuestProgressionDailyLimit": "4",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            settings: SevenDays_Settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))

            for key in property_values:
                self.assertIsNotNone(settings.get_setting(key), key)

            max_players = settings.get_setting("ServerMaxPlayerCount")
            biome_progression = settings.get_setting("BiomeProgression")
            visibility = settings.get_setting("ServerVisibility")
            world_gen_size = settings.get_setting("WorldGenSize")
            region = settings.get_setting("Region")
            eac_enabled = settings.get_setting("EACEnabled")
            spawn_near_friend = settings.get_setting("AllowSpawnNearFriend")
            land_claim_decay_mode = settings.get_setting("LandClaimDecayMode")
            view_distance = settings.get_setting("ServerMaxAllowedViewDistance")
            if (
                max_players is None
                or biome_progression is None
                or visibility is None
                or world_gen_size is None
                or region is None
                or eac_enabled is None
                or spawn_near_friend is None
                or land_claim_decay_mode is None
                or view_distance is None
            ):
                raise AssertionError("Missing expected 7D2D setting")

            self.assertEqual(max_players.value, 3)
            self.assertIs(biome_progression.value, True)
            self.assertIs(eac_enabled.value, True)
            self.assertEqual(visibility.choice_label_for_value(), "Public")
            self.assertEqual(spawn_near_friend.choice_label_for_value(), "Forest Only")
            self.assertEqual(land_claim_decay_mode.choice_label_for_value(), "Slow (Linear)")
            self.assertEqual(view_distance.value, 12)
            self.assertEqual(world_gen_size.choice_label_for_value(), "Small")
            self.assertEqual(region.desc, "Server browser region.")
            self.assertEqual(world_gen_size.desc, "RWG world size in blocks, including the advanced generator's presets.")
            self.assertEqual(eac_enabled.desc, "Require Easy Anti-Cheat for connecting clients.")

            for key, value in {
                "ServerDescription": "Private run",
                "ServerVisibility": "Friends",
                "ServerMaxWorldTransferSpeedKiBs": "1024",
                "ServerMaxPlayerCount": "32",
                "ServerReservedSlots": "12",
                "PlayerSafeZoneLevel": "8",
                "PlayerSafeZoneHours": "6",
                "BuildCreate": "true",
                "PersistentPlayerProfiles": "true",
                "BedrollDeadZoneSize": "20",
                "BedrollExpiryTime": "30",
                "MaxChunkAge": "37",
                "AllowSpawnNearFriend": "Always",
                "MaxSpawnedZombies": "80",
                "MaxSpawnedAnimals": "60",
                "ServerMaxAllowedViewDistance": "10",
                "LandClaimCount": "6",
                "LandClaimSize": "51",
                "LandClaimDeadZone": "40",
                "LandClaimExpiryTime": "10",
                "LandClaimDecayMode": "None Until Expired",
                "LandClaimOnlineDurabilityModifier": "5",
                "LandClaimOfflineDurabilityModifier": "6",
                "LandClaimOfflineDelay": "15",
                "EACEnabled": "false",
                "BiomeProgression": "false",
                "JarRefund": "60",
                "EnemySpawnMode": "false",
                "BloodMoonEnemyCount": "32",
                "AirDropMarker": "false",
                "WorldGenSize": "Medium",
                "QuestProgressionDailyLimit": "6",
            }.items():
                setting = settings.get_setting(key)
                if setting is None:
                    raise AssertionError(f"Missing setting {key}")
                setting.update(value)

            trader_rekt = settings.get_setting("TraderRektBiome")
            trader_jen = settings.get_setting("TraderJenBiome")
            if trader_rekt is None or trader_jen is None:
                raise AssertionError("Missing trader biome settings")
            trader_rekt.update("burntforest")
            trader_jen.update("forest")

            settings.save()

            saved: str = pointer.read_text(encoding="utf-8")
            self.assertIn('name="ServerDescription" value="Private run"', saved)
            self.assertIn('name="ServerVisibility" value="1"', saved)
            self.assertIn('name="ServerMaxWorldTransferSpeedKiBs" value="1024"', saved)
            self.assertIn('name="ServerMaxPlayerCount" value="32"', saved)
            self.assertIn('name="ServerReservedSlots" value="12"', saved)
            self.assertIn('name="PlayerSafeZoneLevel" value="8"', saved)
            self.assertIn('name="PlayerSafeZoneHours" value="6"', saved)
            self.assertIn('name="BuildCreate" value="true"', saved)
            self.assertIn('name="PersistentPlayerProfiles" value="true"', saved)
            self.assertIn('name="BedrollDeadZoneSize" value="20"', saved)
            self.assertIn('name="BedrollExpiryTime" value="30"', saved)
            self.assertIn('name="MaxChunkAge" value="37"', saved)
            self.assertIn('name="AllowSpawnNearFriend" value="1"', saved)
            self.assertIn('name="MaxSpawnedZombies" value="80"', saved)
            self.assertIn('name="MaxSpawnedAnimals" value="60"', saved)
            self.assertIn('name="ServerMaxAllowedViewDistance" value="10"', saved)
            self.assertIn('name="LandClaimCount" value="6"', saved)
            self.assertIn('name="LandClaimSize" value="51"', saved)
            self.assertIn('name="LandClaimDeadZone" value="40"', saved)
            self.assertIn('name="LandClaimExpiryTime" value="10"', saved)
            self.assertIn('name="LandClaimDecayMode" value="2"', saved)
            self.assertIn('name="LandClaimOnlineDurabilityModifier" value="5"', saved)
            self.assertIn('name="LandClaimOfflineDurabilityModifier" value="6"', saved)
            self.assertIn('name="LandClaimOfflineDelay" value="15"', saved)
            self.assertIn('name="EACEnabled" value="false"', saved)
            self.assertIn('name="BiomeProgression" value="false"', saved)
            self.assertIn('name="JarRefund" value="60"', saved)
            self.assertIn('name="EnemySpawnMode" value="false"', saved)
            self.assertIn('name="BloodMoonEnemyCount" value="32"', saved)
            self.assertIn('name="AirDropMarker" value="false"', saved)
            self.assertIn('name="WorldGenSize" value="8192"', saved)
            self.assertIn('name="QuestProgressionDailyLimit" value="6"', saved)
            rwgmixer_saved = (Path(temp_dir) / "Data" / "Config" / "rwgmixer.xml").read_text(encoding="utf-8")
            self.assertIn('partial_name="trader_rekt" biomeTags="burntforest"', rwgmixer_saved)
            self.assertIn('partial_name="trader_jen" biomeTags="forest"', rwgmixer_saved)

    def test_sevendays_chunk_reset_time_saves_disabled_and_custom_days(self) -> None:
        for version in ("2.6", "3.4"):
            with self.subTest(version=version), TemporaryDirectory() as temporary:
                pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={})
                app_version = AppVersion(main=version)
                settings = SevenDays_Settings(pointer, version_getter=lambda: app_version)
                manager = _sevendays_settings_manager(settings)
                manager.config.version = app_version
                reset_time = settings.get_setting("MaxChunkAge")
                profiles = settings.get_setting("PersistentPlayerProfiles")
                assert reset_time is not None and profiles is not None
                self.assertEqual(reset_time.value, -1)
                self.assertIs(profiles.value, False)
                manager.update_setting(42, profiles, "true")

                for value, expected in (("37", 37), ("Disabled", -1), ("-1", -1)):
                    with self.subTest(value=value):
                        manager.update_setting(42, reset_time, value)
                        manager.save(42)
                        settings.load()
                        self.assertEqual(_read_sevendays_properties(pointer)[reset_time.key], str(expected))
                        self.assertEqual(reset_time.value, expected)
                        self.assertIs(profiles.value, True)

                for parse in (reset_time.update, reset_time.load_value):
                    for value in ("-2", "1.5", "invalid"):
                        with self.subTest(parse=parse, value=value), self.assertRaises(ValueError):
                            parse(value)
                        self.assertEqual(reset_time.value, -1)

    def test_sevendays_map_rendering_enables_webdashboard_and_keeps_it_after_disabling(self) -> None:
        for version in ("2.6", "3.4"):
            for stored_value in (None, "false", "true"):
                with self.subTest(version=version, stored_value=stored_value), TemporaryDirectory[str]() as temp_dir:
                    properties = {"WebDashboardEnabled": "false"}
                    if stored_value is not None:
                        properties["EnableMapRendering"] = stored_value
                    pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=properties)
                    app_version = AppVersion(main=version)
                    settings = SevenDays_Settings(pointer, version_getter=lambda: app_version)
                    rendering = settings.get_setting("EnableMapRendering")
                    assert rendering is not None
                    self.assertIs(rendering.value, stored_value == "true")
                    self.assertIs(rendering.value_type, bool)
                    self.assertEqual(rendering.label, "Map Rendering")
                    self.assertEqual(rendering.power_level, Power_Level.sudo)

                    manager = _sevendays_settings_manager(settings)
                    for enabled in (True, False):
                        manager.update_setting(42, rendering, str(enabled).lower())
                        manager.save(42)

                        saved = _read_sevendays_properties(pointer)
                        self.assertEqual(saved["EnableMapRendering"], str(enabled).lower())
                        self.assertEqual(saved["WebDashboardEnabled"], "true")
                        settings.load()
                        self.assertIs(rendering.value, enabled)

    def test_sevendays_map_rendering_keeps_webdashboard_enabled_while_required(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties={
                "EnableMapRendering": "true", "WebDashboardEnabled": "true",
            })
            settings = SevenDays_Settings(pointer)
            dashboard = settings.get_setting("WebDashboardEnabled")
            assert dashboard is not None
            manager = _sevendays_settings_manager(settings)
            manager.update_setting(42, dashboard, "false")
            self.assertIs(manager.value_for(dashboard, 42), True)
            manager.save(42)
            self.assertEqual(_read_sevendays_properties(pointer)["WebDashboardEnabled"], "true")

    def test_settings_snapshot_preserves_actor_values_across_draft_updates_and_save(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties={
                "EnableMapRendering": "false", "WebDashboardEnabled": "false",
            })
            settings = SevenDays_Settings(pointer)
            rendering = settings.get_setting("EnableMapRendering")
            dashboard = settings.get_setting("WebDashboardEnabled")
            assert rendering is not None and dashboard is not None
            manager = _sevendays_settings_manager(settings)
            manager.update_setting(42, rendering, "true")
            pending = manager.snapshot(42)
            self.assertEqual(pending.pending_keys, {rendering.key, dashboard.key})
            self.assertEqual(pending.required_level, Power_Level.sudo)
            self.assertIs(pending.value_for(rendering), True)
            self.assertIs(pending.value_for(dashboard), True)
            other_actor = manager.snapshot(84)
            self.assertIs(other_actor.value_for(rendering), False)
            self.assertIs(other_actor.value_for(dashboard), False)
            self.assertFalse(other_actor.pending_keys)
            self.assertEqual(other_actor.required_level, Power_Level.user)
            manager.update_setting(42, rendering, "false")
            manager.save(42)
            self.assertIs(pending.value_for(rendering), True)
            self.assertIs(manager.snapshot(42).value_for(rendering), False)
            with self.assertRaises(TypeError):
                operator.setitem(cast(MutableMapping[str, object], pending.values), rendering.key, False)

    def test_sevendays_cancelled_map_rendering_draft_does_not_enable_webdashboard(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties={
                "EnableMapRendering": "false", "WebDashboardEnabled": "false",
            })
            settings = SevenDays_Settings(pointer)
            rendering = settings.get_setting("EnableMapRendering")
            assert rendering is not None
            manager = _sevendays_settings_manager(settings)
            manager.update_setting(42, rendering, "true")
            self.assertEqual(manager.pending_change_count(42), 2)
            manager.update_setting(42, rendering, "false")
            self.assertFalse(manager.has_pending_changes(42))
            manager.save(42)
            self.assertEqual(_read_sevendays_properties(pointer)["WebDashboardEnabled"], "false")

    def test_sevendays_settings_reject_invalid_restricted_values(self) -> None:
        property_values = {
            "ServerMaxWorldTransferSpeedKiBs": "1200",
            "ServerMaxPlayerCount": "8",
            "ServerReservedSlots": "0",
            "WorldGenSize": "6144",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            settings = SevenDays_Settings(pointer)
            transfer_speed = settings.get_setting("ServerMaxWorldTransferSpeedKiBs")
            world_gen_size = settings.get_setting("WorldGenSize")
            max_players = settings.get_setting("ServerMaxPlayerCount")
            if transfer_speed is None or world_gen_size is None or max_players is None:
                raise AssertionError("Missing expected 7D2D setting")

            transfer_speed.update("2049")
            self.assertEqual(transfer_speed.value, 2049)
            with self.assertRaises(ValueError):
                transfer_speed.update("-1")

            with self.assertRaisesRegex(ValueError, "must match provided choices"):
                world_gen_size.update("7000")

            max_players.update("64")
            self.assertEqual(max_players.value, 64)

    def test_reserved_slots_follow_the_final_player_limit_without_changing_admin_slots(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={
                "ServerMaxPlayerCount": "8", "ServerReservedSlots": "5", "ServerAdminSlots": "12",
            })
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            players = settings.get_setting("ServerMaxPlayerCount")
            reserved = settings.get_setting("ServerReservedSlots")
            assert players and reserved
            self.assertEqual(reserved.spec.hints.max_value_key, players.key)
            original = pointer.read_bytes()
            for setting, value in ((players, "4"), (reserved, "9")):
                with self.subTest(key=setting.key), self.assertRaisesRegex(ValueError, "cannot exceed Max Players"):
                    manager.update_setting(42, setting, value)
            self.assertFalse(manager.has_pending_changes(42))
            with self.assertRaisesRegex(ValueError, "cannot exceed Max Players"):
                manager.save(42, edits=[(players, "10"), (reserved, "11")])
            self.assertEqual(pointer.read_bytes(), original)
            manager.save(42, edits=[(reserved, "9"), (players, "9")])
            manager.load()
            self.assertEqual((players.value, reserved.value), (9, 9))
            self.assertEqual(_read_sevendays_properties(pointer)["ServerAdminSlots"], "12")

    def test_existing_excess_reserved_slots_only_block_edits_to_the_counts(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={
                "ServerMaxPlayerCount": "4", "ServerReservedSlots": "6",
            })
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            players = settings.get_setting("ServerMaxPlayerCount")
            reserved = settings.get_setting("ServerReservedSlots")
            admin = settings.get_setting("ServerAdminSlots")
            assert players and reserved and admin
            manager.save(42, edits=[(admin, "3")])
            manager.load()
            self.assertEqual((players.value, reserved.value, admin.value), (4, 6, 3))
            for setting, value in ((players, "5"), (reserved, "5")):
                with self.assertRaisesRegex(ValueError, "cannot exceed Max Players"):
                    manager.save(42, edits=[(setting, value)])
            manager.save(42, edits=[(reserved, "4")])
            reserved.update("6")
            with self.assertRaisesRegex(ValueError, "cannot exceed Max Players"):
                settings.save()
            self.assertEqual(_read_sevendays_properties(pointer)["ServerReservedSlots"], "4")

    def test_sevendays_settings_force_userdata_redirect_when_missing(self) -> None:
        property_values = {
            "ServerName": "Redirect Test",
            "GameWorld": "RWG",
            "GameName": "World",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            SevenDays_Settings(pointer)

            saved = pointer.read_text(encoding="utf-8")
            expected_userdata_path = (pointer.parent / "userdata").resolve()
            self.assertIn(f'name="UserDataFolder" value="{expected_userdata_path}"', saved)

    def test_sevendays_game_name_allows_supported_characters_in_fresh_worlds(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            pointer, _ = _write_sevendays_xml_files(
                root, server_properties={"GameWorld": "RWG", "GameName": "MyGame"}
            )
            (root / "userdata" / "GeneratedWorlds" / "Kotavu County").mkdir(parents=True)
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            game_world = settings.get_setting("GameWorld")
            game_name = settings.get_setting("GameName")
            if game_world is None or game_name is None:
                raise AssertionError("Missing expected 7D2D world save settings")

            for selection in ("new-rwg", "world:Kotavu%20County"):
                for value in ("The Leg", "AZaz09._-", "0", "  The Leg  "):
                    with self.subTest(selection=selection, value=value):
                        manager.update_setting(actor_user_id=42, setting=game_world, value=selection)
                        manager.update_setting(actor_user_id=42, setting=game_name, value=value)
                        manager.save(42)
                        stored_name = ET.parse(pointer).find("./property[@name='GameName']")
                        if stored_name is None:
                            raise AssertionError("Missing saved GameName property")
                        self.assertEqual(stored_name.get("value"), value.strip())
                        self.assertEqual(manager.current_input_value(game_name, 42), value.strip())

    def test_sevendays_game_name_rejects_invalid_drafts_without_changing_files(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            pointer, rwgmixer_pointer = _write_sevendays_xml_files(
                root, server_properties={"GameWorld": "RWG", "GameName": "MyGame"}
            )
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            game_name = settings.get_setting("GameName")
            if game_name is None:
                raise AssertionError("Missing expected 7D2D GameName setting")
            original_server = pointer.read_bytes()
            original_mixer = rwgmixer_pointer.read_bytes()

            invalid_names = (
                "The Leg!", "Save/name", "Save\\name", "Save:name", "Save?", "café", "Save🔥",
                "Save\tName", "Save\nName", "Save\x00Name", "\tSave", "Save\n", "", "   ", ".", "..", ".Save",
            )
            for value in invalid_names:
                with self.subTest(value=value):
                    with self.assertRaisesRegex(ValueError, "Save name \\(GameName\\)"):
                        manager.update_setting(actor_user_id=42, setting=game_name, value=value)
                    self.assertEqual(manager.pending_change_count(42), 0)
                    self.assertEqual(game_name.value, "MyGame")
                    self.assertEqual(pointer.read_bytes(), original_server)
                    self.assertEqual(rwgmixer_pointer.read_bytes(), original_mixer)

    def test_sevendays_settings_insert_missing_world_save_properties(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(
                Path(temp_dir), server_properties={"ServerName": "Defaults", "UnmanagedProperty": "preserved"}
            )
            settings = SevenDays_Settings(pointer)

            settings.save()

            stored = {node.get("name"): node.get("value") for node in ET.parse(pointer).getroot()}
            self.assertEqual(stored["GameName"], "MyGame")
            self.assertEqual(stored["GameWorld"], "Navezgane")
            self.assertEqual(stored["UnmanagedProperty"], "preserved")

    def test_sevendays_settings_validate_both_config_files_before_writing(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, mixer_pointer = _write_sevendays_xml_files(
                Path(temp_dir), server_properties={"GameWorld": "RWG", "GameName": "MyGame"}
            )
            settings = SevenDays_Settings(pointer)
            game_name = settings.get_setting("GameName")
            if game_name is None:
                raise AssertionError("Missing expected 7D2D GameName setting")
            game_name.update("NextSave")
            server_tree = ET.parse(pointer)
            for node in server_tree.getroot():
                if node.get("name") == "UserDataFolder":
                    node.set("value", "/external/userdata")
            server_tree.write(pointer, encoding="utf-8")
            mixer_pointer.write_text("<rwgmixer />", encoding="utf-8")
            original_server = pointer.read_bytes()
            original_mixer = mixer_pointer.read_bytes()

            with self.assertRaisesRegex(ValueError, "missing prefab_spawn_adjust"):
                settings.save()

            self.assertEqual(pointer.read_bytes(), original_server)
            self.assertEqual(mixer_pointer.read_bytes(), original_mixer)

    def test_sevendays_settings_exclude_invalid_discovered_save_names(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            pointer, _ = _write_sevendays_xml_files(
                root, server_properties={"GameWorld": "Kotavu County", "GameName": "GoodSave"}
            )
            for name in ("GoodSave", "The Leg!"):
                (root / "userdata" / "Saves" / "Kotavu County" / name).mkdir(parents=True)
            settings = SevenDays_Settings(pointer)
            game_world = settings.get_setting("GameWorld")
            if game_world is None:
                raise AssertionError("Missing expected 7D2D GameWorld setting")

            labels = [label for label, _ in game_world.choice_items()]

            self.assertIn("Kotavu County / GoodSave", labels)
            self.assertNotIn("Kotavu County / The Leg!", labels)

    def test_settings_snapshot_discovers_saves_once_and_tracks_catalogue_changes(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            pointer, _ = _write_sevendays_xml_files(
                root, server_properties={"UserDataFolder": "userdata", "GameWorld": "Navezgane", "GameName": "Current"}
            )
            settings = SevenDays_Settings(pointer)
            manager = _sevendays_settings_manager(settings)
            name = settings.get_setting("ServerName")
            assert name is not None
            manager.update_setting(42, name, "Pending")
            userdata = root / "userdata"
            with (
                patch("apps.sevendays._world_directories", wraps=_world_directories) as scan,
                patch.object(settings, "_build_world_catalogue", wraps=settings._build_world_catalogue) as rebuild,
                patch("apps.sevendays.ET.parse", side_effect=AssertionError("Unexpected serverconfig read")),
            ):
                snapshot = manager.snapshot(42)
                rebuild.assert_not_called()
                self.assertCountEqual(scan.call_args_list, [call(userdata / "Saves"), call(userdata / "GeneratedWorlds")])
            self.assertEqual(snapshot.revision, manager.revision(42))
            (userdata / "Saves" / "Navezgane" / "Another").mkdir(parents=True)
            self.assertNotEqual(snapshot.revision, manager.revision(42))

    def test_save_rechecks_discovered_worlds_after_authorisation(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            pointer, _ = _write_sevendays_xml_files(
                root, server_properties={"UserDataFolder": "userdata", "GameWorld": "Navezgane", "GameName": "Current"}
            )
            save = root / "userdata/Saves/Navezgane/Another"
            save.mkdir(parents=True)
            manager = _sevendays_settings_manager(SevenDays_Settings(pointer))
            world = manager.app.get_setting("GameWorld")
            assert world is not None
            snapshot = manager.snapshot(42)
            original = pointer.read_bytes()
            save.rmdir()
            with self.assertRaisesRegex(SettingsConflictError, "Configuration changed"):
                manager.save(42, edits=[(world, "save:Navezgane/Another")], snapshot=snapshot)
            self.assertEqual(pointer.read_bytes(), original)

    def test_sevendays_selection_labels_cannot_shadow_real_saves(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            pointer, _ = _write_sevendays_xml_files(
                root, server_properties={"GameWorld": "City", "GameName": "Fresh Characters"},
            )
            (root / "userdata/GeneratedWorlds/City").mkdir(parents=True)
            (root / "userdata/Saves/City/Fresh Characters").mkdir(parents=True)
            settings = SevenDays_Settings(pointer)
            world = settings.get_setting("GameWorld")
            assert world
            self.assertEqual(world.value, "save:City/Fresh%20Characters")
            for label, raw in world.choice_items():
                self.assertEqual(world.parse_input(label), raw)
                self.assertEqual(world.parse_input(raw), raw)
            self.assertNotIn(world.value, settings.conditions[0].values)
            self.assertEqual(world.parse_input(world.spec.input_text(world.value)), world.value)

    def test_sevendays_settings_reject_invalid_stored_game_names(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            for value in ("", "   ", "The Leg!", "MyGame&#10;"):
                with self.subTest(value=value):
                    pointer, _ = _write_sevendays_xml_files(
                        Path(temp_dir), server_properties={"GameWorld": "RWG", "GameName": value}
                    )
                    with self.assertRaisesRegex(ValueError, "GameName"):
                        SevenDays_Settings(pointer)

    def test_sevendays_game_name_is_revalidated_before_saving_any_world_selection(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            pointer, rwgmixer_pointer = _write_sevendays_xml_files(
                Path(temp_dir), server_properties={"GameWorld": "RWG", "GameName": "MyGame"}
            )
            settings = SevenDays_Settings(pointer)
            game_world = settings.get_setting("GameWorld")
            game_name = settings.get_setting("GameName")
            if game_world is None or game_name is None:
                raise AssertionError("Missing expected 7D2D world save settings")
            original_server = pointer.read_bytes()
            original_mixer = rwgmixer_pointer.read_bytes()

            for selection in ("new-rwg", "world:Kotavu%20County", "save:Kotavu%20County/The%20Leg%21"):
                with self.subTest(selection=selection):
                    game_world.value = selection
                    game_name.value = "MyGame" if selection.startswith("save:") else "The Leg!"
                    with self.assertRaisesRegex(ValueError, "may only contain A-Z"):
                        settings.save()
                    self.assertEqual(pointer.read_bytes(), original_server)
                    self.assertEqual(rwgmixer_pointer.read_bytes(), original_mixer)

    def test_sevendays_settings_force_userdata_redirect_when_present_with_other_value(self) -> None:
        property_values = {
            "UserDataFolder": "/var/lib/7d2d",
            "ServerName": "Redirect Test",
            "GameWorld": "RWG",
            "GameName": "World",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            settings = SevenDays_Settings(pointer)
            settings.save()

            saved = pointer.read_text(encoding="utf-8")
            expected_userdata_path = (pointer.parent / "userdata").resolve()
            self.assertIn(f'name="UserDataFolder" value="{expected_userdata_path}"', saved)
            self.assertNotIn('name="UserDataFolder" value="/var/lib/7d2d"', saved)

    def test_sevendays_world_save_selection_uses_discovered_pairs_and_fresh_generation(self) -> None:
        property_values = {
            "UserDataFolder": "userdata",
            "ServerName": "Choice Test",
            "GameWorld": "Navezgane",
            "GameName": "CurrentSave",
        }

        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            pointer, _ = _write_sevendays_xml_files(root, server_properties=property_values)
            (root / "userdata" / "Saves" / "Navezgane" / "CurrentSave").mkdir(parents=True)
            (root / "userdata" / "Saves" / "Wizefoco Mountains" / "ImportedSave").mkdir(parents=True)
            (root / "userdata" / "GeneratedWorlds" / "Wizefoco Mountains").mkdir(parents=True)
            (root / "userdata" / "Saves" / ".HiddenWorld" / "HiddenSave").mkdir(parents=True)
            (root / "userdata" / "Saves" / "Navezgane" / ".HiddenSave").mkdir(parents=True)

            settings = SevenDays_Settings(pointer)
            listed_settings = {setting.key: setting for setting in settings.options}
            game_world = listed_settings["GameWorld"]
            game_name = listed_settings["GameName"]

            self.assertTrue(game_world.strict_choice)
            self.assertFalse(game_name.strict_choice)
            self.assertEqual(
                game_world.choice_items(),
                (
                    ("Generate Fresh Random World", "new-rwg"),
                    ("Wizefoco Mountains / Fresh Characters", "world:Wizefoco%20Mountains"),
                    ("Navezgane / CurrentSave", "save:Navezgane/CurrentSave"),
                    ("Wizefoco Mountains / ImportedSave", "save:Wizefoco%20Mountains/ImportedSave"),
                ),
            )
            self.assertEqual(game_world.value, "save:Navezgane/CurrentSave")
            self.assertEqual(game_name.value, "CurrentSave")

            manager = Settings_Manager(
                App_Config(
                    name="sevendays_alpha",
                    instance_key="alpha",
                    directory=root,
                    apps_dir=root,
                    scope="sevendays",
                ),
                settings,
            )
            manager.update_setting(actor_user_id=42, setting=game_world, value="Wizefoco Mountains / ImportedSave")
            self.assertEqual(manager.current_input_value(game_name, 42), "ImportedSave")
            manager.update_setting(42, game_world, "new-rwg")
            self.assertEqual(manager.current_input_value(game_name, 42), "CurrentSave")
            seed = settings.get_setting("WorldGenSeed")
            size = settings.get_setting("WorldGenSize")
            assert seed is not None and size is not None
            manager.update_setting(42, seed, "Temporary")
            manager.update_setting(42, size, "8192")
            manager.update_setting(42, game_name, "NewName")
            manager.update_setting(42, game_world, "Wizefoco Mountains / Fresh Characters")
            self.assertEqual(manager.value_for(game_name, 42), "NewName")
            for item in (seed, size):
                self.assertFalse(manager.has_pending_value(42, item))
            with self.assertRaisesRegex(ValueError, "Generate Fresh Random World"):
                manager.update_setting(42, seed, "Rejected")
            manager.update_setting(42, game_world, "Wizefoco Mountains / ImportedSave")
            self.assertEqual(manager.value_for(game_name, 42), "ImportedSave")
            manager.save(42)
            switched = pointer.read_text(encoding="utf-8")
            self.assertIn('name="GameWorld" value="Wizefoco Mountains"', switched)
            self.assertIn('name="GameName" value="ImportedSave"', switched)

            manager.update_setting(actor_user_id=42, setting=game_world, value="Generate Fresh Random World")
            manager.update_setting(actor_user_id=42, setting=game_name, value="FreshSave")
            manager.save(42)
            generated = pointer.read_text(encoding="utf-8")
            self.assertIn('name="GameWorld" value="RWG"', generated)
            self.assertIn('name="GameName" value="FreshSave"', generated)

            manager.update_setting(actor_user_id=42, setting=game_world, value="Wizefoco Mountains / Fresh Characters")
            manager.update_setting(actor_user_id=42, setting=game_name, value="FreshCharacters")
            manager.save(42)
            fresh_characters = pointer.read_text(encoding="utf-8")
            self.assertIn('name="GameWorld" value="Wizefoco Mountains"', fresh_characters)
            self.assertIn('name="GameName" value="FreshCharacters"', fresh_characters)

    def test_sevendays_quest_daily_limit_saves_and_reloads_unlimited(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(
                Path(temporary), server_properties={"QuestProgressionDailyLimit": "4"},
            )
            settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))
            manager = _sevendays_settings_manager(settings)
            manager.config.version = AppVersion(main="2.6")
            limit = settings.get_setting("QuestProgressionDailyLimit")
            assert limit is not None
            self.assertEqual(limit.default, 4)
            self.assertIn(("Unlimited", "-1"), limit.choice_items())
            self.assertFalse(limit.strict_choice)

            for value, expected in (("Unlimited", -1), ("-1", -1), ("1", 1), ("10", 10), ("11", 11)):
                with self.subTest(value=value):
                    manager.update_setting(42, limit, value)
                    manager.save(42)
                    persisted = _read_sevendays_properties(pointer)
                    self.assertEqual(persisted[limit.key], str(expected))
                    settings.load()
                    self.assertEqual(limit.value, expected)
                    if expected == -1:
                        self.assertEqual(limit.display_value(), "Unlimited (-1)")

    def test_sevendays_quest_daily_limit_rejects_invalid_negative_values(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(
                Path(temporary), server_properties={"QuestProgressionDailyLimit": "4"},
            )
            settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))
            limit = settings.get_setting("QuestProgressionDailyLimit")
            assert limit is not None

            for parse in (limit.update, limit.load_value):
                for value in ("-2", "-10", "1.5", "invalid"):
                    with self.subTest(parse=parse, value=value), self.assertRaises(ValueError):
                        parse(value)
                    self.assertEqual(limit.value, 4)

    def test_sevendays_transfer_speed_slider_preserves_presets_and_custom_values(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(
                Path(temporary), server_properties={"ServerMaxWorldTransferSpeedKiBs": "4096"},
            )
            settings = SevenDays_Settings(pointer)
            transfer_speed = settings.get_setting("ServerMaxWorldTransferSpeedKiBs")
            assert transfer_speed is not None
            self.assertTrue(transfer_speed.spec.slider)
            self.assertEqual(
                transfer_speed.choice_items(),
                tuple((f"{speed} KiB/s", str(speed)) for speed in (256, 512, 768, 1024, 1536, 2048)),
            )
            self.assertEqual(transfer_speed.value, 4096)
            settings.save()
            self.assertEqual(_read_sevendays_properties(pointer)[transfer_speed.key], "4096")

            for value in ("0", "1536", "2049", "8192"):
                with self.subTest(value=value):
                    transfer_speed.update(value)
                    settings.save()
                    self.assertEqual(_read_sevendays_properties(pointer)[transfer_speed.key], value)
                    settings.load()
                    self.assertEqual(transfer_speed.value, int(value))

    def test_sevendays_settings_save_advanced_world_sizes(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer, _ = _write_sevendays_xml_files(Path(temporary), server_properties={"WorldGenSize": "4096"})
            settings = SevenDays_Settings(pointer)
            world_size = settings.get_setting("WorldGenSize")
            assert world_size is not None
            self.assertEqual(world_size.value, 4096)

            for value in ("2048", "3072", "5120", "7168", "9216"):
                with self.subTest(value=value):
                    world_size.update(value)
                    settings.save()
                    persisted = _read_sevendays_properties(pointer)
                    self.assertEqual(persisted[world_size.key], value)
                    settings.load()
                    self.assertEqual(world_size.value, int(value))
            with self.assertRaises(ValueError):
                world_size.update("12288")

    def test_sevendays_settings_blank_camera_restriction_keeps_default(self) -> None:
        property_values = {
            "CameraRestrictionMode": "",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="3.0"))
            camera_restriction = settings.get_setting("CameraRestrictionMode")
            if camera_restriction is None:
                raise AssertionError("Missing camera restriction setting")

            self.assertEqual(camera_restriction.value, 0)

            settings.save()

            saved = pointer.read_text(encoding="utf-8")
            self.assertIn('name="CameraRestrictionMode" value="0"', saved)

    def test_sevendays_save_loads_settings_when_the_version_becomes_supported(self) -> None:
        properties = {
            "BiomeProgression": "false", "GameDifficulty": "4", "XPMultiplier": "150",
            "EnemySpawnMode": "false", "BloodMoonEnemyCount": "32",
        }
        for initial_version in (None, AppVersion(main="3.0")):
            with self.subTest(initial_version=initial_version), TemporaryDirectory() as temp:
                pointer, _ = _write_sevendays_xml_files(Path(temp), server_properties=properties)
                version = initial_version
                settings = SevenDays_Settings(pointer, version_getter=lambda: version)
                self.assertIsNone(settings.get_setting("BiomeProgression"))
                self.assertIsNone(settings.get_setting("EnemySpawnMode"))
                self.assertIsNone(settings.get_setting("BloodMoonEnemyCount"))

                settings.save()
                persisted = _read_sevendays_properties(pointer)
                for key, value in properties.items():
                    self.assertEqual(persisted[key], value, key)

                version = AppVersion(main="2.6")
                settings.save()

                persisted = {node.get("name"): node.get("value") for node in ET.parse(pointer).getroot()}
                for key, value in properties.items():
                    self.assertEqual(persisted[key], value, key)

    def test_sevendays_save_rejects_invalid_newly_supported_settings_before_writing(self) -> None:
        with TemporaryDirectory() as temp:
            pointer, rwgmixer = _write_sevendays_xml_files(
                Path(temp), server_properties={"XPMultiplier": "150", "BiomeProgression": "invalid"},
            )
            version = AppVersion(main="3.0")
            settings = SevenDays_Settings(pointer, version_getter=lambda: version)
            manager = _sevendays_settings_manager(settings)
            original_config = pointer.read_bytes()
            original_rwgmixer = rwgmixer.read_bytes()

            manager.config.version = AppVersion(main="2.6")
            xp_multiplier = settings.get_setting("XPMultiplier")
            assert xp_multiplier is not None
            previous_value = xp_multiplier.value
            with self.assertRaisesRegex(ValueError, "Biome Progression"):
                manager.save(42)

            self.assertEqual(pointer.read_bytes(), original_config)
            self.assertEqual(rwgmixer.read_bytes(), original_rwgmixer)
            self.assertIs(xp_multiplier.value, previous_value)

    def test_sevendays_sandbox_code_requires_version_three(self) -> None:
        property_values = {
            "SandboxCode": "AAAJABJACJADJARFBNC",
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer, _ = _write_sevendays_xml_files(Path(temp_dir), server_properties=property_values)

            settings_v2 = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.0"))
            settings_v3 = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="3.0"))

            self.assertIsNone(settings_v2.get_setting("SandboxCode"))
            sandbox_code = settings_v3.get_setting("SandboxCode")
            if sandbox_code is None:
                raise AssertionError("Missing expected 7D2D sandbox code setting")
            self.assertEqual(sandbox_code.value, "AAAJABJACJADJARFBNC")

            with self.assertRaisesRegex(ValueError, "Invalid value for Sandbox Code"):
                sandbox_code.update("")

    def test_sevendays_trader_biomes_swap_without_overlap(self) -> None:
        property_values = {
            "ServerName": "Biomes",
            "ServerDescription": "Biomes",
            "ServerPassword": "",
            "ServerVisibility": "2",
            "ServerMaxWorldTransferSpeedKiBs": "512",
            "ServerMaxPlayerCount": "8",
            "ServerReservedSlots": "0",
            "ServerAdminSlots": "0",
            "GameWorld": "RWG",
            "WorldGenSeed": "seed",
            "WorldGenSize": "6144",
            "GameName": "World",
            "GameDifficulty": "1",
            "BlockDamagePlayer": "100",
            "BlockDamageAI": "100",
            "BlockDamageAIBM": "100",
            "XPMultiplier": "100",
            "DayNightLength": "60",
            "DayLightLength": "18",
            "BiomeProgression": "true",
            "WebDashboardEnabled": "false",
            "StormFreq": "100",
            "DeathPenalty": "1",
            "DropOnDeath": "1",
            "DropOnQuit": "0",
            "CameraRestrictionMode": "0",
            "JarRefund": "60",
            "EnemyDifficulty": "0",
            "ZombieFeralSense": "0",
            "ZombieMove": "0",
            "ZombieMoveNight": "3",
            "ZombieFeralMove": "3",
            "ZombieBMMove": "3",
            "AISmellMode": "3",
            "BloodMoonFrequency": "7",
            "BloodMoonRange": "0",
            "BloodMoonWarning": "8",
            "LootAbundance": "100",
            "LootRespawnDays": "7",
            "AirDropFrequency": "72",
            "AirDropMarker": "true",
            "PartySharedKillRange": "100",
            "PlayerKillingMode": "3",
            "QuestProgressionDailyLimit": "4",
        }

        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            pointer, _ = _write_sevendays_xml_files(root, server_properties=property_values)
            settings = SevenDays_Settings(pointer)
            manager = Settings_Manager(
                App_Config(
                    name="sevendays_alpha",
                    instance_key="alpha",
                    directory=root,
                    apps_dir=root,
                    scope="sevendays",
                ),
                settings,
            )
            rekt = settings.get_setting("TraderRektBiome")
            jen = settings.get_setting("TraderJenBiome")
            if rekt is None or jen is None:
                raise AssertionError("Missing trader biome settings")

            manager.update_setting(actor_user_id=42, setting=rekt, value="Burnt Forest")

            self.assertEqual(manager.current_input_value(rekt, 42), "Burnt Forest")
            self.assertEqual(manager.current_input_value(jen, 42), "Forest")

            manager.save(42)

            saved_rwgmixer = (root / "Data" / "Config" / "rwgmixer.xml").read_text(encoding="utf-8")
            self.assertIn('partial_name="trader_rekt" biomeTags="burntforest"', saved_rwgmixer)
            self.assertIn('partial_name="trader_jen" biomeTags="forest"', saved_rwgmixer)

    def test_factorio_sliders_save_numeric_presets_and_custom_values(self) -> None:
        cases = (
            ("max_players", "Unlimited", "256 players", 257),
            ("max_upload_in_kilobytes_per_second", "Unlimited", "32768 KiB/s", 1234),
            ("max_upload_slots", "Unlimited", "32 slots", 9),
            ("minimum_latency_in_ticks", "None", "60 ticks", 11),
            ("autosave_interval", None, "120 minutes", 0),
            ("afk_autokick_interval", "Never", "360 minutes", 17),
        )
        with TemporaryDirectory() as temp:
            settings, _, _ = _factorio_settings_with_instance_config(Path(temp))
            for key, zero_label, last_label, custom in cases:
                with self.subTest(key=key):
                    item = settings.get_setting(key)
                    assert item is not None
                    self.assertTrue(item.spec.slider)
                    self.assertFalse(item.strict_choice)
                    self.assertEqual(item.choice_label_for_value(0), zero_label)
                    self.assertEqual(item.choice_items()[-1][0], last_label)
                    self.assertIsNotNone(item.choice_label_for_value(item.default))
                    self.assertIsNone(item.choice_label_for_value(custom))
                    if zero_label:
                        self.assertEqual(item.parse_input(zero_label), 0)
                    with self.assertRaises(ValueError):
                        item.parse_input("-1")
                    item.update(str(custom))
            settings.save()
            settings.load()
            saved = json.loads(settings.pointer.read_text(encoding="utf-8"))
            for key, _, _, custom in cases:
                item = settings.get_setting(key)
                assert item is not None
                self.assertEqual(saved[key], custom)
                self.assertEqual(item.value, custom)

    def test_factorio_settings_register_comments_and_root_only_fields(self) -> None:
        visibility_comment: list[str] = [
            "public: Game will be published on the official Factorio matching server",
            "lan: Game will be broadcast on LAN",
        ]
        credentials_comment = "Your factorio.com login credentials. Required for games with visibility public"
        username_comment = "Comment based username description that should be ignored."
        username_description = "Factorio account username used for mod portal authentication."
        token_comment = "Authentication token. May be used instead of 'password' above."
        payload: dict[str, str | int | list[str] | dict[str, bool] | bool] = {
            "name": "Rail Society 2 test",
            "description": "Rail Harder",
            "_comment_max_players": "Maximum number of players allowed, admins can join even a full server. 0 means unlimited.",
            "max_players": 5,
            "_comment_visibility": visibility_comment,
            "visibility": {"public": False, "lan": True},
            "game_password": "hugs",
            "_comment_require_user_verification": (
                "When set to true, the server will only allow clients that have a valid Factorio.com account"
            ),
            "require_user_verification": False,
            "_comment_max_upload_in_kilobytes_per_second": "optional, default value is 0. 0 means unlimited.",
            "max_upload_in_kilobytes_per_second": 0,
            "_comment_max_upload_slots": "optional, default value is 5. 0 means unlimited.",
            "max_upload_slots": 5,
            "_comment_minimum_latency_in_ticks": (
                "optional one tick is 16ms in default speed, default value is 0. 0 means no minimum."
            ),
            "minimum_latency_in_ticks": 0,
            "_comment_max_heartbeats_per_second": (
                "Network tick rate. Maximum rate game updates packets are sent at before bundling them together."
            ),
            "max_heartbeats_per_second": 60,
            "_comment_autosave_interval": "Autosave interval in minutes",
            "autosave_interval": 10,
            "_comment_ignore_player_limit_for_returning_players": (
                "Players that played on this map already can join even when the max player limit was reached."
            ),
            "ignore_player_limit_for_returning_players": False,
            "_comment_afk_autokick_interval": "How many minutes until someone is kicked when doing nothing, 0 for never.",
            "afk_autokick_interval": 0,
            "_comment_auto_pause": "Whether should the server be paused when no players are present.",
            "auto_pause": True,
            "_comment_auto_pause_when_players_connect": (
                "Whether should the server be paused when someone is connecting to the server."
            ),
            "auto_pause_when_players_connect": False,
            "only_admins_can_pause_the_game": True,
            "_comment_autosave_only_on_server": (
                "Whether autosaves should be saved only on server or also on all connected clients. Default is true."
            ),
            "autosave_only_on_server": True,
            "_comment_credentials": credentials_comment,
            "_comment_username": username_comment,
            "username": "APasz",
            "password": "",
            "_comment_token": token_comment,
            "token": "c44859afb3b45ac346debd70b0d2da",
            "_comment_non_blocking_saving": "Highly experimental feature, enable only at your own risk of losing your saves.",
            "non_blocking_saving": True,
        }

        with TemporaryDirectory[str]() as temp_dir:
            pointer: Path = Path(temp_dir) / "server-settings.json"
            pointer.write_text(json.dumps(payload, indent=4), encoding="utf-8")

            settings: Factorio_Settings = Factorio_Settings(pointer)

            for key in (
                "require_user_verification",
                "max_upload_in_kilobytes_per_second",
                "max_upload_slots",
                "minimum_latency_in_ticks",
                "max_heartbeats_per_second",
                "autosave_interval",
                "ignore_player_limit_for_returning_players",
                "afk_autokick_interval",
                "auto_pause",
                "auto_pause_when_players_connect",
                "only_admins_can_pause_the_game",
                "autosave_only_on_server",
                "username",
                "password",
                "token",
                "non_blocking_saving",
            ):
                self.assertIsNotNone(settings.get_setting(key), key)

            visibility = settings.get_setting("public")
            username = settings.get_setting("username")
            password = settings.get_setting("password")
            token = settings.get_setting("token")
            heartbeats = settings.get_setting("max_heartbeats_per_second")
            verification = settings.get_setting("require_user_verification")
            autosave_server_only = settings.get_setting("autosave_only_on_server")
            if any(
                item is None
                for item in (visibility, username, password, token, heartbeats, verification, autosave_server_only)
            ):
                raise AssertionError("Missing expected Factorio setting")
            assert visibility is not None
            assert username is not None
            assert password is not None
            assert token is not None
            assert heartbeats is not None
            assert verification is not None
            assert autosave_server_only is not None

            self.assertEqual(visibility.desc, visibility_comment[0] + " " + visibility_comment[1])
            self.assertEqual(username.desc, username_description)
            self.assertEqual(password.desc, credentials_comment)
            self.assertEqual(token.desc, token_comment)
            self.assertEqual(username.power_level.name, "root")
            self.assertEqual(password.power_level.name, "root")
            self.assertEqual(token.power_level.name, "root")
            self.assertEqual(heartbeats.value, 60)
            self.assertIs(verification.value, False)
            self.assertIs(autosave_server_only.value, True)

            for key, value in {
                "public": "Public",
                "require_user_verification": "true",
                "max_upload_slots": "9",
                "max_heartbeats_per_second": "120",
                "auto_pause": "false",
                "username": "RailAdmin",
                "token": "new-token",
                "non_blocking_saving": "true",
            }.items():
                setting = settings.get_setting(key)
                if setting is None:
                    raise AssertionError(f"Missing setting {key}")
                setting.update(value)

            settings.save()

            saved = json.loads(pointer.read_text(encoding="utf-8"))
            self.assertIs(saved["visibility"]["public"], True)
            self.assertIs(saved["require_user_verification"], True)
            self.assertEqual(saved["max_upload_slots"], 9)
            self.assertEqual(saved["max_heartbeats_per_second"], 120)
            self.assertIs(saved["auto_pause"], False)
            self.assertEqual(saved["username"], "RailAdmin")
            self.assertEqual(saved["token"], "new-token")
            self.assertIs(saved["non_blocking_saving"], True)
            self.assertEqual(saved["_comment_token"], payload["_comment_token"])

    def test_factorio_fresh_name_follows_final_selection_and_discards_inactive_drafts(self) -> None:
        with TemporaryDirectory() as temp:
            settings, cfg, instances = _factorio_settings_with_instance_config(Path(temp))
            manager = Settings_Manager(cfg, settings)
            selection = settings.get_setting("factorio_save_selection")
            name = settings.get_setting("factorio_fresh_save_file")
            assert selection and name
            before = instances.read_bytes()
            with self.assertRaisesRegex(ValueError, "Create Fresh World"):
                manager.save(42, edits=[(name, "Wrong"), (selection, "latest")])
            self.assertEqual(instances.read_bytes(), before)
            manager.update_setting(42, selection, "fresh")
            manager.update_setting(42, name, "Transient")
            manager.update_setting(42, selection, "latest")
            self.assertFalse(manager.has_pending_changes(42))
            manager.save(42, edits=[(name, "Orbit"), (selection, "fresh")])
            self.assertEqual(cfg.factorio_save_file, "Orbit.zip")

    def test_factorio_filenames_cannot_redirect_a_stored_selection(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            saves = root / "saves"
            saves.mkdir()
            for filename in ("Alpha.zip", "save:Alpha.zip", "Upper.ZIP", ".zip", " invalid.zip"):
                (saves / filename).touch()
            settings, cfg, _ = _factorio_settings_with_instance_config(root)
            cfg.factorio_save_file = "Alpha.zip"
            manager = Settings_Manager(cfg, settings)
            selection = settings.get_setting("factorio_save_selection")
            assert selection
            self.assertEqual(selection.value, "save:Alpha.zip")
            self.assertEqual(len(selection.choice_items()), 5)
            for label, raw in selection.choice_items():
                self.assertEqual(selection.parse_input(label), raw)
                self.assertEqual(selection.parse_input(raw), raw)
            manager.save(42)
            self.assertEqual(cfg.factorio_save_file, "Alpha.zip")
            manager.save(42, edits=[(selection, "save:save:Alpha.zip")])
            self.assertEqual(cfg.factorio_save_file, "save:Alpha.zip")

    def test_factorio_pending_save_selection_must_still_be_available(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            save = root / "saves" / "Alpha.zip"
            save.parent.mkdir()
            save.write_bytes(b"save")
            settings, cfg, instances = _factorio_settings_with_instance_config(root)
            manager = Settings_Manager(cfg, settings)
            selection = settings.get_setting("factorio_save_selection")
            assert selection
            before = instances.read_bytes()
            manager.update_setting(42, selection, "Alpha.zip")
            save.unlink()
            with self.assertRaisesRegex(ValueError, "no longer available"):
                manager.save(42)
            self.assertTrue(manager.has_pending_changes(42))
            self.assertEqual(instances.read_bytes(), before)
            manager.save(42, edits=[(selection, "latest")])
            self.assertFalse(manager.has_pending_changes(42))

    def test_factorio_settings_selects_a_discovered_save_without_modifying_server_settings(self) -> None:
        with TemporaryDirectory[str]() as temp_dir:
            root = Path(temp_dir)
            saves_directory = root / "saves"
            saves_directory.mkdir()
            (saves_directory / "Alpha.zip").write_bytes(b"save")
            settings, cfg, instances = _factorio_settings_with_instance_config(root)
            selection = settings.get_setting("factorio_save_selection")
            if selection is None:
                raise AssertionError("Missing Factorio save selection setting")

            self.assertEqual(
                selection.spec.choice_items(),
                (("Latest Save", "latest"), ("Create Fresh World", "fresh"), ("Alpha.zip", "save:Alpha.zip")),
            )
            selection.update("Alpha.zip")
            settings.save()

            self.assertEqual(cfg.factorio_save_file, "Alpha.zip")
            self.assertFalse(cfg.factorio_create_fresh_world)
            self.assertNotIn("factorio_save_selection", json.loads(settings.pointer.read_text(encoding="utf-8")))

            fresh_save_name = settings.get_setting("factorio_fresh_save_file")
            if fresh_save_name is None:
                raise AssertionError("Missing Factorio fresh save name setting")
            selection.update("Create Fresh World")
            fresh_save_name.update("Orbit")
            settings.save()

            self.assertEqual(cfg.factorio_save_file, "Orbit.zip")
            self.assertTrue(cfg.factorio_create_fresh_world)
            self.assertEqual(cfg.factorio_fresh_save_file, "Orbit")
            self.assertEqual(json.loads(instances.read_text()), {
                "alpha": {
                    "enabled": True, "factorio_save_file": "Orbit.zip", "factorio_create_fresh_world": True,
                    "factorio_fresh_save_file": "Orbit",
                },
                "other": {"enabled": False},
            })

    def test_factorio_save_selection_detects_only_conflicting_instance_changes(self) -> None:
        with TemporaryDirectory() as temporary:
            settings, cfg, instances = _factorio_settings_with_instance_config(Path(temporary))
            manager = Settings_Manager(cfg, settings)
            selection = settings.get_setting("factorio_save_selection")
            assert selection
            manager.update_setting(42, selection, "fresh")
            instances.write_text('{"alpha": {"factorio_save_file": "Elsewhere.zip"}}')
            before = instances.read_bytes(), settings.pointer.read_bytes()
            with self.assertRaisesRegex(ValueError, "Instance settings changed"):
                manager.save(42)
            self.assertEqual((instances.read_bytes(), settings.pointer.read_bytes()), before)
            self.assertTrue(manager.has_pending_changes(42))
            instances.write_text('{"alpha": {"enabled": false}}')
            manager.save(42)
            self.assertFalse(json.loads(instances.read_text())["alpha"]["enabled"])

    def test_failed_factorio_world_selection_preserves_both_files_config_and_drafts(self) -> None:
        original_replace = Path.replace
        for fail_replacement in (False, True):
            with self.subTest(fail_replacement=fail_replacement), TemporaryDirectory() as temporary:
                settings, cfg, instances = _factorio_settings_with_instance_config(Path(temporary))
                manager = Settings_Manager(cfg, settings)
                for key, value in {
                    "name": "Changed server", "factorio_save_selection": "Create Fresh World",
                    "factorio_fresh_save_file": "Orbit",
                }.items():
                    setting = settings.get_setting(key)
                    assert setting is not None
                    manager.update_setting(42, setting, value)
                if not fail_replacement:
                    instances.write_text("{}")
                original_server, original_instances = settings.pointer.read_bytes(), instances.read_bytes()

                def replace(source: Path, target: Path) -> Path:
                    if fail_replacement and target == instances:
                        raise OSError("write failed")
                    return original_replace(source, target)

                with patch.object(Path, "replace", new=replace), self.assertRaises(
                    OSError if fail_replacement else ValueError,
                ):
                    manager.save(42)

                self.assertEqual(settings.pointer.read_bytes(), original_server)
                self.assertEqual(instances.read_bytes(), original_instances)
                self.assertIsNone(cfg.factorio_save_file)
                self.assertFalse(cfg.factorio_create_fresh_world)
                self.assertEqual(cfg.factorio_fresh_save_file, "New World.zip")
                self.assertEqual(manager.pending_change_count(42), 3)


class UndeadLegacySettingTests(unittest.TestCase):
    @staticmethod
    def _settings(root: Path, **properties: str) -> SevenDays_Settings:
        pointer, _ = _write_sevendays_xml_files(
            root,
            server_properties={
                "GameWorld": "Navezgane",
                "GameName": "Review",
                **properties,
            },
        )
        manifest = root / UNDEAD_LEGACY_MANIFEST
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text(
            UndeadLegacyInstallation(
                version=UNDEAD_LEGACY_RELEASE.version,
                game_version=UNDEAD_LEGACY_RELEASE.game_version,
                core_sha256=UNDEAD_LEGACY_RELEASE.core_sha256,
                mod_names=("UndeadLegacy",),
            ).model_dump_json()
        )
        return SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))

    def test_all_sevendays_numeric_editors_have_sliders_with_profile_specific_stops(self) -> None:
        for version, ul in (("1.4", False), ("2.6", False), ("3.5", False), ("2.6", True)):
            with self.subTest(version=version, ul=ul), TemporaryDirectory() as temp:
                root = Path(temp)
                if ul:
                    settings = self._settings(root)
                else:
                    pointer, _ = _write_sevendays_xml_files(root, server_properties={})
                    settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main=version))
                sliders = {
                    item.key: item for item in settings.settings_page_options
                    if item.value_type is int and not item.strict_choice
                }
                for item in sliders.values():
                    self.assertTrue(item.spec.slider, item.key)
                    stops = [int(raw) for _, raw in item.choice_items()]
                    self.assertEqual(stops, sorted(set(stops)), item.key)
                    self.assertIn(item.default, stops, item.key)
                self.assertEqual(sliders["LandClaimOnlineDurabilityModifier"].parse_input("Infinite"), 0)
                self.assertEqual(sliders["MaxSpawnedZombies"].parse_input("513"), 513)
                if version != "3.5":
                    self.assertEqual(sliders["ZombieMove"].parse_input("Nightmare"), 4)
                    self.assertEqual(sliders["BloodMoonWarning"].parse_input("Disabled"), -1)
                    self.assertEqual(sliders["LootRespawnDays"].parse_input("Disabled"), -1)
                    self.assertEqual(sliders["BloodMoonFrequency"].parse_input("Disabled"), 0)
                    self.assertEqual(sliders["DayNightLength"].choice_items()[-1][1], "360" if ul else "120")
                    self.assertEqual(sliders["BlockDamageAI"].choice_label_for_value(33), None if ul else "33%")
                if ul:
                    self.assertEqual(sliders["TraderMissionCooldown"].choice_items()[-1][1], "365")
                    self.assertEqual(sliders["DawnTime"].choice_items()[0][1], "4")
                    self.assertEqual(sliders["DawnTime"].parse_input("1"), 1)
                    self.assertEqual(sliders["DawnTime"].parse_input("1 h"), 1)
                    with self.assertRaises(ValueError):
                        sliders["DawnTime"].parse_input("1 days")

    def test_ul_slider_contract_defaults_and_custom_values_round_trip_without_units(self) -> None:
        overrides = (
            ("WanderingHordeFrequency", "17", 17),
            ("WanderingHordeRange", "9", 9),
            ("WanderingHordeEnemyCount", "13", 13),
            ("WanderingHordeEnemyRange", "11", 11),
            ("POITierLootScale", "63", 63),
            ("DawnTime", "6 h", 6),
            ("DuskTime", "24 h", 24),
            ("AmbientLightLevel", "37", 37),
            ("ActionSkillXPMultiplier", "137", 137),
            ("AIZombieRageChance", "75%", 75),
            ("AIGroupDamageBoost", "137", 137),
        )
        with TemporaryDirectory() as temp:
            root = Path(temp)
            settings = self._settings(root)
            manager = _sevendays_settings_manager(settings)
            users = root / "users.json"
            users.write_text('{"admin": [42]}', encoding="utf-8")
            acl = Access_Control(users)
            snapshot = manager.snapshot(42)
            for key, text, _ in overrides:
                with self.subTest(key=key):
                    setting = settings.get_setting(key)
                    assert setting is not None
                    entry = NodeAppOperationsService._setting_entry(
                        setting, acl=acl, actor_user_id=42, settings_manager=manager, snapshot=snapshot,
                    )
                    self.assertTrue(entry.uses_slider)
                    self.assertTrue(entry.allows_text_input)
                    self.assertIsNotNone(entry.slider_index_for(entry.current_input_value))
                    self.assertEqual(NodeSettingEntry.from_mapping(entry.to_mapping()), entry)
                    manager.update_setting(42, setting, text)
            manager.save(42)
            manager.load()
            persisted = _read_sevendays_properties(settings.pointer)
            for key, _, expected in overrides:
                self.assertEqual(persisted[key], str(expected))
                setting = settings.get_setting(key)
                assert setting is not None
                self.assertEqual(setting.serialise_value(), str(expected))

    def test_ul_gameplay_settings_survive_build_and_main_only_version_reports(self) -> None:
        properties = {
            "BiomeProgression": "false",
            "GameDifficulty": "4",
            "DayNightLength": "90",
            "XPMultiplier": "150",
            "AirDropMarker": "false",
            "ServerWebsiteURL": "",
            "QuestProgressionDailyLimit": "-1",
            "DuskTime": "24",
            "WorldGenSize": "14336",
            "EnemySpawnMode": "false",
            "BloodMoonEnemyCount": "32",
            "MaxChunkAge": "37",
            "PersistentPlayerProfiles": "true",
        }
        with TemporaryDirectory() as temp:
            pointer = self._settings(Path(temp), **properties).pointer
            version = AppVersion(main="2.6", build=14)
            settings = SevenDays_Settings(pointer, version_getter=lambda: version)
            settings.save()
            version = AppVersion(main="2.6")
            settings.save()

            persisted = {node.get("name"): node.get("value") for node in ET.parse(pointer).getroot()}
            for key, value in properties.items():
                self.assertEqual(persisted[key], value, key)

    def test_ul_built_version_loads_and_repairs_blank_gameplay_preferences(self) -> None:
        with TemporaryDirectory() as temp:
            pointer = self._settings(Path(temp), BiomeProgression="", GameDifficulty="").pointer
            settings = SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6", build=14))
            biome_progression = settings.get_setting("BiomeProgression")
            difficulty = settings.get_setting("GameDifficulty")
            self.assertIsNotNone(biome_progression)
            self.assertIsNotNone(difficulty)
            assert biome_progression is not None and difficulty is not None
            self.assertIs(biome_progression.value, True)
            self.assertEqual(difficulty.value, 1)

            settings.save()

            persisted = {node.get("name"): node.get("value") for node in ET.parse(pointer).getroot()}
            self.assertEqual(persisted["BiomeProgression"], "true")
            self.assertEqual(persisted["GameDifficulty"], "1")

    def test_ul_source_is_only_available_for_managed_overhaul_instances(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            settings = self._settings(root)
            options = settings.settings_page_options
            legacy = [item for item in options if item.source_label == UNDEAD_LEGACY_SOURCE]
            self.assertEqual(len(legacy), 18)
            self.assertEqual([group for group, _ in groupby(item.group for item in options)], list(SevenDaysSettingGroup))
            self.assertEqual({item.type_name for item in legacy}, {"int", "bool"})
            (root / UNDEAD_LEGACY_MANIFEST).unlink()
            vanilla = SevenDays_Settings(settings.pointer, version_getter=lambda: AppVersion(main="2.6"))
            self.assertIsNone(vanilla.get_setting("ActionSkillXPMultiplier"))

    def test_save_inserts_ul_preferences_and_preserves_existing_configuration(
        self,
    ) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp), CustomPreference="untouched", OverrideBrightness="-1")
            manager = _sevendays_settings_manager(settings)
            manager.config.version = AppVersion(main="2.6")
            for key, value in (
                ("ActionSkillXPMultiplier", "125"),
                ("AIHeatMapScoutsEnabled", "false"),
                ("OverrideBrightness", "-1"),
                ("EnemySpawnMode", "false"),
                ("BloodMoonEnemyCount", "32"),
                ("MaxChunkAge", "37"),
                ("PersistentPlayerProfiles", "true"),
            ):
                setting = settings.get_setting(key)
                assert setting is not None, key
                manager.update_setting(42, setting, value)
            manager.save(42)
            persisted = {node.get("name"): node.get("value") for node in ET.parse(settings.pointer).getroot()}
            self.assertEqual(persisted["ActionSkillXPMultiplier"], "125")
            self.assertEqual(persisted["AIHeatMapScoutsEnabled"], "false")
            self.assertEqual(persisted["OverrideBrightness"], "-1")
            self.assertEqual(persisted["EnemySpawnMode"], "false")
            self.assertEqual(persisted["BloodMoonEnemyCount"], "32")
            self.assertEqual(persisted["MaxChunkAge"], "37")
            self.assertEqual(persisted["PersistentPlayerProfiles"], "true")
            self.assertEqual(persisted["CustomPreference"], "untouched")
            manager.load()
            setting = settings.get_setting("ActionSkillXPMultiplier")
            assert setting is not None
            self.assertEqual(setting.value, 125)

    def test_ul_settings_save_larger_world_sizes_and_midnight_dusk(self) -> None:
        with TemporaryDirectory() as temporary:
            settings = self._settings(Path(temporary))
            manager = _sevendays_settings_manager(settings)
            world_size = settings.get_setting("WorldGenSize")
            dusk = settings.get_setting("DuskTime")
            world = settings.get_setting("GameWorld")
            assert world_size is not None and dusk is not None and world is not None
            with self.assertRaisesRegex(ValueError, "Generate Fresh Random World"):
                manager.update_setting(42, world_size, "11264")
            manager.update_setting(42, world, "new-rwg")
            manager.update_setting(42, dusk, "24")

            for value in ("11264", "12288", "13312", "14336", "15360"):
                with self.subTest(value=value):
                    manager.update_setting(42, world_size, value)
                    manager.save(42)
                    persisted = _read_sevendays_properties(settings.pointer)
                    self.assertEqual(persisted[world_size.key], value)
                    self.assertEqual(persisted[dusk.key], "24")
                    manager.load()
                    self.assertEqual(world_size.value, int(value))
                    self.assertEqual(dusk.value, 24)

    def test_wandering_horde_limit_is_checked_before_accepting_a_draft(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            manager = _sevendays_settings_manager(settings)
            count = settings.get_setting("WanderingHordeEnemyCount")
            random_range = settings.get_setting("WanderingHordeEnemyRange")
            assert count is not None and random_range is not None
            manager.update_setting(42, count, "54")
            with self.assertRaisesRegex(ValueError, "must not exceed 64"):
                manager.update_setting(42, random_range, "11")
            self.assertFalse(manager.has_pending_value(42, random_range))
            manager.update_setting(42, random_range, "10")
            manager.save(42)
            self.assertEqual(count.value, 54)

    def test_batch_checks_the_final_horde_in_both_orders_and_preserves_rejected_drafts(self) -> None:
        for reverse in (False, True):
            with self.subTest(reverse=reverse), TemporaryDirectory() as temp:
                settings = self._settings(Path(temp), WanderingHordeEnemyCount="50", WanderingHordeEnemyRange="10")
                manager = _sevendays_settings_manager(settings)
                count = settings.get_setting("WanderingHordeEnemyCount")
                spread = settings.get_setting("WanderingHordeEnemyRange")
                assert count is not None and spread is not None
                manager.update_setting(42, spread, "9")
                before = settings.pointer.read_bytes()
                with self.assertRaisesRegex(ValueError, "must not exceed 64"):
                    manager.save(42, edits=[(count, "60"), (spread, "5")])
                self.assertEqual(settings.pointer.read_bytes(), before)
                self.assertEqual((count.value, spread.value), (50, 10))
                self.assertEqual(manager.value_for(spread, 42), 9)
                self.assertFalse(count.recent_inputs_for(42))
                edits = [(count, "60"), (spread, "4")]
                manager.save(42, edits=edits[::-1] if reverse else edits)
                manager.load()
                self.assertEqual((count.value, spread.value), (60, 4))

    def test_batch_world_and_trader_edits_use_the_final_selection(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            manager = _sevendays_settings_manager(settings)
            world = settings.get_setting("GameWorld")
            name = settings.get_setting("GameName")
            jen = settings.get_setting("TraderJenBiome")
            bob = settings.get_setting("TraderBobBiome")
            assert world is not None and name is not None and jen is not None and bob is not None
            selection = world.require_value()
            assert isinstance(selection, str)
            with self.assertRaisesRegex(ValueError, "fresh-world"):
                manager.save(42, edits=[(name, "Ignored"), (world, selection)])
            with self.assertRaisesRegex(ValueError, "each biome exactly once"):
                manager.save(42, edits=[(jen, "desert"), (bob, "desert")])
            self.assertFalse(manager.has_pending_changes(42))
            manager.save(42, edits=[(name, "NewSave"), (world, "new-rwg"), (jen, "desert")])
            self.assertEqual((jen.value, bob.value), ("desert", "burntforest"))
            self.assertEqual(_read_sevendays_properties(settings.pointer)["GameName"], "NewSave")

    def test_unchanged_ul_defaults_are_not_written_to_the_server_config(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            settings.save()
            stored_keys = {node.get("name") for node in ET.parse(settings.pointer).getroot()}
            ul_keys = {setting.key for setting in settings.options if setting.source_label == UNDEAD_LEGACY_SOURCE}
            self.assertFalse(stored_keys & ul_keys)

    def test_ul_horde_size_and_cooldown_overrides_are_saved_against_native_defaults(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            manager = _sevendays_settings_manager(settings)
            for key, native_default, override in (
                ("WanderingHordeEnemyCount", 5, 10),
                ("TraderMissionCooldown", 30, 20),
            ):
                setting = settings.get_setting(key)
                assert setting is not None
                self.assertEqual(setting.value, native_default)
                manager.update_setting(42, setting, str(override))

            manager.save(42)
            persisted = _read_sevendays_properties(settings.pointer)
            self.assertEqual(persisted["WanderingHordeEnemyCount"], "10")
            self.assertEqual(persisted["TraderMissionCooldown"], "20")
            manager.load()
            for key in ("WanderingHordeEnemyCount", "TraderMissionCooldown"):
                setting = settings.get_setting(key)
                assert setting is not None
                self.assertEqual(setting.serialise_value(), persisted[key])

    def test_conflicting_user_drafts_do_not_change_saved_values_after_a_failed_save(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            manager = _sevendays_settings_manager(settings)
            count = settings.get_setting("WanderingHordeEnemyCount")
            random_range = settings.get_setting("WanderingHordeEnemyRange")
            assert count is not None and random_range is not None
            manager.update_setting(42, count, "54")
            manager.update_setting(43, random_range, "54")
            manager.save(42)
            saved = settings.pointer.read_bytes()
            with self.assertRaisesRegex(ValueError, "must not exceed 64"):
                manager.save(43)
            self.assertEqual((count.value, random_range.value), (54, 10))
            self.assertEqual(settings.pointer.read_bytes(), saved)
            self.assertTrue(manager.has_pending_value(43, random_range))
            manager.update_setting(43, random_range, "8")
            manager.save(43)
            self.assertEqual((count.value, random_range.value), (54, 8))

    def test_ul_bounds_and_integer_preferences_reject_invalid_values(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp))
            for key, value in (
                ("RecipeFilter", "3"),
                ("DawnTime", "24"),
                ("DuskTime", "25"),
                ("POITierLootScale", "101"),
                ("WanderingHordeFrequency", "0"),
                ("OverrideBrightness", "1.5"),
                ("OverrideBrightness", "-2"),
            ):
                with self.subTest(key=key, value=value):
                    setting = settings.get_setting(key)
                    assert setting is not None
                    with self.assertRaises((ValueError, IndexError)):
                        setting.spec.parse_input(value)

    def test_reload_restores_default_when_a_ul_property_is_removed(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp), ActionSkillXPMultiplier="150")
            setting = settings.get_setting("ActionSkillXPMultiplier")
            assert setting is not None
            self.assertEqual(setting.value, 150)
            tree = ET.parse(settings.pointer)
            for node in tuple(tree.getroot()):
                if node.get("name") == "ActionSkillXPMultiplier":
                    tree.getroot().remove(node)
            tree.write(settings.pointer)
            settings.load()
            self.assertEqual(setting.value, 100)

    def test_duplicate_ul_properties_fail_with_a_clear_error(self) -> None:
        with TemporaryDirectory() as temp:
            settings = self._settings(Path(temp), ActionSkillXPMultiplier="150")
            tree = ET.parse(settings.pointer)
            ET.SubElement(tree.getroot(), "property", {"name": "ActionSkillXPMultiplier", "value": "100"})
            tree.write(settings.pointer)
            original = settings.pointer.read_bytes()
            for operation in (settings.load, settings.save):
                with self.subTest(operation=operation.__name__):
                    with self.assertRaisesRegex(ValueError, "Duplicate Undead Legacy setting.*ActionSkillXPMultiplier"):
                        operation()
                    self.assertEqual(settings.pointer.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
