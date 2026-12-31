"""Yukibot settings, source selection and atomic deployment for the standalone generator."""

from collections.abc import Callable, Iterator
from functools import cache, lru_cache
from pathlib import Path
from typing import NamedTuple, Self
import xml.etree.ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from _file import FileStamp, file_stamp
from _json_data import MAX_SAFE_INTEGER
from _security import Power_Level
from apps._config import AppVersion
from apps._setting_metadata import SettingsConflictError, SettingValidationError
from apps._settings import IntSettingSpec, Setting, watch_settings_files
from apps._spawn_models import OutdoorPool, SpawnAbundanceKey as SpawnAbundanceKey, SpawnPoolRule as SpawnPoolRule, SpawnPoolsField
from apps._structured_settings import SettingChange, SettingShape, project_setting_schema
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST, UNDEAD_LEGACY_RELEASE, load_undead_legacy_installation
from apps.sevendays.managed_mods import ManagedModDefinition, write_managed_mod_files
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup
from spawn_abundance.catalogue import Catalogue, read_catalogue, source_files
from spawn_abundance.generator import STANDARD_FAMILIES, ReplacementError, build_patches, family_members
from spawn_abundance.models import (
    DEFAULT_ABUNDANCE as DEFAULT_ABUNDANCE, BiomeRules, FromGroup, Percentage, Policy, Replacement,
    Rule, Scope, SpawnBiome as SpawnBiome, SpawnConfig, decode_config,
)

SPAWN_ABUNDANCE_MOD_NAME = "zzzz_Yukibot_SpawnAbundance"
SPAWN_ABUNDANCE_CONFIG_PATH = Path(".yukibot/spawn-abundance.json")
SPAWN_ABUNDANCE_MOD = ManagedModDefinition(
    SPAWN_ABUNDANCE_MOD_NAME,
    "Yukibot_SpawnAbundance",
    "Spawn Abundance",
    "2.0.0",
    SPAWN_ABUNDANCE_CONFIG_PATH,
    "Outdoor spawn weights managed by Yukibot. Restart after changes.",
    max_configuration_bytes=256 * 1024,
)

SPAWN_POOLS_KEY = "Yukibot_SpawnAbundance.pools"
_SPAWN_ACCESS = Power_Level.admin


