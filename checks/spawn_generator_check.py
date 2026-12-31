"""Engine behaviour, independent of Yukibot, a running game, or a server installation."""

from decimal import Decimal
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from spawn_abundance.catalogue import Catalogue, Daytime, Spawner, parse_weights, read_catalogue
from spawn_abundance.generator import ReplacementError, build_patches, resolve_weights
from spawn_abundance.models import BiomeRules, FromGroup, Replacement, Rule, Scope, SpawnBiome, SpawnConfig, decode_config


SNOW = SpawnBiome.SNOW
DAY = Spawner(SNOW, "Wildlife", "day", Daytime.DAY)
NIGHT = Spawner(SNOW, DAY.group, "night", Daytime.NIGHT)
CHUCK = Spawner(SNOW, "ZombiesSnowNight", "zombies", Daytime.NIGHT)
COMMON = Spawner(SNOW, "ZombiesNight", "common", Daytime.NIGHT)


@pytest.fixture
def catalogue() -> Catalogue:
    return Catalogue((DAY, NIGHT, CHUCK, COMMON), {
        DAY.group: {"wolf": Decimal(20), "stag": Decimal(10), "bear": Decimal(10), "none": Decimal(60)},
        CHUCK.group: {"zombieChuck": Decimal(10), "zombieChuckFeral": Decimal(1), "zombieMoe": Decimal(5)},
        COMMON.group: {"zombieBoe": Decimal(5), "zombieDog": Decimal(5)},
    }, compact=False)


def test_proportional_default_does_not_dilute_none_or_pinned_entities(catalogue: Catalogue) -> None:
    config = SpawnConfig(version=2, entities={"wolf": 25})
    result = resolve_weights(catalogue, config)
    assert result[DAY] == result[NIGHT] == {"wolf": 5, "stag": Decimal("17.5"), "bear": Decimal("17.5"), "none": 60}
    assert catalogue.groups[DAY.group]["wolf"] == 20
    pinned = SpawnConfig(version=2, entities={"wolf": 25, "stag": 100})
    assert resolve_weights(catalogue, pinned)[DAY] == {"wolf": 5, "stag": 10, "bear": 25, "none": 60}


def test_increases_scale_weight_and_leave_normalisation_to_game(catalogue: Catalogue) -> None:
    result = resolve_weights(catalogue, SpawnConfig(version=2, families={"chuck": 200}))
    assert result == {CHUCK: {"zombieChuck": 20, "zombieChuckFeral": 2, "zombieMoe": 5}}


def test_scaling_a_zero_weight_does_not_redirect_stock_spawners(catalogue: Catalogue) -> None:
    catalogue.groups[DAY.group]["wolf"] = Decimal(0)
    patches = build_patches(catalogue, SpawnConfig(version=2, entities={"wolf": 200}))
    assert all(len(patch) == 0 for patch in patches.values())


def test_override_keeps_standard_mix_and_excludes_suppressed_donor(catalogue: Catalogue) -> None:
    config = SpawnConfig(version=2, families={"chuck": 10}, biomes={SNOW: BiomeRules(groups={
        CHUCK.group: Scope(entities={"zombieChuckFeral": 100}),
        COMMON.group: Scope(entities={"zombieDog": 0}),
    })})
    result = resolve_weights(catalogue, config)
    assert result[CHUCK] == {"zombieChuck": 1, "zombieChuckFeral": 1, "zombieMoe": 5, "zombieBoe": 9}
    assert result[COMMON] == {"zombieBoe": 10, "zombieDog": 0}


def test_independent_policies_and_precedence(catalogue: Catalogue) -> None:
    config = SpawnConfig(
        version=2, custom_families={"predators": ("wolf", "bear")},
        families={"predators": Rule(percent=25, replacement=Replacement.NONE)},
        entities={"wolf": 50},
        biomes={SNOW: BiomeRules(
            families={"predators": 75},
            groups={DAY.group: Scope(entities={"bear": Rule(percent=50, replacement=FromGroup(group=COMMON.group))})},
            spawners={NIGHT.id: Scope(entities={"wolf": Rule(replacement=Replacement.REDISTRIBUTE)})},
        )},
    )
    result = resolve_weights(catalogue, config)
    shared = {"wolf": 15, "bear": 5, "zombieDog": Decimal("2.5"), "zombieBoe": Decimal("2.5")}
    assert result[DAY] == {**shared, "stag": 10, "none": 65}
    assert result[NIGHT] == {**shared, "stag": 15, "none": 60}


@pytest.mark.parametrize("family", ["zombieChuck", "custom"])
def test_automatic_variants_and_exact_exceptions(catalogue: Catalogue, family: str) -> None:
    config = SpawnConfig(
        version=2, custom_families={"custom": ("zombieChuck",)}, families={family: 150},
        entities={"zombieChuckFeral": 0},
    )
    result = resolve_weights(catalogue, config)[CHUCK]
    assert result["zombieChuck"] == 15 and result["zombieChuckFeral"] == 0
    assert result["zombieBoe"] == result["zombieDog"] == Decimal("0.5")


def test_missing_standard_group_identifies_the_policy(catalogue: Catalogue) -> None:
    config = SpawnConfig(version=2, entities={"wolf": Rule(percent=0, replacement=Replacement.STANDARD)})
    with pytest.raises(ReplacementError, match="Missing replacement group ZombiesAll") as error:
        resolve_weights(catalogue, config)
    assert error.value.path == ("entities", "wolf", "replacement")


