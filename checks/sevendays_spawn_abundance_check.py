"""Outdoor scope, retained shares, advanced rules, and managed deployment."""

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from _json_data import MAX_SAFE_INTEGER
from _security import Access_Control
from apps._config import AppVersion, Mod_Config, ModType
from apps._setting_metadata import SETTING_ISSUES, SettingsConflictError, SettingValidationError
from apps._setting_models import SettingsEdit
from apps._settings import IntSettingSpec, Setting
from apps._spawn_models import SpawnPoolsField
from apps.sevendays import Mod_7D2D, SevenDays_Settings, spawn_abundance
from apps.sevendays.bag_timers import BAG_TIMER_CONFIG_PATH, BAG_TIMER_MOD, BagTimerKey, bag_timer_files
from apps.sevendays.installation import UndeadLegacyInstallation
from apps.sevendays.managed_mods import ManagedModDefinition
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup
from apps.sevendays.spawn_abundance import (
    SPAWN_ABUNDANCE_CONFIG_PATH,
    SPAWN_ABUNDANCE_MOD,
    SPAWN_ABUNDANCE_MOD_NAME,
    SPAWN_POOLS_KEY,
    with_workspace_settings,
    workspace_pools,
    SpawnAbundanceKey,
    SpawnBiome,
    SpawnPoolRule,
    load_spawn_abundance,
    spawn_abundance_files,
    sync_spawn_abundance_mod,
)
from checks.settings_helpers import _read_sevendays_properties, _sevendays_startup_app
from checks.sevendays_helpers import _manager, _settings, install_ul_fixture, outdoor_fixture
from node_api.app_operations import NodeAppOperationsService
from node_api.mod_service import NodeModService
from node_api.settings import NodeSettingEntry, NodeSettingList
from spawn_abundance.catalogue import Catalogue, read_catalogue
from spawn_abundance.generator import build_patches
from spawn_abundance.models import Replacement, Rule, SpawnConfig


@pytest.fixture
def ul_root(tmp_path: Path) -> Path:
    return install_ul_fixture(tmp_path)


def _config(
    *, abundance: dict[SpawnAbundanceKey, int] | None = None, pools: tuple[SpawnPoolRule, ...] = (),
) -> SpawnConfig:
    return with_workspace_settings(SpawnConfig(version=2), abundance or {}, pools)


def _mod_path(root: Path, name: str) -> Path:
    return root / "Mods" / SPAWN_ABUNDANCE_MOD_NAME / "Config" / name


def _weights(group: ET.Element) -> dict[str, Decimal]:
    return {
        name.strip(): Decimal(weight.strip())
        for line in (group.text or "").splitlines() if line.strip()
        for name, weight in (line.split(","),)
    }


def _setting(settings: SevenDays_Settings, key: SpawnAbundanceKey) -> Setting[int]:
    result = settings.get_setting(key)
    assert result is not None and isinstance(result.spec, IntSettingSpec)
    return cast(Setting[int], result)


