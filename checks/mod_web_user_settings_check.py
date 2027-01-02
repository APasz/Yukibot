from __future__ import annotations

import json
import multiprocessing
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Barrier as ProcessBarrier
import unittest
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import authority_service
import config
from discord_time import RoundingUnit, TimestampStyle
from unit_definitions import UnitCategory
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    ModWebAppearanceSettings,
    ModWebChatSettings,
    ModWebColorScheme,
    ModWebTimestampSettings,
    ModWebUserPlateAction,
    ModWebUserPlateSettings,
    ModWebUserSettings,
    UnitCategorySettings,
    UnitConverterSettings,
    UserSettingsConflictError,
    user_settings_revision,
)
from user_settings_store import ModWebUserSettingsStore


@pytest.mark.parametrize("pins", [("AU", "au"), ("ZZ",), ("BE",)])
def test_drink_pins_require_distinct_convertible_units(pins: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        ModWebUserSettings(pinned_drink_units=pins)


class ModWebUserSettingsStoreTests(unittest.TestCase):
    def test_settings_round_trip_by_discord_user_id(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_settings.json"
            store = ModWebUserSettingsStore(path)
            settings = ModWebUserSettings(
                appearance=ModWebAppearanceSettings(
                    color_scheme=ModWebColorScheme.DARK,
                    tooltip_above_on_touch_device=False,
                    primary_color_hex="#22c55e",
                    positive_color_hex="#16a34a",
                    warning_color_hex="#facc15",
                    negative_color_hex="#ef4444",
                    info_color_hex="#0ea5e9",
                ),
                web_chat=ModWebChatSettings(use_24_hour_time=False),
                user_plate=ModWebUserPlateSettings(
                    visible_actions=(
                        ModWebUserPlateAction.SETTINGS,
                        ModWebUserPlateAction.CURRENCY,
                        ModWebUserPlateAction.INSTALL_APP,
                        ModWebUserPlateAction.NETWORK_DIAGNOSTICS,
                        ModWebUserPlateAction.ABOUT,
                    ),
                    icon_only=True,
                    avatar_action=ModWebUserPlateAction.UNIT_CONVERTER,
                ),
                timestamp=ModWebTimestampSettings(
                    timezone_name="Australia/Melbourne",
                    style=TimestampStyle.FULL_DATE_TIME,
                    starred=(TimestampStyle.RELATIVE, TimestampStyle.LONG_TIME),
                    rounding_unit=RoundingUnit.MINUTE,
                ),
                country=config.Country.AUSTRALIA,
                pinned_currencies=(config.Currency.JPY, config.Currency.USD),
                pinned_drink_units=("FI", "CH"),
                unit_converter=UnitConverterSettings(
                    significant_figures=12,
                    categories=(UnitCategorySettings(category=UnitCategory.LENGTH, source="ft", pinned=("mi", "km")),),
                ),
            )

            with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
                self.assertEqual(store.get(user_id=42), ModWebUserSettings())
                self.assertTrue(store.set(user_id=42, settings=settings))
                self.assertFalse(store.set(user_id=42, settings=settings))
                with patch("user_settings_store.ModWebUserSettings", wraps=ModWebUserSettings) as settings_model:
                    self.assertIs(store.get(user_id=42), settings)
                    settings_model.assert_not_called()
                restored = ModWebUserSettingsStore(path).get(user_id=42)

            payload = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(restored, settings)
        self.assertEqual(payload["version"], 2)
        self.assertEqual(payload["users"]["42"]["appearance"]["primary_color_hex"], "#22C55E")
        self.assertEqual(payload["users"]["42"]["appearance"]["positive_color_hex"], "#16A34A")
        self.assertEqual(payload["users"]["42"]["appearance"]["warning_color_hex"], "#FACC15")
        self.assertEqual(payload["users"]["42"]["appearance"]["negative_color_hex"], "#EF4444")
        self.assertEqual(payload["users"]["42"]["appearance"]["info_color_hex"], "#0EA5E9")
        self.assertFalse(payload["users"]["42"]["appearance"]["tooltip_above_on_touch_device"])
        self.assertEqual(
            payload["users"]["42"]["user_plate"],
            {
                "visible_actions": ["settings", "currency", "install_app", "network_diagnostics", "about"],
                "icon_only": True,
                "avatar_action": "unit_converter",
            },
        )
        self.assertEqual(
            payload["users"]["42"]["timestamp"],
            {
                "timezone_name": "Australia/Melbourne",
                "style": "F",
                "starred": ["R", "T"],
                "rounding_unit": "MI",
            },
        )
        self.assertEqual(payload["users"]["42"]["country"], "AU")

    def test_store_rejects_invalid_user_ids_and_payloads(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_settings.json"
            path.write_text('{"version": 1, "users": {"0": {}}}', encoding="utf-8")
            store = ModWebUserSettingsStore(path)

            with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    store.get(user_id=0)
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    store.get(user_id=42)

    def test_appearance_settings_reject_invalid_primary_colour(self) -> None:
        with self.assertRaisesRegex(ValueError, "six-digit"):
            ModWebAppearanceSettings(warning_color_hex="#1234")

    def test_legacy_appearance_settings_enable_touch_tooltip_placement(self) -> None:
        settings = ModWebAppearanceSettings.model_validate({"primary_color_hex": "#22c55e"})

        self.assertTrue(settings.tooltip_above_on_touch_device)

    def test_user_plate_settings_default_to_the_settings_button(self) -> None:
        settings = ModWebUserSettings.model_validate({})

        self.assertEqual(settings.user_plate.visible_actions, (ModWebUserPlateAction.SETTINGS,))
        self.assertIs(settings.user_plate.avatar_action, ModWebUserPlateAction.ALIASES)
        self.assertFalse(settings.user_plate.icon_only)
        self.assertFalse(ModWebUserPlateSettings.model_validate({"visible_actions": ["about"]}).icon_only)
        with self.assertRaisesRegex(ValueError, "duplicates"):
            ModWebUserPlateSettings(
                visible_actions=(
                    ModWebUserPlateAction.SETTINGS,
                    ModWebUserPlateAction.SETTINGS,
                )
            )

    def test_unit_preferences_preserve_pin_order_and_ignore_category_order(self) -> None:
        self.assertEqual(ModWebUserSettings.model_validate({}).unit_converter, UnitConverterSettings())
        length = UnitCategorySettings(category=UnitCategory.LENGTH, pinned=("mi", "km"))
        mass = UnitCategorySettings(category=UnitCategory.MASS, source="lb")

        def revision(*categories: UnitCategorySettings) -> str:
            settings = ModWebUserSettings(unit_converter=UnitConverterSettings(categories=categories))
            return user_settings_revision(42, settings)

        self.assertEqual(revision(length, mass), revision(mass, length))
        reordered = UnitCategorySettings(category=length.category, pinned=length.pinned[::-1])
        self.assertNotEqual(revision(length, mass), revision(reordered, mass))

    def test_timestamp_settings_reject_invalid_preferences(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicates"):
            ModWebTimestampSettings.model_validate({"starred": ["t", "t"]})
        with self.assertRaisesRegex(ValueError, "starred"):
            ModWebTimestampSettings.model_validate({"starred": ["invalid"]})
        with self.assertRaisesRegex(ValueError, "timezone"):
            ModWebTimestampSettings(timezone_name="Not/A/Timezone")
        with self.assertRaisesRegex(ValueError, "style"):
            ModWebTimestampSettings.model_validate({"style": "not a Discord timestamp"})
        with self.assertRaisesRegex(ValueError, "rounding"):
            ModWebTimestampSettings.model_validate({"rounding_unit": "quarter"})

    def test_timestamp_stars_override_the_original_default_in_order(self) -> None:
        timestamp = ModWebTimestampSettings.model_validate({"style": "D"})
        self.assertEqual(timestamp.starred, ())
        self.assertEqual(timestamp.default_style, "D")
        starred = ModWebTimestampSettings.model_validate({**timestamp.model_dump(), "starred": ["R", "T"]})
        self.assertEqual(starred.style, "D")
        self.assertEqual(starred.default_style, "R")
        self.assertEqual(starred.model_dump(mode="json")["starred"], ["R", "T"])

    def test_timestamp_settings_normalise_timezone_aliases(self) -> None:
        self.assertEqual(ModWebTimestampSettings().timezone_name, "UTC")
        self.assertEqual(
            ModWebTimestampSettings.model_validate({"timezone_name": None}).timezone_name,
            "UTC",
        )
        self.assertEqual(
            ModWebTimestampSettings(timezone_name="Melbourne").timezone_name,
            "Australia/Melbourne",
        )
        self.assertEqual(ModWebTimestampSettings(timezone_name="+10").timezone_name, "UTC+10:00")

    def test_legacy_united_kingdom_country_code_is_migrated_to_iso(self) -> None:
        settings = ModWebUserSettings.model_validate({"country": "UK"})

        self.assertIs(settings.country, config.Country.UNITED_KINGDOM)
        self.assertEqual(settings.model_dump(mode="json")["country"], "GB")

    def test_remote_store_uses_atomic_single_user_mutation(self) -> None:
        settings = ModWebUserSettings(web_chat=ModWebChatSettings(use_24_hour_time=False))
        response_payload = {42: settings, 99: DEFAULT_USER_SETTINGS}
        store = ModWebUserSettingsStore()

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(authority_service, "load_remote_user_settings", return_value={}),
            patch.object(authority_service, "mutate_remote_user_settings", return_value=response_payload) as mutate,
        ):
            self.assertTrue(store.set(user_id=42, settings=settings))

        mutate.assert_called_once_with(user_id=42, settings=settings, expected_revision=None)
        self.assertEqual(store.get(user_id=99), ModWebUserSettings())


def test_stores_merge_other_users_and_check_revisions_against_persisted_state(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    first, second = ModWebUserSettingsStore(path), ModWebUserSettingsStore(path)
    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
        baseline = second.get(user_id=42)
        revision = user_settings_revision(42, baseline)
        assert not first.set(user_id=42, settings=baseline, expected_revision=revision)
        assert not path.exists()
        first.set(user_id=99, settings=ModWebUserSettings(country=config.Country.AUSTRALIA))
        first.set(user_id=42, settings=ModWebUserSettings(country=config.Country.JAPAN))
        with pytest.raises(UserSettingsConflictError):
            second.set(user_id=42, settings=baseline, expected_revision=revision)
        assert second.get(user_id=42, refresh=True).country is config.Country.JAPAN
        second.set(user_id=7, settings=ModWebUserSettings(country=config.Country.FRANCE))
        restored = ModWebUserSettingsStore(path)
        assert restored.get(user_id=99).country is config.Country.AUSTRALIA
        assert restored.get(user_id=42).country is config.Country.JAPAN


def test_local_refresh_skips_unchanged_files_and_detects_replacement_and_removal(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = ModWebUserSettingsStore(path)
    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
        path.write_text('{"version":2,"users":{"42":{"country":"AU"}}}')
        assert store.get(user_id=42).country is config.Country.AUSTRALIA
        with patch("user_settings_store.read_json_object", side_effect=AssertionError):
            assert store.get(user_id=42, refresh=True).country is config.Country.AUSTRALIA
        other = tmp_path / "new.json"
        other.write_text('{"version":2,"users":{"42":{"country":"JP"}}}')
        other.replace(path)
        assert store.get(user_id=42, refresh=True).country is config.Country.JAPAN
        path.unlink()
        assert store.get(user_id=42, refresh=True) == DEFAULT_USER_SETTINGS


def test_unvalidated_model_copies_cannot_corrupt_saved_settings(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = ModWebUserSettingsStore(path)
    bad_zone = DEFAULT_USER_SETTINGS.timestamp.model_copy(update={"timezone_name": "Unknown/City"})
    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
        with pytest.raises(ValueError, match="timezone"):
            store.set(user_id=42, settings=DEFAULT_USER_SETTINGS.model_copy(update={"timestamp": bad_zone}))
        assert not path.exists()


def test_only_one_concurrent_save_can_use_a_revision(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    revision = user_settings_revision(42, DEFAULT_USER_SETTINGS)
    start = Barrier(2)

    def save(country: config.Country) -> bool:
        store = ModWebUserSettingsStore(path)
        start.wait(timeout=5)
        try:
            store.set(user_id=42, settings=ModWebUserSettings(country=country), expected_revision=revision)
        except UserSettingsConflictError:
            return False
        return True

    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL), ThreadPoolExecutor() as pool:
        results = [pool.submit(save, country) for country in (config.Country.AUSTRALIA, config.Country.JAPAN)]
        assert sorted(result.result(timeout=5) for result in results) == [False, True]


def _save_settings_in_process(path: Path, country: config.Country, start: ProcessBarrier, result: Connection) -> None:
    config.DATA_AUTHORITY_MODE = config.DataAuthorityMode.LOCAL
    store = ModWebUserSettingsStore(path)
    revision = user_settings_revision(42, store.get(user_id=42))
    start.wait(timeout=10)
    try:
        store.set(user_id=42, settings=ModWebUserSettings(country=country), expected_revision=revision)
    except UserSettingsConflictError:
        result.send(False)
    else:
        result.send(True)
    finally:
        result.close()


def test_revision_checks_are_atomic_across_processes(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    path = tmp_path / "settings.json"
    start = context.Barrier(2)
    connections = [context.Pipe(duplex=False) for _ in range(2)]
    processes = [
        context.Process(target=_save_settings_in_process, args=(path, country, start, connection[1]))
        for country, connection in zip((config.Country.AUSTRALIA, config.Country.JAPAN), connections, strict=True)
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=15)
            assert process.exitcode == 0
        assert sorted(connection[0].recv() for connection in connections) == [False, True]
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        for reader, writer in connections:
            reader.close()
            writer.close()


def test_cached_reads_do_not_wait_for_a_slow_write(tmp_path: Path) -> None:
    store = ModWebUserSettingsStore(tmp_path / "settings.json")
    started, release = Event(), Event()
    original_save = store._save

    def slow_save(values: Mapping[int, ModWebUserSettings]) -> None:
        started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("Test did not release the settings writer")
        original_save(values)

    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL), ThreadPoolExecutor() as pool:
        previous = store.get(user_id=42)
        with patch.object(store, "_save", side_effect=slow_save):
            writer = pool.submit(store.set, user_id=42, settings=ModWebUserSettings(country=config.Country.AUSTRALIA))
            try:
                assert started.wait(timeout=5)
                reader = pool.submit(store.get, user_id=42)
                assert reader.result(timeout=1) is previous
            finally:
                release.set()
            assert writer.result(timeout=5)
        assert store.get(user_id=42).country is config.Country.AUSTRALIA


def test_remote_conflicts_invalidate_cached_settings_without_masking_the_conflict(tmp_path: Path) -> None:
    store = ModWebUserSettingsStore(tmp_path / "settings.json")
    latest = ModWebUserSettings(country=config.Country.JAPAN)
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(
            authority_service,
            "load_remote_user_settings",
            side_effect=[
                {},
                OSError("Authority unavailable"),
                {42: latest},
            ],
        ) as load,
        patch.object(authority_service, "mutate_remote_user_settings", side_effect=UserSettingsConflictError),
    ):
        assert store.get(user_id=42) == DEFAULT_USER_SETTINGS
        with pytest.raises(UserSettingsConflictError):
            store.set(
                user_id=42, settings=ModWebUserSettings(country=config.Country.AUSTRALIA),
                expected_revision=user_settings_revision(42, DEFAULT_USER_SETTINGS),
            )
        assert load.call_count == 1
        with pytest.raises(OSError, match="Authority unavailable"):
            store.get(user_id=42)
        assert store.get(user_id=42) == latest


def test_checked_remote_save_uses_its_revision_without_loading_a_stale_snapshot(tmp_path: Path) -> None:
    store = ModWebUserSettingsStore(tmp_path / "settings.json")
    requested = ModWebUserSettings(country=config.Country.AUSTRALIA, pinned_currencies=(config.Currency.JPY,))
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(authority_service, "load_remote_user_settings") as load,
        patch.object(authority_service, "mutate_remote_user_settings", return_value={42: requested}),
    ):
        assert store.set(user_id=42, settings=requested, expected_revision=user_settings_revision(42, DEFAULT_USER_SETTINGS))
        assert store.get(user_id=42) is requested
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