class _PoolEdits(BaseModel):
    """The limited workspace projection. Never use this shape to persist advanced rules."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pools: tuple[SpawnPoolRule, ...] = ()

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


class _LegacyConfig(_PoolEdits):
    abundance: dict[SpawnAbundanceKey, Percentage] = Field(default_factory=dict)

    @model_validator(mode="after")
    def legacy_limit(self) -> Self:
        for values in (self.abundance, *(pool.enemies for pool in self.pools)):
            if any(value > DEFAULT_ABUNDANCE for value in values.values()):
                raise ValueError("Unversioned abundance settings cannot exceed 100%.")
        return self


_FAMILIES = {SpawnAbundanceKey(f"{name.title()}Abundance"): name for name in STANDARD_FAMILIES}
SPAWN_ABUNDANCE_KEYS = frozenset(_FAMILIES)


def spawn_abundance_settings() -> tuple[Setting[int], ...]:
    return tuple(
        Setting[int](
            IntSettingSpec.with_slider(
                (0, 10, 25, 50, 75, DEFAULT_ABUNDANCE, 150, 200),
                min_value=0,
                input_unit="%",
            ),
            f"{family.title()} Abundance",
            key,
            [],
            default=DEFAULT_ABUNDANCE,
            power_level=_SPAWN_ACCESS,
            group=SevenDaysSettingGroup.SPAWNING,
            source_label=SPAWN_ABUNDANCE_MOD.label,
            min_app_version=AppVersion(main="2.6"),
            desc=f"Outdoor {family} variants. 100% keeps stock weight, 0% suppresses, 200% doubles the weight.",
        )
        for key, family in _FAMILIES.items()
    )


class _AdvancedRules(ValueError):
    """This configuration cannot be edited losslessly by the simple pool editor."""

    def __init__(self) -> None:
        super().__init__(f"Advanced outdoor rules are managed in {SPAWN_ABUNDANCE_CONFIG_PATH.as_posix()}.")


def workspace_abundance(configuration: SpawnConfig) -> dict[SpawnAbundanceKey, int]:
    values: dict[SpawnAbundanceKey, int] = {}
    for key, family in _FAMILIES.items():
        adjustment = configuration.families.get(family)
        percent = adjustment.percent if isinstance(adjustment, Rule) else adjustment
        if percent is not None and percent != DEFAULT_ABUNDANCE:
            values[key] = percent
    return values


def workspace_pools(configuration: SpawnConfig) -> tuple[SpawnPoolRule, ...]:
    """Only expose group edits if the workspace can describe the whole hierarchy."""
    if (
        configuration.custom_families or configuration.entities or configuration.replacement != Replacement.INHERIT
        or configuration.families.keys() - _FAMILIES.values()
        or any(not isinstance(value, int) for value in configuration.families.values())
    ):
        raise _AdvancedRules
    pools: list[SpawnPoolRule] = []
    for biome, local in configuration.biomes.items():
        if local.spawners or local.entities or local.families or local.replacement != Replacement.INHERIT:
            raise _AdvancedRules
        for group, scope in local.groups.items():
            enemies = {
                name: value for name, value in scope.entities.items()
                if isinstance(value, int) and value <= MAX_SAFE_INTEGER
            }
            if not enemies or scope.families or len(enemies) != len(scope.entities):
                raise _AdvancedRules
            match scope.replacement:
                case Replacement.INHERIT:
                    replacement = None
                case Replacement.NONE:
                    replacement = "none"
                case FromGroup(group=replacement):
                    pass
                case _:
                    raise _AdvancedRules
            pools.append(SpawnPoolRule(biome=biome, group=group, enemies=enemies, replacement_group=replacement))
    return tuple(pools)


def with_workspace_settings(
    configuration: SpawnConfig, abundance: dict[SpawnAbundanceKey, int], pools: tuple[SpawnPoolRule, ...] | None,
) -> SpawnConfig:
    """Merge only edited controls, preserving unrepresented settings and explicit pins."""
    families = configuration.families.copy()
    current = workspace_abundance(configuration)
    for key, family in _FAMILIES.items():
        percent = abundance.get(key, DEFAULT_ABUNDANCE)
        if current.get(key, DEFAULT_ABUNDANCE) == percent:
            continue
        previous = families.get(family)
        if isinstance(previous, Rule) and previous.replacement != Replacement.INHERIT:
            families[family] = Rule(
                percent=None if percent == DEFAULT_ABUNDANCE else percent, replacement=previous.replacement,
            )
        elif percent == DEFAULT_ABUNDANCE:
            families.pop(family, None)
        else:
            families[family] = percent
    biomes: dict[SpawnBiome, BiomeRules] = configuration.biomes
    if pools is not None:
        workspace_pools(configuration)
        biomes = {}
        for pool in _PoolEdits(pools=pools).pools:
            if pool.biome not in biomes:
                biomes[pool.biome] = BiomeRules()
            replacement: Policy = Replacement.INHERIT
            if pool.replacement_group == "none":
                replacement = Replacement.NONE
            elif pool.replacement_group:
                replacement = FromGroup(group=pool.replacement_group)
            biomes[pool.biome].groups[pool.group] = Scope(entities=dict(pool.enemies), replacement=replacement)
    return configuration.model_copy(update={"families": families, "biomes": biomes})


def load_spawn_abundance(directory: Path) -> SpawnConfig:
    contents = SPAWN_ABUNDANCE_MOD.read_configuration(directory)
    if contents is None:
        return SpawnConfig(version=2)
    data = decode_config(contents)
    if not isinstance(data, dict) or "version" in data:
        return SpawnConfig.model_validate(data)
    # The unversioned format used an omitted replacement for explicit no-spawn.
    controls = _LegacyConfig.model_validate(data)
    pools = tuple(
        pool if pool.replacement_group else pool.model_copy(update={"replacement_group": "none"})
        for pool in controls.pools
    )
    return with_workspace_settings(SpawnConfig(version=2), controls.abundance, pools)


def _undead_legacy(directory: Path) -> bool:
    installation = load_undead_legacy_installation(directory)
    if installation is None:
        if (directory / "Mods/UndeadLegacy").exists():
            raise ValueError("Undead Legacy is present without a managed installation manifest.")
        return False
    if (installation.version, installation.game_version) != (
        UNDEAD_LEGACY_RELEASE.version, UNDEAD_LEGACY_RELEASE.game_version,
    ):
        raise ValueError(
            f"Spawn abundance supports stock UL {UNDEAD_LEGACY_RELEASE.version} on game {UNDEAD_LEGACY_RELEASE.game_version}."
        )
    return True


@cache
def _pools_shape() -> SettingShape:
    return project_setting_schema(_PoolEdits.model_json_schema()).fields["pools"].model_copy(update={"ordered": False})


class _CatalogueRevision(NamedTuple):
    undead_legacy: bool
    files: tuple[FileStamp, ...]


def _source_paths(directory: Path, *, undead_legacy: bool) -> Iterator[Path]:
    for source in source_files(directory, undead_legacy=undead_legacy):
        yield from source


def watch_spawn_sources(directory: Path, *other_paths: Path) -> Callable[[], None]:
    """Guard the inputs through deployment, including an overhaul installed mid-save."""
    return watch_settings_files(
        *other_paths, directory / SPAWN_ABUNDANCE_CONFIG_PATH, directory / UNDEAD_LEGACY_MANIFEST,
        *_source_paths(directory, undead_legacy=True),
    )


def spawn_catalogue_revision(directory: Path) -> _CatalogueRevision:
    undead_legacy = _undead_legacy(directory)
    paths = _source_paths(directory, undead_legacy=undead_legacy)
    return _CatalogueRevision(undead_legacy, tuple(map(file_stamp, paths)))


def configuration_revision(configuration: SpawnConfig, catalogue: _CatalogueRevision | None) -> str:
    return repr(catalogue) + configuration.model_dump_json(exclude_defaults=True)


@lru_cache(maxsize=4)
def _catalogue(directory: Path, revision: _CatalogueRevision) -> Catalogue:
    catalogue = read_catalogue(directory, undead_legacy=revision.undead_legacy)
    if spawn_catalogue_revision(directory) != revision:
        raise SettingsConflictError("Outdoor pools changed while reading the game files. Reload settings.")
    return catalogue


@lru_cache(maxsize=8)
def _installed_pools(directory: Path, revision: _CatalogueRevision) -> tuple[tuple[OutdoorPool, ...], tuple[str, ...]]:
    catalogue = _catalogue(directory, revision)
    pools: list[OutdoorPool] = []
    seen: set[tuple[SpawnBiome, str]] = set()
    for spawn in catalogue.spawners:
        key = spawn.biome, spawn.group
        if key in seen:
            continue
        seen.add(key)
        enemies = tuple(name for name in catalogue.groups[spawn.group] if name != "none")
        family = None
        members: tuple[str, ...] = ()
        names = set(enemies)
        for candidate, base in _FAMILIES.items():
            found = family_members(STANDARD_FAMILIES[base], names)
            if found:
                family = candidate
                members = tuple(name for name in enemies if name in found)
                break
        pools.append(OutdoorPool(
            biome=spawn.biome, group=spawn.group, enemies=enemies, family=family,
            family_enemies=members, replacement=spawn.standard_group if family else None,
        ))
    return tuple(pools), tuple(sorted(name for name in catalogue.groups if name != "none"))


def spawn_pools_field(directory: Path) -> SpawnPoolsField:
    unavailable = None
    revision = None
    configuration: SpawnConfig | None = None
    saved: tuple[SpawnPoolRule, ...] = ()
    try:
        configuration = load_spawn_abundance(directory)
        saved = workspace_pools(configuration)
        revision = spawn_catalogue_revision(directory)
        pools, replacements = _installed_pools(directory, revision)
    except _AdvancedRules as error:
        pools, replacements = (), ()
        unavailable = str(error)
    except (OSError, ValueError, ET.ParseError):
        pools, replacements = (), ()
        unavailable = (
            "Outdoor pools unavailable. Check the saved spawn abundance configuration."
            if configuration is None
            else "Outdoor pools unavailable. Check the installed game and spawn XML."
        )
    return SpawnPoolsField(
        key=SPAWN_POOLS_KEY, label="Outdoor pools", group_label=SevenDaysSettingGroup.SPAWNING.value,
        source_label=SPAWN_ABUNDANCE_MOD.label,
        description=(
            "Scale each original spawn weight. Automatic replacement follows the enemy default. Restart to apply."
        ),
        permission_level=_SPAWN_ACCESS.name, shape=_pools_shape(), value=saved,
        pools=pools, replacements=replacements, unavailable=unavailable,
        source_revision=configuration_revision(configuration, revision) if configuration else "",
    )


def edited_spawn_pools(field: SpawnPoolsField, change: SettingChange) -> tuple[SpawnPoolRule, ...]:
    if field.unavailable:
        raise ValueError(field.unavailable)
    if change.op == "remove":
        return ()
    try:
        rules = _PoolEdits.model_validate({"pools": change.value}).pools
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
        if rule.replacement_group not in (None, "none") and rule.replacement_group not in field.replacements:
            raise SettingValidationError.structured(
                SPAWN_POOLS_KEY, f"{path} · Unknown replacement group {rule.replacement_group}.", index, "replacement_group",
            )
        if missing := rule.enemies.keys() - set(pool.enemies):
            raise SettingValidationError.structured(
                SPAWN_POOLS_KEY, f"{path} · Unknown enemies: {', '.join(sorted(missing))}.", index, "enemies", min(missing),
            )
    return rules


def spawn_abundance_files(
    directory: Path, configuration: SpawnConfig, *, submitted_pools: tuple[SpawnPoolRule, ...] | None = None,
) -> dict[Path, bytes]:
    """Validate and stage only changed files for the existing settings transaction."""
    configuration = SpawnConfig.model_validate(configuration.model_dump())
    if configuration == SpawnConfig(version=2):
        if not SPAWN_ABUNDANCE_MOD.has_files(directory):
            return {}
        patches = {name: ET.Element("configs") for name in ("entitygroups.xml", "spawning.xml")}
    else:
        catalogue = _catalogue(directory, spawn_catalogue_revision(directory))
        try:
            patches = build_patches(catalogue, configuration)
        except ReplacementError as error:
            try:
                # Grouping by biome can reorder rows relative to the submitted edit.
                pools = submitted_pools if submitted_pools is not None else workspace_pools(configuration)
            except _AdvancedRules:
                raise error from None
            for index, pool in enumerate(pools):
                if (pool.biome, pool.group) == (error.spawn.biome, error.spawn.group):
                    raise SettingValidationError.structured(SPAWN_POOLS_KEY, str(error), index, "replacement_group") from None
            raise
    contents = configuration.model_dump_json(indent=2, exclude_defaults=True).encode() + b"\n"
    if len(contents) > SPAWN_ABUNDANCE_MOD.max_configuration_bytes:
        # Indenting a valid hand-written file can push it over the managed limit.
        contents = configuration.model_dump_json(exclude_defaults=True).encode()
    return SPAWN_ABUNDANCE_MOD.files(directory, configuration=contents, patches=patches)


def sync_spawn_abundance_mod(directory: Path) -> None:
    """Refresh managed XML before launch. The server needs no runtime plugin."""
    check = watch_spawn_sources(directory)
    files = spawn_abundance_files(directory, load_spawn_abundance(directory))
    write_managed_mod_files(files, before_replace=check)