def test_horde_range_keys_survive_transport_and_require_compatible_settings(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    listing = NodeSettingList.from_mapping(node.build_setting_list(app=app, actor_user_id=123).to_mapping())
    by_key = {item.key: item for item in listing.settings}
    assert {item.key: item.hints.random_extra_key for item in listing.settings if item.hints.random_extra_key} == {
        "WanderingHordeFrequency": "WanderingHordeRange", "WanderingHordeEnemyCount": "WanderingHordeEnemyRange",
    }
    base = by_key["WanderingHordeFrequency"]
    extra = by_key["WanderingHordeRange"]
    assert base.source_label == extra.source_label == "Undead Legacy"
    assert base.group_label == extra.group_label == "Hordes"
    assert by_key["ChuckAbundance"].source_label == "Spawn Abundance"
    with pytest.raises(ValidationError, match="string_pattern_mismatch"):
        replace(base, source_label=" ")
    masked = replace(
        extra, is_sensitive=True, value_is_hidden=True, uses_slider=False, default_input_value=None,
        default_text="", current_input_value="", value_text="REDACTED",
    )
    with pytest.raises(ValueError, match="Reset values"):
        replace(masked, default_input_value="1")
    for pair in (
        (base,), (base, replace(extra, input_unit="minutes")), (base, replace(extra, min_value="1")),
        (base, masked),
        (base, replace(extra, source_label="Other mod")),
        (base, replace(extra, group_label="Other group")),
        (base, extra, replace(base, key="duplicate")),
    ):
        with pytest.raises(ValueError, match="random range"):
            replace(listing, settings=pair, conditions=())
    rule = listing.conditions[0].model_copy(update={"targets": (extra.key,)})
    with pytest.raises(ValueError, match="both keys"):
        replace(listing, conditions=(rule,))
    replace(listing, conditions=(rule.model_copy(update={"targets": (extra.key, base.key)}),))


def test_outdoor_settings_contract_and_mixed_save(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    listing = node.build_setting_list(app=app, actor_user_id=123)
    decoded = NodeSettingList.from_mapping(listing.to_mapping())
    assert decoded.conditions == listing.conditions
    assert {rule.source for rule in decoded.conditions} == {"GameWorld"}
    assert {key for rule in decoded.conditions for key in rule.targets} == {"GameName", "WorldGenSeed", "WorldGenSize"}
    assert {item.swap_group for item in decoded.settings if item.key.startswith("Trader") and item.key.endswith("Biome")} == {"trader-biomes"}
    assert decoded.structured and decoded.structured.version == 1
    field, = decoded.structured.fields
    assert isinstance(field, SpawnPoolsField) and field.can_edit
    assert field.group_label == "Spawning" and field.source_label == "Spawn Abundance"
    assert {item.source_label for item in decoded.settings if item.group_label == field.group_label} == {
        None, "Undead Legacy", field.source_label,
    }
    assert field.shape.kind == "list" and field.shape.optional and not field.shape.ordered
    assert field.shape.items and field.shape.items.kind == "object"
    properties = field.shape.items.fields
    assert properties["biome"].choices == tuple(SpawnBiome)
    assert properties["replacement_group"].nullable and properties["replacement_group"].optional
    enemies = properties["enemies"]
    assert enemies.kind == "map" and enemies.min_length == 1 and enemies.items
    assert (enemies.items.kind, enemies.items.minimum, enemies.items.maximum) == ("int", "0", str(MAX_SAFE_INTEGER))
    pools = {(pool.biome, pool.group): pool for pool in field.pools}
    assert (SpawnBiome.DESERT, "ZombiesAll") in pools and (SpawnBiome.SNOW, "ZombiesAll") in pools
    assert pools[SpawnBiome.SNOW, "EnemyAnimalsSnow"].enemies == ("animalBear", "ulmAnimalScorpionFrostbite")
    assert not any(pool.group == "QuestZombies" for pool in field.pools)
    night = pools[SpawnBiome.SNOW, "ZombiesSnowNight"]
    assert night.family == SpawnAbundanceKey.CHUCK and "zombieMoe" not in night.family_enemies
    assert night.replacement == "ZombiesNight" and night.replacement in field.replacements
    override = SpawnPoolRule(
        biome=night.biome, group=night.group, replacement_group=night.replacement, enemies={"zombieChuckFeral": 100},
    )

    def save(change: dict[str, object], **values: str) -> NodeSettingList:
        edit = SettingsEdit.model_validate({
            "action": "save", "revision": listing.revision, "values": values,
            "structured": {"version": 1, "changes": {field.key: change}},
        })
        return asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))

    listing = save({"op": "set", "value": [override.model_dump(mode="json")]}, ChuckAbundance="25")
    assert listing.structured and listing.structured.fields[0].value == (override,)
    assert load_spawn_abundance(ul_root) == _config(abundance={SpawnAbundanceKey.CHUCK: 25}, pools=(override,))
    generated = ET.parse(_mod_path(ul_root, "entitygroups.xml")).findall("append/entitygroup")
    weights = _weights(next(group for group in generated if group.attrib["name"].endswith("Night")))
    assert weights["zombieChuckFeral"] == Decimal(".1") and weights["zombieChuck"] == Decimal(".25")
    listing = save({"op": "remove"})
    assert listing.structured and not listing.structured.fields[0].value
    assert load_spawn_abundance(ul_root) == _config(abundance={SpawnAbundanceKey.CHUCK: 25})


def test_new_pool_snapshot_cannot_overwrite_external_slider_edits(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    manager = app.settings
    assert manager and isinstance(manager.app, SevenDays_Settings)
    chuck = _setting(manager.app, SpawnAbundanceKey.CHUCK)
    manager.update_setting(123, chuck, "25")
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"abundance":{"ChuckAbundance":10}}')
    before = manager.app.pointer.read_bytes()
    edit = SettingsEdit(revision=manager.snapshot(123).revision, action="save", values={})
    with pytest.raises(HTTPException, match="changed on disk"):
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert manager.value_for(chuck, 123) == 25
    assert manager.app.pointer.read_bytes() == before
    assert load_spawn_abundance(ul_root).families["chuck"] == 10
    manager.load(123)
    assert manager.value_for(chuck, 123) == 10


