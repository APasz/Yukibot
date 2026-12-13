"""UL outdoor abundance presets and explicit per-pool enemy overrides."""

import math
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from apps._config import AppVersion
from apps._settings import IntSettingSpec, Setting
from apps.sevendays.installation import UNDEAD_LEGACY_RELEASE, require_undead_legacy_installation
from apps.sevendays.managed_mods import ManagedModDefinition, write_managed_mod_files
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup

DEFAULT_ABUNDANCE = 100
Percentage = Annotated[int, Field(strict=True, ge=0, le=DEFAULT_ABUNDANCE)]
_GAME_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
GameName = Annotated[str, Field(strict=True, pattern=_GAME_NAME.pattern, max_length=128)]
SpawnWeights = dict[str, Decimal]
_GROUP_SELECTOR = re.compile(r"/entitygroups/entitygroup\[@name='([A-Za-z_][A-Za-z0-9_]*)'\]")
_BIOME_SELECTOR = re.compile(r"/spawning/biome\[@name='([a-z_]+)'\]")
_GAME_FLOAT = struct.Struct("<f")
_WEIGHT_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

SPAWN_ABUNDANCE_MOD_NAME = "zzzz_Yukibot_SpawnAbundance"
SPAWN_ABUNDANCE_CONFIG_PATH = Path(".yukibot/spawn-abundance.json")
SPAWN_ABUNDANCE_MOD = ManagedModDefinition(
    SPAWN_ABUNDANCE_MOD_NAME,
    "Yukibot_SpawnAbundance",
    "Spawn Abundance",
    "1.0.0",
    SPAWN_ABUNDANCE_CONFIG_PATH,
    "Managed in Yukibot Settings. Undead Legacy outdoor enemy abundance; restart after changes.",
    max_configuration_bytes=16 * 1024,
)


class SpawnAbundanceKey(StrEnum):
    CHUCK = "ChuckAbundance"
    RANCHER = "RancherAbundance"


class SpawnBiome(StrEnum):
    FOREST = "pine_forest"
    BURNT_FOREST = "burnt_forest"
    DESERT = "desert"
    SNOW = "snow"
    WASTELAND = "wasteland"


class SpawnPoolRule(BaseModel):
    """Retained enemy shares in one biome pool; omitted replacement means no spawn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    replacement_group: GameName | None = None
    enemies: Annotated[dict[GameName, Percentage], Field(min_length=1)]

    @field_validator("enemies")
    @classmethod
    def validate_enemies(cls, enemies: dict[str, int]) -> dict[str, int]:
        if "none" in enemies:
            raise ValueError("The no-spawn entry is not an enemy.")
        return dict(sorted(enemies.items()))


class SpawnAbundanceConfig(BaseModel):
    """Slider presets plus optional explicit pool rules, which take precedence per enemy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    abundance: dict[SpawnAbundanceKey, Percentage] = Field(default_factory=dict)
    pools: tuple[SpawnPoolRule, ...] = ()

    @field_validator("abundance")
    @classmethod
    def omit_defaults(cls, values: dict[SpawnAbundanceKey, int]) -> dict[SpawnAbundanceKey, int]:
        return {key: value for key, value in sorted(values.items()) if value != DEFAULT_ABUNDANCE}

    @model_validator(mode="after")
    def unique_pools(self) -> Self:
        keys = {(pool.biome, pool.group) for pool in self.pools}
        if len(keys) != len(self.pools):
            raise ValueError("Only one explicit rule is allowed per biome and pool.")
        return self


@dataclass(frozen=True, slots=True)
class SpawnAbundanceDefinition:
    key: SpawnAbundanceKey
    label: str
    biome: SpawnBiome
    entity_names: tuple[str, ...]
    groups: tuple[tuple[str, str], ...]


