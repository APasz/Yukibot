"""UL outdoor abundance presets and explicit per-pool enemy overrides."""

import math
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import cache, lru_cache
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from _security import Power_Level
from apps._config import AppVersion
from apps._setting_metadata import SettingValidationError
from apps._settings import IntSettingSpec, Setting
from apps._spawn_models import (
    DEFAULT_ABUNDANCE as DEFAULT_ABUNDANCE, GAME_NAME, OutdoorPool, Percentage,
    SpawnAbundanceKey as SpawnAbundanceKey, SpawnBiome as SpawnBiome, SpawnPoolRule as SpawnPoolRule,
    SpawnPoolsField,
)
from apps._structured_settings import SettingChange, SettingShape, project_setting_schema
from apps.sevendays.installation import UNDEAD_LEGACY_RELEASE, require_undead_legacy_installation
from apps.sevendays.managed_mods import ManagedModDefinition, write_managed_mod_files
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup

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

SPAWN_POOLS_KEY = "Yukibot_SpawnAbundance.pools"
_SPAWN_ACCESS = Power_Level.admin


class SpawnAbundanceConfig(BaseModel):
    """Slider presets plus optional explicit pool rules, which take precedence per enemy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    abundance: dict[SpawnAbundanceKey, Percentage] = Field(default_factory=dict)
    pools: tuple[SpawnPoolRule, ...] = ()

    def revision(self, catalogue: str) -> str:
        """Bind the overrides to the installed weights used to compute them."""
        return catalogue + self.model_dump_json()

    @field_validator("abundance")
    @classmethod
    def omit_defaults(cls, values: dict[SpawnAbundanceKey, int]) -> dict[SpawnAbundanceKey, int]:
        return {key: value for key, value in sorted(values.items()) if value != DEFAULT_ABUNDANCE}

    @field_validator("pools")
    @classmethod
    def unique_pools(cls, pools: tuple[SpawnPoolRule, ...]) -> tuple[SpawnPoolRule, ...]:
        seen: set[tuple[SpawnBiome, str]] = set()
        for index, pool in enumerate(pools):
            key = pool.biome, pool.group
            if key in seen:
                raise ValidationError.from_exception_data(cls.__name__, [{
                    "type": "value_error", "loc": (index, "group"), "input": pool.group,
                    "ctx": {"error": ValueError("Only one explicit rule is allowed per biome and pool.")},
                }])
            seen.add(key)
        return pools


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
            power_level=_SPAWN_ACCESS,
            group=SevenDaysSettingGroup.SPAWN_ABUNDANCE,
            source_label=SPAWN_ABUNDANCE_MOD.label,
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
        if not GAME_NAME.fullmatch(name):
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


def _retained_weights(
    original: SpawnWeights, rule: SpawnPoolRule, replacements: SpawnWeights | None, *, rule_index: int | None,
) -> SpawnWeights:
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
                message = (
                    f"No eligible replacements for {rule.biome}/{rule.group} in {rule.replacement_group}. "
                    "Choose a different pool or No spawn."
                )
                if rule_index is not None:
                    raise SettingValidationError.structured(SPAWN_POOLS_KEY, message, rule_index, "replacement_group")
                raise ValueError(message)
            for name, weight in donors.items():
                result[name] = result.get(name, Decimal(0)) + removed * weight / total
    # The game classifies biome pools through their first entry, even at zero weight.
    return result


def _require_supported_installation(directory: Path) -> None:
    installation = require_undead_legacy_installation(directory)
    if (installation.version, installation.game_version) != (
        UNDEAD_LEGACY_RELEASE.version,
        UNDEAD_LEGACY_RELEASE.game_version,
    ):
        raise ValueError(
            f"Spawn abundance supports stock UL {UNDEAD_LEGACY_RELEASE.version} on game {UNDEAD_LEGACY_RELEASE.game_version}."
        )


def _stock_biomes(directory: Path) -> dict[str, ET.Element]:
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
    return biomes


def _stock_classes(directory: Path) -> set[str]:
    classes = {
        entity.attrib["name"]
        for relative in ("Data/Config/entityclasses.xml", "Mods/UndeadLegacy/Config/entityclasses.xml")
        for entity in ET.parse(directory / relative).getroot().iter("entity_class")
        if "name" in entity.attrib
    }
    return classes


@cache
def _pools_shape() -> SettingShape:
    return project_setting_schema(SpawnAbundanceConfig.model_json_schema()).fields["pools"].model_copy(
        update={"ordered": False},
    )


def spawn_catalogue_revision(directory: Path) -> str:
    """Invalidate the installed catalogue even when a weight changes without a name change."""
    stamps: list[tuple[int, int, int, int]] = []
    for folder in ("Data/Config", "Mods/UndeadLegacy/Config"):
        for filename in ("entitygroups.xml", "spawning.xml", "entityclasses.xml"):
            stat = (directory / folder / filename).stat()
            stamps.append((stat.st_ino, stat.st_size, stat.st_ctime_ns, stat.st_mtime_ns))
    return repr(stamps)


@lru_cache(maxsize=8)
def _installed_pools(directory: Path, _revision: str) -> tuple[tuple[OutdoorPool, ...], tuple[str, ...]]:
    """Cache only the small, immutable choices. The writer always validates against installed XML."""
    groups = _stock_groups(directory)
    classes = _stock_classes(directory)
    biomes = _stock_biomes(directory)
    families = {
        (definition.biome, group): (definition, replacement)
        for definition in SPAWN_ABUNDANCE_DEFINITIONS
        for group, replacement in definition.groups
    }
    valid: dict[str, tuple[str, ...]] = {}
    for name, group in groups.items():
        if not GAME_NAME.fullmatch(name):
            continue
        try:
            weights = _parse_weights(group)
        except ValueError:
            # Non-outdoor groups may use formats that cannot serve as replacement pools.
            continue
        enemies = tuple(enemy for enemy in weights if enemy != "none")
        if classes.issuperset(enemies) and any(weights[enemy] > 0 for enemy in enemies):
            valid[name] = enemies

    pools: list[OutdoorPool] = []
    for biome in SpawnBiome:
        source = biomes.get(biome)
        if source is None:
            continue
        names = {spawn.get("entitygroup") for spawn in source.findall("spawn")}
        for group in sorted(name for name in names if name in valid):
            enemies = valid[group]
            definition, replacement = families.get((biome, group), (None, None))
            if replacement is not None and replacement not in valid:
                raise ValueError(f"Missing or invalid replacement pool for {group}.")
            pools.append(OutdoorPool(
                biome=biome, group=group, enemies=enemies, replacement=replacement,
                family=definition.key if definition else None,
                family_enemies=tuple(enemy for enemy in definition.entity_names if enemy in enemies) if definition else (),
            ))
    if not pools:
        raise ValueError("No supported outdoor pools were found.")
    return tuple(pools), tuple(sorted(valid))


def spawn_pools_field(directory: Path) -> SpawnPoolsField:
    unavailable = None
    revision = ""
    configuration: SpawnAbundanceConfig | None = None
    try:
        configuration = load_spawn_abundance(directory)
        _require_supported_installation(directory)
        revision = spawn_catalogue_revision(directory)
        pools, replacements = _installed_pools(directory, revision)
    except (OSError, ValueError, ET.ParseError):
        pools, replacements = (), ()
        unavailable = (
            "Outdoor pools unavailable. Check the saved spawn abundance configuration."
            if configuration is None
            else "Outdoor pools unavailable. Check the installed Undead Legacy version and spawn XML."
        )
    return SpawnPoolsField(
        key=SPAWN_POOLS_KEY, label="Outdoor pools", group_label=SevenDaysSettingGroup.SPAWN_ABUNDANCE.value,
        source_label=SPAWN_ABUNDANCE_MOD.label,
        description=(
            "Retain a percentage of each enemy’s original share. Replacement covers the whole group. Restart to apply."
        ),
        permission_level=_SPAWN_ACCESS.name, shape=_pools_shape(), value=configuration.pools if configuration else (),
        pools=pools, replacements=replacements, unavailable=unavailable,
        source_revision=configuration.revision(revision) if configuration else "",
    )


def edited_spawn_pools(field: SpawnPoolsField, change: SettingChange) -> tuple[SpawnPoolRule, ...]:
    if field.unavailable:
        raise ValueError(field.unavailable)
    if change.op == "remove":
        return ()
    try:
        rules = SpawnAbundanceConfig.model_validate({"pools": change.value}).pools
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        parts = issue["loc"]
        if parts[:1] == ("pools",):
            parts = parts[1:]
        raise SettingValidationError.structured(SPAWN_POOLS_KEY, issue["msg"], *parts) from None
    installed = {(pool.biome, pool.group): pool for pool in field.pools}
    for index, rule in enumerate(rules):
        path = f"{field.label} · {rule.biome}/{rule.group}"
        pool = installed.get((rule.biome, rule.group))
        if not pool:
            raise SettingValidationError.structured(SPAWN_POOLS_KEY, f"{path} is not an installed outdoor pool.", index, "group")
        if rule.replacement_group is not None and rule.replacement_group not in field.replacements:
            raise SettingValidationError.structured(
                SPAWN_POOLS_KEY, f"{path} · Unknown replacement group {rule.replacement_group}.", index, "replacement_group",
            )
        if missing := rule.enemies.keys() - set(pool.enemies):
            raise SettingValidationError.structured(
                SPAWN_POOLS_KEY, f"{path} · Unknown enemies: {', '.join(sorted(missing))}.", index, "enemies", min(missing),
            )
    return rules


def _build_patches(directory: Path, configuration: SpawnAbundanceConfig) -> dict[str, ET.Element]:
    _require_supported_installation(directory)
    groups = _stock_groups(directory)
    parsed: dict[str, SpawnWeights] = {}

    def weights(name: str) -> SpawnWeights:
        if name not in parsed:
            if name not in groups:
                raise ValueError(f"Missing UL entity group: {name}")
            parsed[name] = _parse_weights(groups[name])
        return parsed[name]

    # Keep the submitted position through the family merge and sorted XML output.
    rules: dict[tuple[SpawnBiome, str], tuple[int | None, SpawnPoolRule]] = {}
    for definition in SPAWN_ABUNDANCE_DEFINITIONS:
        percentage = configuration.abundance.get(definition.key, DEFAULT_ABUNDANCE)
        if percentage == DEFAULT_ABUNDANCE:
            continue
        for group, replacement in definition.groups:
            targets = {name: percentage for name in definition.entity_names if name in weights(group)}
            if not targets:
                raise ValueError(f"{definition.label} is unsupported by {group}.")
            rules[definition.biome, group] = None, SpawnPoolRule(
                biome=definition.biome,
                group=group,
                replacement_group=replacement,
                enemies=targets,
            )
    for index, rule in enumerate(configuration.pools):
        key = rule.biome, rule.group
        if key in rules:
            _, family = rules[key]
            rule = SpawnPoolRule(
                biome=rule.biome, group=rule.group, replacement_group=rule.replacement_group,
                enemies=family.enemies | rule.enemies,
            )
        rules[key] = index, rule

    biomes = _stock_biomes(directory)
    classes = _stock_classes(directory)
    group_patch, spawn_patch = ET.Element("configs"), ET.Element("configs")
    append = ET.SubElement(group_patch, "append", xpath="/entitygroups")
    for (biome, group), (index, rule) in sorted(rules.items()):
        source = biomes.get(biome)
        matches = [] if source is None else source.findall(f"spawn[@entitygroup='{group}']")
        if not matches:
            raise ValueError(f"No UL outdoor spawner uses {group} in {biome}.")
        original = weights(group)
        replacements = None if rule.replacement_group is None else weights(rule.replacement_group)
        result = _retained_weights(original, rule, replacements, rule_index=index)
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