def test_pool_save_preserves_changes_made_after_validation(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    manager = app.settings
    assert manager
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    changed = '{"pools":[{"biome":"snow","group":"ZombiesSnow","enemies":{"zombieChuck":80}}]}'
    edit = SettingsEdit.model_validate({
        "action": "save", "revision": manager.revision(123), "values": {"ChuckAbundance": "25"},
        "structured": {"version": 1, "changes": {SPAWN_POOLS_KEY: {"op": "remove"}}},
    })
    with (
        patch.object(manager.app, "check_files_current", side_effect=lambda: pointer.write_text(changed)),
        pytest.raises(HTTPException, match="pools changed") as conflict,
    ):
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert conflict.value.status_code == 409
    assert pointer.read_text() == changed and manager.snapshot(123).values["ChuckAbundance"] == 100


def test_outdoor_edits_require_access_current_xml_and_valid_rules(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    manager = app.settings
    assert manager
    listing = node.build_setting_list(app=app, actor_user_id=124)
    assert listing.structured and not listing.structured.fields[0].can_edit
    chuck = manager.app.get_setting(SpawnAbundanceKey.CHUCK)
    assert chuck
    manager.update_setting(123, chuck, "50")
    revision = manager.revision(123)
    original = (ul_root / "serverconfig.xml").read_bytes()

    def submit(rules: object, actor: int = 123) -> None:
        edit = SettingsEdit.model_validate({
            "action": "save", "revision": revision if actor == 123 else listing.revision,
            "values": {"ChuckAbundance": "25"} if actor == 123 else {},
            "structured": {"version": 1, "changes": {SPAWN_POOLS_KEY: {"op": "set", "value": rules}}},
        })
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=actor, edit=edit))

    valid = {"biome": "snow", "group": "ZombiesSnow", "enemies": {"zombieChuck": 0}}
    desert = {"biome": "desert", "group": "ZombiesDesert", "enemies": {"zombieRancher": 150}}
    scorpions = {
        "biome": "snow", "group": "EnemyAnimalsSnow", "replacement_group": "ulmScorpions",
        "enemies": {"ulmAnimalScorpionFrostbite": 0},
    }
    with pytest.raises(HTTPException) as incompatible:
        submit([valid, desert, scorpions])
    assert incompatible.value.status_code == 400
    issue, = SETTING_ISSUES.validate_python(incompatible.value.detail)
    assert issue.loc == ("structured", "changes", SPAWN_POOLS_KEY, "value", 2, "replacement_group")
    assert "snow/EnemyAnimalsSnow" in issue.msg and "ulmScorpions" in issue.msg
    assert manager.revision(123) == revision and (ul_root / "serverconfig.xml").read_bytes() == original
    with pytest.raises(HTTPException) as denied:
        submit([valid], actor=124)
    assert denied.value.status_code == 403
    for rules in (
        None, [valid, valid], [dict(valid, group="QuestZombies")], [dict(valid, replacement_group="Missing")],
        *([dict(valid, enemies=enemies)] for enemies in (
            {}, {"none": 10}, {"zombieRancher": 10}, {"zombieChuck": -1}, {"zombieChuck": True},
        )),
    ):
        with pytest.raises(HTTPException) as invalid:
            submit(rules)
        assert invalid.value.status_code == 400
        issue, = SETTING_ISSUES.validate_python(invalid.value.detail)
        assert issue.loc[:4] == ("structured", "changes", SPAWN_POOLS_KEY, "value")
        if rules is not None:
            assert issue.loc[4] == len(rules) - 1
        assert manager.revision(123) == revision and manager.value_for(chuck, 123) == 50
        assert chuck.value == 100 and (ul_root / "serverconfig.xml").read_bytes() == original
        assert not (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).exists()
    source = ul_root / "Data/Config/entitygroups.xml"
    source.write_text(source.read_text().replace("zombieMoe, .5", "zombieMoe, .6"))
    with pytest.raises(HTTPException) as stale:
        submit([valid])
    assert stale.value.status_code == 412


@pytest.mark.parametrize("percentage", [0, 1, 10, 50, 99])
@pytest.mark.parametrize("key,prefix,total", [
    (SpawnAbundanceKey.CHUCK, "zombieChuck", Decimal("1.4")),
    (SpawnAbundanceKey.RANCHER, "zombieRancher", Decimal("1.1")),
])
def test_exact_retained_shares_and_preserved_variant_ratios(
    ul_root: Path, percentage: int, key: SpawnAbundanceKey, prefix: str, total: Decimal,
) -> None:
    files = spawn_abundance_files(ul_root, _config(abundance={key: percentage}))
    groups = ET.fromstring(files[_mod_path(ul_root, "entitygroups.xml")]).findall("append/entitygroup")
    assert len(groups) == 2
    night = next(group for group in groups if group.attrib["name"].endswith("Night"))
    weights = _weights(night)
    assert float(sum(weights.values())) == pytest.approx(float(total + Decimal(".5")))
    family = {name: weight for name, weight in weights.items() if name.startswith(prefix) and weight > 0}
    assert float(sum(family.values())) == pytest.approx(float(total * percentage / 100))
    if percentage:
        assert family[prefix + "Feral"] / family[prefix] == Decimal(".1")
    else:
        assert not family
    assert next(iter(weights)) == prefix
    assert all(weight >= 0 for weight in weights.values())


def test_defaults_leave_stock_files_and_mods_untouched(ul_root: Path) -> None:
    assert spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 100})) == {}
    settings = _settings(ul_root)
    settings.save()
    sync_spawn_abundance_mod(ul_root)
    assert not (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).exists()
    assert not _mod_path(ul_root, "entitygroups.xml").exists()


def test_generated_patches_target_only_selected_biome_spawners(ul_root: Path) -> None:
    originals = {p: p.read_bytes() for base in (ul_root / "Data", ul_root / "Mods/UndeadLegacy") for p in base.rglob("*.xml")}
    files = spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 0}))
    patches = ET.fromstring(files[_mod_path(ul_root, "spawning.xml")])
    assert {patch.attrib["xpath"] for patch in patches} == {
        f"/spawning/biome[@name='snow']/spawn[@entitygroup='{group}']/@entitygroup"
        for group in ("ZombiesSnow", "ZombiesSnowNight")
    }
    for operation in patches:
        selector, attribute = operation.attrib["xpath"].rsplit("/@", 1)
        source = ET.parse(ul_root / "Data/Config/spawning.xml").getroot()
        matches = source.findall("." + selector.removeprefix("/spawning"))
        assert len(matches) == 1 and attribute == "entitygroup"
    assert {p: p.read_bytes() for p in originals} == originals