SPAWN_ABUNDANCE_DEFINITIONS = (
    SpawnAbundanceDefinition(
        SpawnAbundanceKey.CHUCK,
        "Chuck Abundance",
        SpawnBiome.SNOW,
        ("zombieChuck", "zombieChuckFeral", "zombieChuckRadiated", "zombieChuckInfernal", "zombieChuckCharged"),
        (("ZombiesSnow", "ZombiesAll"), ("ZombiesSnowNight", "ZombiesNight")),
    ),
    SpawnAbundanceDefinition(
        SpawnAbundanceKey.RANCHER,
        "Rancher Abundance",
        SpawnBiome.DESERT,
        (
            "zombieRancher",
            "zombieRancherFeral",
            "zombieRancherRadiated",
            "zombieRancherInfernal",
            "zombieRancherCharged",
        ),
        (("ZombiesDesert", "ZombiesAll"), ("ZombiesDesertNight", "ZombiesNight")),
    ),
)
SPAWN_ABUNDANCE_KEYS = frozenset(SpawnAbundanceKey)


def spawn_abundance_settings() -> tuple[Setting[int], ...]:
    return tuple(
        Setting[int](
            IntSettingSpec.with_slider(
                (0, 10, 25, 50, 75, DEFAULT_ABUNDANCE),
                min_value=0,
                max_value=DEFAULT_ABUNDANCE,
                input_unit="%",
            ),
            definition.label,
            definition.key,
            [],
            default=DEFAULT_ABUNDANCE,
            group=SevenDaysSettingGroup.SPAWN_ABUNDANCE,
            min_app_version=AppVersion(main=UNDEAD_LEGACY_RELEASE.game_version),
            max_app_version=AppVersion(main=UNDEAD_LEGACY_RELEASE.game_version),
            desc=(
                f"Outdoor {definition.biome.value} spawns, including all variants. 100% == UL abundance; 0% removes; ~10% == GNS"
            ),
        )
        for definition in SPAWN_ABUNDANCE_DEFINITIONS
    )


def load_spawn_abundance(directory: Path) -> SpawnAbundanceConfig:
    contents = SPAWN_ABUNDANCE_MOD.read_configuration(directory)
    return SpawnAbundanceConfig() if contents is None else SpawnAbundanceConfig.model_validate_json(contents)


def _named_groups(root: ET.Element) -> dict[str, ET.Element]:
    groups: dict[str, ET.Element] = {}
    for group in root:
        name = group.get("name")
        if group.tag != "entitygroup" or name is None or name in groups:
            raise ValueError("UL entity groups must have unique, named entitygroup elements.")
        groups[name] = group
    return groups


def _stock_groups(directory: Path) -> dict[str, ET.Element]:
    """Read stock 2.6 groups and the supported UL configuration's replacements/additions."""
    root = ET.parse(directory / "Data/Config/entitygroups.xml").getroot()
    if root.tag != "entitygroups":
        raise ValueError("Spawn abundance requires an entitygroups root.")
    groups = _named_groups(root)
    patches = ET.parse(directory / "Mods/UndeadLegacy/Config/entitygroups.xml").getroot()
    for operation in patches:
        selector = operation.get("xpath", "")
        if operation.tag == "append" and selector == "/entitygroups":
            additions = _named_groups(operation)
            if groups.keys() & additions.keys():
                raise ValueError("UL appends duplicate entity groups.")
            groups.update(additions)
        elif operation.tag == "set" and (match := _GROUP_SELECTOR.fullmatch(selector)):
            name = match[1]
            if name not in groups:
                raise ValueError(f"UL replaces a missing entity group: {name}")
            groups[name] = operation
        else:
            raise ValueError(f"Unsupported UL entity group patch: {operation.tag} {selector}")
    return groups


def _require_game_weight(weight: Decimal, label: str) -> None:
    """Reject values that overflow or lose positive weight in the game's float format."""
    if not weight.is_finite() or weight < 0:
        raise ValueError(f"Invalid spawn weight for {label}: {weight}")
    try:
        native = cast(tuple[float], _GAME_FLOAT.unpack(_GAME_FLOAT.pack(float(weight))))[0]
    except OverflowError as error:
        raise ValueError(f"Spawn weight exceeds the game's float range for {label}: {weight}") from error
    if not math.isfinite(native) or (weight > 0 and native == 0):
        raise ValueError(f"Spawn weight is outside the game's float range for {label}: {weight}")