def test_no_eligible_replacements_requires_explicit_no_spawn(catalogue: Catalogue) -> None:
    entities = {"wolf": 0, "bear": 0, "stag": 0}
    with pytest.raises(ReplacementError, match="No eligible replacements"):
        resolve_weights(catalogue, SpawnConfig(version=2, entities=dict(entities)))
    result = resolve_weights(catalogue, SpawnConfig(version=2, entities=dict(entities), replacement=Replacement.NONE))
    assert result[DAY] == {**entities, "none": 100}
    assert next(iter(result[DAY])) == "wolf"


@pytest.mark.parametrize("invalid", [
    {"entities": {"absent": 100}},
    {"families": {"missing": 25}},
    {"custom_families": {"hunters": ["wolf", "missing"]}},
    {"custom_families": {"chuck": ["wolf"]}},
    {"families": {"chuck": 150, "zombieChuck": 10}},
    {"biomes": {"desert": {}}},
    {"biomes": {"snow": {"groups": {"missing": {}}}}},
    {"biomes": {"snow": {"spawners": {"missing": {}}}}},
    {"biomes": {"snow": {"spawners": {"night": {"entities": {"zombieMoe": 0}}}}}},
    {"entities": {"wolf": {"percent": 100, "replacement": {"group": "missing"}}}},
])
def test_missing_or_ambiguous_targets_fail_even_for_pins(catalogue: Catalogue, invalid: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        build_patches(catalogue, SpawnConfig.model_validate({"version": 2, **invalid}))


@pytest.mark.parametrize("invalid", [
    {"version": 2.0}, {"version": 3}, {"extra": True}, {"entities": {"none": 50}},
    {"families": {"chuck": True}}, {"entities": {"wolf": -1}}, {"entities": {"wolf": 1.5}},
    {"entities": {"wolf": "200"}}, {"entities": {"wolf": {}}}, {"replacement": "unknown"},
    {"replacement": {"group": "none"}},
    {"custom_families": {"anything": []}}, {"custom_families": {"anything": ["wolf", "wolf"]}},
])
def test_strict_schema(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SpawnConfig.model_validate({"version": 2, **invalid})


def test_excessive_nesting_is_a_configuration_error() -> None:
    with pytest.raises(ValueError):
        SpawnConfig.model_validate(decode_config(b"[" * 131_000 + b"]" * 131_000))


def test_xml_entries_combine_duplicates_and_reject_unreadable_content() -> None:
    group = ET.fromstring('<entitygroup>wolf, .1\n<entity name="wolf" prob=" .2 "/>bear</entitygroup>')
    assert parse_weights(group) == {"wolf": Decimal(".3"), "bear": 1}
    group[0].text = "unexpected"
    with pytest.raises(ValueError, match="Unsupported"):
        parse_weights(group)


def test_unaddressable_names_are_rejected_by_both_formats() -> None:
    name = "a" * 129
    with pytest.raises(ValidationError):
        SpawnConfig(version=2, entities={name: 50})
    with pytest.raises(ValueError, match="name"):
        parse_weights(ET.fromstring(f"<entitygroup>{name}</entitygroup>"))


@pytest.mark.parametrize("compact", [True, False])
def test_vanilla_spawner_redirects_preserve_native_format_and_non_targets(tmp_path: Path, compact: bool) -> None:
    root = tmp_path / "Data/Config"
    root.mkdir(parents=True)
    entries = '<e n="wolf"/><e n="bear" p=".5"/>' if compact else "wolf\nbear, .5"
    (root / "entitygroups.xml").write_text(f'<entitygroups><entitygroup name="Wildlife">{entries}</entitygroup></entitygroups>')
    (root / "entityclasses.xml").write_text(
        '<entity_classes><entity_class name="wolf"/><entity_class name="bear"/></entity_classes>'
    )
    source = root / "spawning.xml"
    source.write_text(
        '<spawning><biome name="snow"><spawn id="day" entitygroup="Wildlife" time="Day"/>'
        '<spawn id="night" entitygroup="Wildlife" time="Night"/></biome></spawning>'
    )
    catalog = read_catalogue(tmp_path, undead_legacy=False)
    config = SpawnConfig(version=2, biomes={SNOW: BiomeRules(spawners={"night": Scope(entities={"wolf": 0})})})
    patches = build_patches(catalog, config)
    redirect, = patches["spawning.xml"]
    selector = redirect.attrib["xpath"].removeprefix("/spawning").removesuffix("/@entitygroup")
    spawn, = ET.parse(source).getroot().findall("." + selector)
    assert spawn.get("id") == "night"
    group, = patches["entitygroups.xml"].findall("append/entitygroup")
    assert group.get("name") == redirect.text
    assert (group.find("e") is not None) == compact
    assert parse_weights(group, compact=compact) == {"wolf": 0, "bear": Decimal("1.5")}
    assert read_catalogue(tmp_path, undead_legacy=False) == catalog
    shared = build_patches(catalog, SpawnConfig(version=2, entities={"wolf": 150}))
    assert len(shared["spawning.xml"]) == 1
    assert "@id" not in shared["spawning.xml"][0].attrib["xpath"]
    groups = ET.parse(root / "entitygroups.xml")
    assert redirect.text
    ET.SubElement(groups.getroot(), "entitygroup", name=redirect.text).text = "none"
    groups.write(root / "entitygroups.xml")
    with pytest.raises(ValueError, match="Duplicate generated group"):
        build_patches(read_catalogue(tmp_path, undead_legacy=False), config)