def test_sliders_save_reload_revert_and_default_independently(ul_root: Path) -> None:
    settings = _settings(ul_root)
    manager = _manager(settings)
    users = ul_root / "users.json"
    users.write_text('{"admin": [123]}')
    acl = Access_Control(users)
    snapshot = manager.snapshot(123)
    for key in SpawnAbundanceKey:
        setting = _setting(settings, key)
        entry = NodeAppOperationsService._setting_entry(
            cast(Setting[object], setting), acl=acl, actor_user_id=123, settings_manager=manager, snapshot=snapshot,
        )
        assert entry.uses_slider and entry.input_unit == "%"
        assert entry.current_input_value == "100%"
        assert [choice.raw_value for choice in entry.choices] == ["0", "10", "25", "50", "75", "100", "150", "200"]
        assert NodeSettingEntry.from_mapping(entry.to_mapping()) == entry
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "37")
    manager.load(123)
    assert _setting(settings, SpawnAbundanceKey.CHUCK).value == 100
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "37")
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.RANCHER), "0")
    assert not _mod_path(ul_root, "spawning.xml").exists()
    manager.save(123)
    assert load_spawn_abundance(ul_root).families == {"chuck": 37, "rancher": 0}
    assert not set(SpawnAbundanceKey).intersection(_read_sevendays_properties(settings.pointer))
    loaded = _settings(ul_root)
    assert _setting(loaded, SpawnAbundanceKey.CHUCK).value == 37
    assert _setting(loaded, SpawnAbundanceKey.RANCHER).value == 0
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "100")
    manager.save(123)
    assert load_spawn_abundance(ul_root).families == {"rancher": 0}
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.RANCHER), "100")
    manager.save(123)
    assert not load_spawn_abundance(ul_root).families
    assert not list(ET.parse(_mod_path(ul_root, "spawning.xml")).getroot())


def test_controls_support_ul_and_vanilla(ul_root: Path) -> None:
    controls = [setting for setting in _settings(ul_root).options if setting.source_label == SPAWN_ABUNDANCE_MOD.label]
    assert {setting.key for setting in controls} == set(SpawnAbundanceKey)
    assert all(setting.group is SevenDaysSettingGroup.SPAWNING for setting in controls)
    (ul_root / ".yukibot/undead-legacy.json").unlink()
    assert _settings(ul_root).structured_fields()[0].unavailable
    (ul_root / "Mods/UndeadLegacy").rename(ul_root / "UL-offline")
    vanilla = _settings(ul_root)
    assert {setting.key for setting in vanilla.options if setting.source_label == SPAWN_ABUNDANCE_MOD.label} == set(SpawnAbundanceKey)
    field, = vanilla.structured_fields()
    assert not field.unavailable
    assert next(pool for pool in field.pools if pool.group == "EnemyAnimalsSnow").enemies == ("animalBear",)


def test_malformed_external_pool_config_keeps_settings_readable_and_blocks_writes(ul_root: Path) -> None:
    node, app = outdoor_fixture(ul_root, 123)
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"bad": "private-data"}')
    listing = node.build_setting_list(app=app, actor_user_id=123)
    assert listing.structured and listing.revision
    field, = listing.structured.fields
    assert field.unavailable and not field.can_edit
    assert "private-data" not in field.unavailable
    edit = SettingsEdit(revision=listing.revision, action="save", values={"ChuckAbundance": "25"})
    with pytest.raises(HTTPException) as invalid:
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert invalid.value.status_code == 400 and "private-data" not in invalid.value.detail
    assert pointer.read_text() == '{"bad": "private-data"}'


def test_catalogue_cache_invalidates_and_keeps_saved_rules_readable(ul_root: Path) -> None:
    rule = SpawnPoolRule(biome=SpawnBiome.SNOW, group="ZombiesSnow", enemies={"zombieChuck": 0})
    settings = _settings(ul_root)
    with patch.object(spawn_abundance, "read_catalogue", wraps=read_catalogue) as parse:
        settings.save(pools=(rule,))
        first, = settings.structured_fields()
        assert settings.structured_fields() == (first,)
        sync_spawn_abundance_mod(ul_root)
        parse.assert_called_once()
        path = ul_root / "Data/Config/entitygroups.xml"
        path.write_text("<invalid/>")
        unavailable, = settings.structured_fields()
        assert parse.call_count == 2
        assert unavailable.unavailable and not unavailable.pools and unavailable.value == (rule,)
        assert unavailable.source_revision != first.source_revision


def test_launch_reloads_same_length_weight_edits(ul_root: Path) -> None:
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text('{"version":2,"entities":{"animalBear":200}}')
    sync_spawn_abundance_mod(ul_root)
    path = ul_root / "Mods/UndeadLegacy/Config/entitygroups.xml"
    source = path.read_text()
    path.write_text(source.replace("animalBear, 20", "animalBear, 30"))
    sync_spawn_abundance_mod(ul_root)
    group, = ET.parse(_mod_path(ul_root, "entitygroups.xml")).findall("append/entitygroup")
    assert _weights(group)["animalBear"] == 60


@pytest.mark.parametrize("value", ["-1", "1.5", "true"])
def test_invalid_slider_values_are_not_saved(ul_root: Path, value: str) -> None:
    settings = _settings(ul_root)
    manager = _manager(settings)
    with pytest.raises(ValueError):
        manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), value)
    assert not (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).exists()


@pytest.mark.parametrize("contents", [
    '[]', '{"unknown": 1}', '{"abundance":{"ChuckAbundance":true}}',
    '{"abundance":{"ChuckAbundance":"50"}}', '{"abundance":{"ChuckAbundance":101}}',
    '{"pools":[{"biome":"snow","group":"ZombiesSnow","enemies":{"zombieChuck":101}}]}',
    '{"abundance":{"UnknownEnemy":50}}', '{"pools":[{"biome":"snow","group":"bad\'xpath","enemies":{"zombieChuck":0}}]}',
])
def test_invalid_configuration_fails_explicitly(ul_root: Path, contents: str) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text(contents)
    with pytest.raises(ValidationError):
        load_spawn_abundance(ul_root)