def _parse_weights(group: ET.Element) -> SpawnWeights:
    weights: SpawnWeights = {}

    def add(name: str, raw: str) -> None:
        if not _GAME_NAME.fullmatch(name):
            raise ValueError(f"Invalid spawn entity name: {name!r}")
        if not _WEIGHT_TEXT.fullmatch(raw.strip()):
            raise ValueError(f"Invalid spawn weight for {name}: {raw}")
        try:
            weight = Decimal(raw)
        except InvalidOperation as error:
            raise ValueError(f"Invalid spawn weight for {name}: {raw}") from error
        _require_game_weight(weight, name)
        weights[name] = weights.get(name, Decimal(0)) + weight

    def text_entries(text: str | None) -> None:
        for line in (text or "").splitlines():
            if line.strip():
                name, separator, raw = line.strip().partition(",")
                add(name.strip(), raw.strip() if separator else "1")

    text_entries(group.text)
    for element in group:
        if element.tag != "entity" or not element.get("name"):
            raise ValueError("UL 2.6 spawn entries must use text or entity/name/prob syntax.")
        add(element.attrib["name"], element.get("prob", "1"))
        text_entries(element.tail)
    total = sum(weights.values(), start=Decimal(0))
    if total <= 0:
        raise ValueError("Spawn pools must have a positive total weight.")
    _require_game_weight(total, "pool total")
    return weights


def _retained_weights(original: SpawnWeights, rule: SpawnPoolRule, replacements: SpawnWeights | None) -> SpawnWeights:
    missing = rule.enemies.keys() - original.keys()
    if missing:
        raise ValueError(f"Enemies are absent from {rule.group}: {', '.join(sorted(missing))}")
    result = original.copy()
    removed = Decimal(0)
    for name, percentage in rule.enemies.items():
        retained = original[name] * Decimal(percentage) / DEFAULT_ABUNDANCE
        removed += original[name] - retained
        result[name] = retained
    if removed:
        if replacements is None:
            result["none"] = result.get("none", Decimal(0)) + removed
        else:
            donors = {
                name: weight for name, weight in replacements.items() if name not in rule.enemies and name != "none"
            }
            total = sum(donors.values())
            if total <= 0:
                raise ValueError(f"No eligible replacements for {rule.group}.")
            for name, weight in donors.items():
                result[name] = result.get(name, Decimal(0)) + removed * weight / total
    # The game classifies biome pools through their first entry, even at zero weight.
    return result