def test_advanced_animal_rule_uses_ul_weights_and_preserves_other_animals(ul_root: Path) -> None:
    config = _config(pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="EnemyAnimalsSnow", replacement_group="none", enemies={"ulmAnimalScorpionFrostbite": 50},
    ),))
    files = spawn_abundance_files(ul_root, config)
    group = ET.fromstring(files[_mod_path(ul_root, "entitygroups.xml")]).find("append/entitygroup")
    assert group is not None
    assert _weights(group) == {"animalBear": Decimal(20), "ulmAnimalScorpionFrostbite": Decimal(15), "none": Decimal(65)}
    for pointer, contents in files.items():
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_bytes(contents)
    settings = _settings(ul_root)
    settings.save()
    assert load_spawn_abundance(ul_root) == config


def test_advanced_variant_override_takes_precedence_and_is_not_reintroduced(ul_root: Path) -> None:
    config = _config(abundance={SpawnAbundanceKey.CHUCK: 50}, pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnowNight", replacement_group="ZombiesNight",
        enemies={"zombieChuckFeral": 0, "zombieBoeFeral": 0},
    ),))
    with pytest.raises(ValueError, match="absent"):
        spawn_abundance_files(ul_root, config)
    config = _config(abundance={SpawnAbundanceKey.CHUCK: 50}, pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnowNight", replacement_group="ZombiesNight", enemies={"zombieChuckFeral": 0},
    ),))
    files = spawn_abundance_files(ul_root, config)
    groups = ET.fromstring(files[_mod_path(ul_root, "entitygroups.xml")]).findall("append/entitygroup")
    weights = _weights(next(group for group in groups if group.attrib["name"].endswith("Night")))
    assert weights["zombieChuck"] == Decimal(".5")
    assert weights["zombieChuckFeral"] == 0


def test_controlled_enemies_are_excluded_from_replacements(ul_root: Path) -> None:
    pointer = ul_root / "Data/Config/entitygroups.xml"
    tree = ET.parse(pointer)
    group = tree.getroot().find("entitygroup[@name='ZombiesSnow']")
    assert group is not None
    group.text = (group.text or "") + "zombieBoe, .2\n"
    tree.write(pointer)
    config = _config(pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnow", replacement_group="ZombiesAll",
        enemies={"zombieChuck": 0, "zombieBoe": 0},
    ),))
    files = spawn_abundance_files(ul_root, config)
    generated = ET.fromstring(files[_mod_path(ul_root, "entitygroups.xml")]).find("append/entitygroup")
    assert generated is not None
    weights = _weights(generated)
    assert weights["zombieChuck"] == weights["zombieBoe"] == 0
    assert float(sum(weights.values())) == pytest.approx(1.7)


@pytest.mark.parametrize("contents", [
    "zombieChuck, NaN", "zombieChuck, Infinity", "zombieChuck, -1", "zombieChuck, nonsense",
    "zombieChuck, .1, .2", "zombieChuck, 1_000", "zombieChuck, ١", "bad name, 1", '<e n="zombieChuck"/>',
])
def test_invalid_source_weights_and_unsupported_syntax_fail_loudly(ul_root: Path, contents: str) -> None:
    pointer = ul_root / "Data/Config/entitygroups.xml"
    tree = ET.parse(pointer)
    group = tree.getroot().find("entitygroup[@name='ZombiesSnow']")
    assert group is not None
    if contents.startswith("<"):
        group.text = None
        group.append(ET.fromstring(contents))
    else:
        group.text = contents
    tree.write(pointer)
    with pytest.raises(ValueError):
        spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 50}))


def test_empty_replacement_mix_is_rejected(ul_root: Path) -> None:
    config = _config(pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnow", replacement_group="ZombiesSnow",
        enemies={"zombieChuck": 0, "zombieMoe": 0},
    ),))
    with pytest.raises(ValueError, match="No eligible replacements"):
        spawn_abundance_files(ul_root, config)


def test_replacement_requires_a_donor_only_when_the_merged_rule_removes_weight(ul_root: Path) -> None:
    pin = SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnow", replacement_group="ZombiesSnow", enemies={"zombieMoe": 100},
    )
    spawn_abundance_files(ul_root, _config(pools=(pin,)))
    combined = _config(abundance={SpawnAbundanceKey.CHUCK: 0}, pools=(pin,))
    with pytest.raises(SettingValidationError) as invalid:
        spawn_abundance_files(ul_root, combined)
    assert invalid.value.issues[0].loc == ("structured", "changes", SPAWN_POOLS_KEY, "value", 0, "replacement_group")


def test_duplicate_rules_and_no_spawn_as_an_enemy_are_rejected() -> None:
    rule = SpawnPoolRule(biome=SpawnBiome.SNOW, group="ZombiesSnow", enemies={"zombieChuck": 0})
    with pytest.raises(ValidationError, match="Only one"):
        _config(pools=(rule, rule))
    with pytest.raises(ValidationError, match="not an enemy"):
        SpawnPoolRule(biome=SpawnBiome.SNOW, group="ZombiesSnow", enemies={"none": 0})


def test_configuration_size_limit_is_enforced_on_read_and_write(ul_root: Path) -> None:
    oversized = b" " * (SPAWN_ABUNDANCE_MOD.max_configuration_bytes + 1)
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_bytes(oversized)
    with pytest.raises(ValueError, match="size limit"):
        load_spawn_abundance(ul_root)
    with pytest.raises(ValueError, match="size limit"):
        SPAWN_ABUNDANCE_MOD.files(ul_root, configuration=oversized, patches={})


def test_indentation_cannot_invalidate_a_compact_configuration(ul_root: Path) -> None:
    config = SpawnConfig(version=2, custom_families={f"f{i}": ("animalBear",) for i in range(7_000)})
    compact = config.model_dump_json(exclude_defaults=True)
    assert len(compact) < SPAWN_ABUNDANCE_MOD.max_configuration_bytes < len(config.model_dump_json(indent=2))
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text(compact)
    sync_spawn_abundance_mod(ul_root)
    assert load_spawn_abundance(ul_root) == config


def test_explicit_default_rule_is_saved_for_future_slider_changes(ul_root: Path) -> None:
    rule = SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="ZombiesSnowNight", replacement_group="ZombiesNight",
        enemies={"zombieChuckFeral": 100},
    )
    files = spawn_abundance_files(ul_root, _config(pools=(rule,)))
    assert files
    for pointer, contents in files.items():
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_bytes(contents)
    assert workspace_pools(load_spawn_abundance(ul_root)) == (rule,)
    assert not list(ET.parse(_mod_path(ul_root, "entitygroups.xml")).getroot())
    assert not list(ET.parse(_mod_path(ul_root, "spawning.xml")).getroot())
    settings = _settings(ul_root)
    manager = _manager(settings)
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "0")
    manager.save(123)
    generated = ET.parse(_mod_path(ul_root, "entitygroups.xml")).getroot()
    night = next(group for group in generated.findall("append/entitygroup") if group.attrib["name"].endswith("Night"))
    assert _weights(night)["zombieChuckFeral"] == Decimal(".1")
    assert _weights(night)["zombieChuck"] == 0


def test_zeroing_all_animals_preserves_the_first_entry_for_native_classification(ul_root: Path) -> None:
    config = _config(pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group="EnemyAnimalsSnow", replacement_group="none", enemies={"animalBear": 0, "ulmAnimalScorpionFrostbite": 0},
    ),))
    files = spawn_abundance_files(ul_root, config)
    generated = ET.fromstring(files[_mod_path(ul_root, "entitygroups.xml")]).find("append/entitygroup")
    assert generated is not None
    weights = _weights(generated)
    assert next(iter(weights)) == "animalBear"
    assert weights == {"animalBear": Decimal(0), "ulmAnimalScorpionFrostbite": Decimal(0), "none": Decimal(100)}


@pytest.mark.parametrize("group,replacement,enemy", [
    ("MissingPool", "ZombiesNight", "zombieChuckFeral"),
    ("ZombiesSnowNight", "MissingPool", "zombieChuckFeral"),
    ("ZombiesSnowNight", "ZombiesNight", "MissingEnemy"),
])
def test_explicit_default_rules_validate_their_references(
    ul_root: Path, group: str, replacement: str, enemy: str,
) -> None:
    config = _config(pools=(SpawnPoolRule(
        biome=SpawnBiome.SNOW, group=group, replacement_group=replacement, enemies={enemy: 100},
    ),))
    with pytest.raises(ValueError):
        spawn_abundance_files(ul_root, config)


@pytest.mark.parametrize("contents", [
    "zombieChuck, 1e40\nzombieMoe, .5", "zombieChuck, 1e-10000\nzombieMoe, .5",
    "zombieChuck, 1e1000000\nzombieMoe, .5", "zombieChuck, 3e38\nzombieMoe, 3e38",
])
def test_weights_must_fit_the_game_float_format(ul_root: Path, contents: str) -> None:
    pointer = ul_root / "Data/Config/entitygroups.xml"
    tree = ET.parse(pointer)
    group = tree.getroot().find("entitygroup[@name='ZombiesSnow']")
    assert group is not None
    group.text = contents
    tree.write(pointer)
    with pytest.raises(ValueError, match="weight"):
        spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 50}))


def test_saved_abundance_survives_loading_before_version_discovery(ul_root: Path) -> None:
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text('{"abundance":{"ChuckAbundance":37}}')
    settings = SevenDays_Settings(ul_root / "serverconfig.xml", version_getter=lambda: None)
    assert settings.get_setting(SpawnAbundanceKey.CHUCK) is None
    settings.set_version_getter(lambda: AppVersion(main="2.6"))
    assert _setting(settings, SpawnAbundanceKey.CHUCK).value == 37


@pytest.mark.parametrize("failure", [
    "missing_group", "unsupported_patch", "missing_spawner", "unknown_entity", "wrong_release", "missing_biome",
    "unsupported_spawner",
])
def test_unsupported_sources_fail_before_deployment(ul_root: Path, failure: str) -> None:
    if failure == "missing_group":
        (ul_root / "Data/Config/entitygroups.xml").write_text("<entitygroups/>")
    elif failure == "unsupported_patch":
        (ul_root / "Mods/UndeadLegacy/Config/entitygroups.xml").write_text('<Subquake><remove xpath="//entitygroup"/></Subquake>')
    elif failure == "missing_spawner":
        (ul_root / "Mods/UndeadLegacy/Config/spawning.xml").write_text("<Subquake/>")
    elif failure == "unsupported_spawner":
        path = ul_root / "Mods/UndeadLegacy/Config/spawning.xml"
        path.write_text(path.read_text().replace("<spawn ", "<unknown ", 1))
    elif failure == "unknown_entity":
        (ul_root / "Data/Config/entityclasses.xml").write_text("<entity_classes/>")
    elif failure == "missing_biome":
        (ul_root / "Data/Config/spawning.xml").write_text("<spawning/>")
    else:
        pointer = ul_root / ".yukibot/undead-legacy.json"
        installation = UndeadLegacyInstallation.model_validate_json(pointer.read_bytes())
        pointer.write_text(installation.model_copy(update={"version": "9.9.9"}).model_dump_json())
    with pytest.raises(ValueError):
        spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 0}))
    assert not _mod_path(ul_root, "entitygroups.xml").exists()