def _build_patches(directory: Path, configuration: SpawnAbundanceConfig) -> dict[str, ET.Element]:
    installation = require_undead_legacy_installation(directory)
    if (installation.version, installation.game_version) != (
        UNDEAD_LEGACY_RELEASE.version,
        UNDEAD_LEGACY_RELEASE.game_version,
    ):
        raise ValueError(
            f"Spawn abundance supports stock UL {UNDEAD_LEGACY_RELEASE.version} on game {UNDEAD_LEGACY_RELEASE.game_version}."
        )
    groups = _stock_groups(directory)
    parsed: dict[str, SpawnWeights] = {}

    def weights(name: str) -> SpawnWeights:
        if name not in parsed:
            if name not in groups:
                raise ValueError(f"Missing UL entity group: {name}")
            parsed[name] = _parse_weights(groups[name])
        return parsed[name]

    rules: dict[tuple[SpawnBiome, str], SpawnPoolRule] = {}
    for definition in SPAWN_ABUNDANCE_DEFINITIONS:
        percentage = configuration.abundance.get(definition.key, DEFAULT_ABUNDANCE)
        if percentage == DEFAULT_ABUNDANCE:
            continue
        for group, replacement in definition.groups:
            targets = {name: percentage for name in definition.entity_names if name in weights(group)}
            if not targets:
                raise ValueError(f"{definition.label} is unsupported by {group}.")
            rules[definition.biome, group] = SpawnPoolRule(
                biome=definition.biome,
                group=group,
                replacement_group=replacement,
                enemies=targets,
            )
    for rule in configuration.pools:
        previous = rules.get((rule.biome, rule.group))
        rules[rule.biome, rule.group] = SpawnPoolRule(
            biome=rule.biome,
            group=rule.group,
            replacement_group=rule.replacement_group,
            enemies={**(previous.enemies if previous else {}), **rule.enemies},
        )

    base_spawns = ET.parse(directory / "Data/Config/spawning.xml").getroot()
    if base_spawns.tag != "spawning":
        raise ValueError("Spawn abundance requires a spawning root.")
    base_biomes = {biome.get("name") for biome in base_spawns.findall("biome")}
    biomes: dict[str, ET.Element] = {}
    source_spawns = ET.parse(directory / "Mods/UndeadLegacy/Config/spawning.xml").getroot()
    for operation in source_spawns:
        match = _BIOME_SELECTOR.fullmatch(operation.get("xpath", ""))
        if operation.tag != "set" or match is None or match[1] in biomes:
            raise ValueError("Unsupported UL biome spawning patch.")
        if match[1] not in base_biomes:
            raise ValueError(f"UL replaces a missing biome: {match[1]}")
        biomes[match[1]] = operation

    classes = {
        entity.attrib["name"]
        for relative in ("Data/Config/entityclasses.xml", "Mods/UndeadLegacy/Config/entityclasses.xml")
        for entity in ET.parse(directory / relative).getroot().iter("entity_class")
        if "name" in entity.attrib
    }
    group_patch, spawn_patch = ET.Element("configs"), ET.Element("configs")
    append = ET.SubElement(group_patch, "append", xpath="/entitygroups")
    for (biome, group), rule in sorted(rules.items()):
        source = biomes.get(biome)
        matches = [] if source is None else source.findall(f"spawn[@entitygroup='{group}']")
        if not matches:
            raise ValueError(f"No UL outdoor spawner uses {group} in {biome}.")
        original = weights(group)
        replacements = None if rule.replacement_group is None else weights(rule.replacement_group)
        result = _retained_weights(original, rule, replacements)
        unknown = (original.keys() | (replacements or {}).keys()) - classes - {"none"}
        if unknown:
            raise ValueError(f"Unknown spawn entities: {', '.join(sorted(unknown))}")
        if all(value == DEFAULT_ABUNDANCE for value in rule.enemies.values()):
            continue
        for name, weight in result.items():
            _require_game_weight(weight, name)
        _require_game_weight(sum(result.values(), start=Decimal(0)), "generated pool total")
        managed_name = f"Yukibot_{biome}_{group}"
        entity_group = ET.SubElement(append, "entitygroup", name=managed_name)
        entity_group.text = "\n" + "\n".join(f"{name}, {weight:.12g}" for name, weight in result.items()) + "\n"
        ET.SubElement(
            spawn_patch,
            "set",
            xpath=f"/spawning/biome[@name='{biome}']/spawn[@entitygroup='{group}']/@entitygroup",
        ).text = managed_name
    if not len(append):
        group_patch.remove(append)
    return {"entitygroups.xml": group_patch, "spawning.xml": spawn_patch}


def spawn_abundance_files(directory: Path, configuration: SpawnAbundanceConfig) -> dict[Path, bytes]:
    """Return validated, changed files for the existing Settings save transaction."""
    configuration = SpawnAbundanceConfig.model_validate(configuration.model_dump())
    configured = bool(configuration.abundance or configuration.pools)
    if not configured and not SPAWN_ABUNDANCE_MOD.has_files(directory):
        return {}
    patches = (
        _build_patches(directory, configuration)
        if configured
        else {
            "entitygroups.xml": ET.Element("configs"),
            "spawning.xml": ET.Element("configs"),
        }
    )
    return SPAWN_ABUNDANCE_MOD.files(
        directory,
        configuration=configuration.model_dump_json(indent=2, exclude_defaults=True).encode("utf-8") + b"\n",
        patches=patches,
    )


def sync_spawn_abundance_mod(directory: Path) -> None:
    """Refresh managed XML once before launch; no runtime work is required."""
    write_managed_mod_files(spawn_abundance_files(directory, load_spawn_abundance(directory)))