def test_save_failure_rolls_back_settings_bag_timers_and_both_spawn_patches(ul_root: Path) -> None:
    settings = _settings(ul_root)
    manager = _manager(settings)
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "0")
    bag = settings.get_setting(BagTimerKey.PLAYER_BAG)
    assert bag is not None
    manager.update_setting(123, bag, "60")
    before = settings.pointer.read_bytes()
    replace = Path.replace

    def fail(source: Path, target: Path) -> Path:
        if target == _mod_path(ul_root, "spawning.xml"):
            raise OSError("simulated spawn write failure")
        return replace(source, target)

    with patch.object(Path, "replace", new=fail), pytest.raises(OSError, match="simulated"):
        manager.save(123)
    assert settings.pointer.read_bytes() == before
    assert not (ul_root / BAG_TIMER_CONFIG_PATH).exists()
    assert not (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).exists()
    assert not _mod_path(ul_root, "entitygroups.xml").exists()
    assert manager.has_pending_changes(123)
    manager.save(123)
    assert _mod_path(ul_root, "spawning.xml").exists()


@pytest.mark.parametrize("launch", [False, True])
@pytest.mark.parametrize("source", [SPAWN_ABUNDANCE_CONFIG_PATH, Path("Mods/UndeadLegacy/Config/spawning.xml")])
def test_generation_conflicts_preserve_concurrent_edits(ul_root: Path, launch: bool, source: Path) -> None:
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text('{"version":2,"families":{"chuck":25}}')
    settings = _settings(ul_root)
    original = settings.pointer.read_bytes()
    pointer = ul_root / source
    changed = pointer.read_bytes() + b"\n"

    def edit_during_generation(catalogue: Catalogue, configuration: SpawnConfig) -> dict[str, ET.Element]:
        pointer.write_bytes(changed)
        return build_patches(catalogue, configuration)

    with patch.object(spawn_abundance, "build_patches", side_effect=edit_during_generation), pytest.raises(SettingsConflictError):
        if launch:
            sync_spawn_abundance_mod(ul_root)
        else:
            settings.save()
    assert pointer.read_bytes() == changed
    assert settings.pointer.read_bytes() == original
    assert not _mod_path(ul_root, "spawning.xml").exists()


def test_launch_regenerates_files_and_skips_unchanged_writes(ul_root: Path) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"abundance":{"ChuckAbundance":10}}')
    sync_spawn_abundance_mod(ul_root)
    patch_path = _mod_path(ul_root, "entitygroups.xml")
    original = patch_path.read_bytes()
    patch_path.write_text("<configs/>")
    sync_spawn_abundance_mod(ul_root)
    assert patch_path.read_bytes() == original
    before = {p: p.stat().st_mtime_ns for p in (pointer, patch_path, _mod_path(ul_root, "spawning.xml"))}
    sync_spawn_abundance_mod(ul_root)
    assert {p: p.stat().st_mtime_ns for p in before} == before


def test_start_rejects_bad_spawn_configuration_before_launch(ul_root: Path) -> None:
    app = _sevendays_startup_app(ul_root, "2.6")
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text('{"abundance":{"ChuckAbundance":-1}}')
    app._prepare_startup_platform_config = AsyncMock()
    with pytest.raises(ValidationError):
        asyncio.run(app.start())
    assert not app._maintenance_lock.locked()


@pytest.mark.parametrize("filename", ["ModInfo.xml", "ModInfo.xml.disabled", "ModInfo.xml.client"])
def test_foreign_or_disabled_mods_are_not_overwritten(ul_root: Path, filename: str) -> None:
    folder = _mod_path(ul_root, "spawning.xml").parent.parent
    folder.mkdir(parents=True)
    pointer = folder / filename
    pointer.write_text('<xml><Name value="ForeignMod"/></xml>')
    with pytest.raises(ValueError):
        spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 0}))
    assert pointer.read_text() == '<xml><Name value="ForeignMod"/></xml>'


@pytest.mark.parametrize("relative", [SPAWN_ABUNDANCE_CONFIG_PATH, Path("Mods") / SPAWN_ABUNDANCE_MOD_NAME])
def test_managed_paths_reject_symlinks(ul_root: Path, relative: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    outside = tmp_path_factory.mktemp("unowned")
    pointer = ul_root / relative
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        spawn_abundance_files(ul_root, _config(abundance={SpawnAbundanceKey.CHUCK: 0}))
    assert not list(outside.iterdir())


def test_generated_mod_is_protected_and_excluded_from_client_packs(ul_root: Path) -> None:
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text('{"abundance":{"ChuckAbundance":0}}')
    sync_spawn_abundance_mod(ul_root)
    mod = Mod_7D2D(Mod_Config(name=SPAWN_ABUNDANCE_MOD_NAME, directory=ul_root / "Mods"))
    assert mod.mod_type is ModType.YUKIBOT and mod.is_protected
    assert not mod.client_pack_eligible
    assert NodeModService._mod_entry(mod).mod_type is ModType.YUKIBOT
    with pytest.raises(ValueError, match="managed in Settings"):
        mod.require_file_mutation()


@pytest.mark.parametrize("definition", [BAG_TIMER_MOD, SPAWN_ABUNDANCE_MOD])
def test_default_generation_rejects_dangling_configuration_links(
    ul_root: Path, definition: ManagedModDefinition,
) -> None:
    (ul_root / definition.configuration_path).symlink_to(ul_root / "missing-config.json")
    with pytest.raises(ValueError, match="symbolic link"):
        if definition is BAG_TIMER_MOD:
            bag_timer_files(ul_root, {})
        else:
            spawn_abundance_files(ul_root, _config())


@pytest.mark.parametrize("definition", [BAG_TIMER_MOD, SPAWN_ABUNDANCE_MOD])
@pytest.mark.parametrize("failure", ["metadata", "directory"])
def test_managed_mod_errors_are_actionable(
    ul_root: Path, definition: ManagedModDefinition, failure: str,
) -> None:
    folder = ul_root / definition.relative_directory
    if failure == "directory":
        folder.write_text("not a directory")
        message = "must be a directory"
    else:
        folder.mkdir(parents=True)
        (folder / "ModInfo.xml").write_text("<broken")
        message = "mod metadata"
    with pytest.raises(ValueError, match=message):
        definition.files(ul_root, configuration=b"{}", patches={})


def test_legacy_omitted_replacement_migrates_to_explicit_none(ul_root: Path) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"pools":[{"biome":"snow","group":"EnemyAnimalsSnow","enemies":{"animalBear":0}}]}')
    sync_spawn_abundance_mod(ul_root)
    migrated = SpawnConfig.model_validate_json(pointer.read_bytes())
    assert migrated.biomes[SpawnBiome.SNOW].groups["EnemyAnimalsSnow"].replacement == "none"
    group, = ET.parse(_mod_path(ul_root, "entitygroups.xml")).findall("append/entitygroup")
    assert _weights(group)["none"] == 70
    assert workspace_pools(migrated)[0].replacement_group == "none"


def test_advanced_rules_survive_settings_saves_and_regeneration(ul_root: Path) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text("""{
        "version": 2,
        "custom_families": {"wildlife": ["animalBear"]},
        "families": {"chuck": {"percent": 10, "replacement": "standard"}, "wildlife": 50},
        "biomes": {"snow": {"spawners": {"night": {"entities": {"zombieChuckFeral": 100}}}}}
    }""")
    settings = _settings(ul_root)
    assert settings.structured_fields()[0].unavailable
    before = load_spawn_abundance(ul_root)
    manager = _manager(settings)
    manager.update_setting(123, _setting(settings, SpawnAbundanceKey.CHUCK), "250")
    manager.save(123)
    current = load_spawn_abundance(ul_root)
    assert current.biomes == before.biomes and current.custom_families == before.custom_families
    assert current.families == {"chuck": Rule(percent=250, replacement=Replacement.STANDARD), "wildlife": 50}
    generated = ET.parse(_mod_path(ul_root, "entitygroups.xml")).findall("append/entitygroup")
    weights = _weights(next(group for group in generated if group.attrib["name"].endswith("Night")))
    assert weights["zombieChuck"] == Decimal("2.5") and weights["zombieChuckFeral"] == Decimal(".1")
    assert spawn_abundance_files(ul_root, current) == {}
    with pytest.raises(ValueError, match="Advanced outdoor rules"):
        settings.save(pools=())
    assert load_spawn_abundance(ul_root) == current


def test_reset_removes_only_the_edited_family_percentage() -> None:
    config = SpawnConfig(version=2, families={"chuck": Rule(replacement=Replacement.NONE), "rancher": 100})
    changed = with_workspace_settings(config, {SpawnAbundanceKey.CHUCK: 50}, None)
    assert with_workspace_settings(changed, {}, None) == config
    plain = SpawnConfig(version=2, families={"chuck": Rule(percent=50)})
    assert with_workspace_settings(plain, {}, None) == SpawnConfig(version=2)


def test_large_weights_survive_saves_without_rounding_in_the_editor(ul_root: Path) -> None:
    percent = MAX_SAFE_INTEGER + 2
    rule = {"biome": "snow", "group": "ZombiesSnow", "enemies": {"zombieChuck": percent}}
    with pytest.raises(ValidationError):
        SpawnPoolRule.model_validate(rule)
    config = SpawnConfig.model_validate({
        "version": 2, "biomes": {"snow": {"groups": {"ZombiesSnow": {"entities": rule["enemies"]}}}},
    })
    (ul_root / SPAWN_ABUNDANCE_CONFIG_PATH).write_text(config.model_dump_json())
    settings = _settings(ul_root)
    assert settings.structured_fields()[0].unavailable
    settings.save()
    assert load_spawn_abundance(ul_root) == config


def test_v2_no_implicit_no_spawn_for_animal_reductions(ul_root: Path) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"version":2,"families":{"scorpions":50}}')
    sync_spawn_abundance_mod(ul_root)
    group, = ET.parse(_mod_path(ul_root, "entitygroups.xml")).findall("append/entitygroup")
    assert _weights(group) == {"animalBear": 35, "ulmAnimalScorpionFrostbite": 15, "none": 50}


def test_duplicate_configuration_keys_cannot_overwrite_rules(ul_root: Path) -> None:
    pointer = ul_root / SPAWN_ABUNDANCE_CONFIG_PATH
    pointer.write_text('{"version":2,"families":{"chuck":0,"chuck":100}}')
    with pytest.raises(ValueError, match="Duplicate"):
        sync_spawn_abundance_mod(ul_root)
    assert not _mod_path(ul_root, "spawning.xml").exists()
