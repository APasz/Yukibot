"""Yukibot settings, source selection and atomic deployment for the standalone generator."""

from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Self
import xml.etree.ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from _file import FileStamp, file_stamp
from _json_data import MAX_SAFE_INTEGER
from _security import Power_Level
from apps._setting_metadata import SettingsConflictError, SettingValidationError
from apps._settings import watch_settings_files
from apps._spawn_models import OutdoorPool, SpawnAbundanceKey as SpawnAbundanceKey, SpawnPoolRule as SpawnPoolRule, SpawnPoolsField
from apps._structured_settings import SettingShape
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST, UNDEAD_LEGACY_RELEASE, load_undead_legacy_installation
from apps.sevendays.managed_mods import ManagedModDefinition, write_managed_mod_files
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup
from spawn_abundance.catalogue import Catalogue, read_catalogue, source_files
from spawn_abundance.generator import STANDARD_FAMILIES, ReplacementError, available_families, build_patches
from spawn_abundance.models import (
    DEFAULT_ABUNDANCE, Adjustment, BiomeRules, FromGroup, Percentage, Policy, Replacement,
    Scope, SpawnBiome as SpawnBiome, SpawnConfig, decode_config,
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


class _LegacyConfig(BaseModel):
    """Group overrides in the unversioned configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pools: tuple[SpawnPoolRule, ...] = ()
    abundance: dict[SpawnAbundanceKey, Percentage] = Field(default_factory=dict)

    @model_validator(mode="after")
    def legacy_limit(self) -> Self:
        for values in (self.abundance, *(pool.enemies for pool in self.pools)):
            if any(value > DEFAULT_ABUNDANCE for value in values.values()):
                raise ValueError("Unversioned abundance settings cannot exceed 100%.")
        return self


_FAMILIES = {SpawnAbundanceKey(f"{name.title()}Abundance"): name for name in STANDARD_FAMILIES}


def migrate_pools(
    abundance: dict[SpawnAbundanceKey, int], pools: tuple[SpawnPoolRule, ...], *, default_replacement: Replacement,
) -> SpawnConfig:
    families: dict[str, Adjustment] = {
        _FAMILIES[key]: value for key, value in abundance.items() if value != DEFAULT_ABUNDANCE
    }
    biomes: dict[SpawnBiome, BiomeRules] = {}
    for index, pool in enumerate(pools):
        if pool.biome not in biomes:
            biomes[pool.biome] = BiomeRules()
        groups = biomes[pool.biome].groups
        if pool.group in groups:
            raise ValidationError.from_exception_data(_LegacyConfig.__name__, [{
                "type": "value_error", "loc": ("pools", index, "group"), "input": pool.group,
                "ctx": {"error": ValueError("Only one explicit rule is allowed per biome and pool.")},
            }])
        replacement: Policy = default_replacement
        if pool.replacement_group == "none":
            replacement = Replacement.NONE
        elif pool.replacement_group:
            replacement = FromGroup(group=pool.replacement_group)
        groups[pool.group] = Scope(entities=dict(pool.enemies), replacement=replacement)
    return SpawnConfig(version=2, families=families, biomes=biomes)


def load_spawn_abundance(directory: Path) -> SpawnConfig:
    contents = SPAWN_ABUNDANCE_MOD.read_configuration(directory)
    if contents is None:
        return SpawnConfig(version=2)
    data = decode_config(contents)
    if not isinstance(data, dict) or "version" in data:
        return SpawnConfig.model_validate(data)
    # The unversioned format used an omitted replacement for explicit no-spawn.
    controls = _LegacyConfig.model_validate(data)
    return migrate_pools(controls.abundance, controls.pools, default_replacement=Replacement.NONE)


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
    groups: dict[tuple[SpawnBiome, str], list[str]] = {}
    for spawn in catalogue.spawners:
        groups.setdefault((spawn.biome, spawn.group), []).append(spawn.id)
    pools = tuple(
        OutdoorPool(
            biome=biome, group=group, spawners=tuple(ids),
            enemies=tuple(name for name in catalogue.groups[group] if name != "none"),
        )
        for (biome, group), ids in groups.items()
    )
    return pools, tuple(sorted(name for name in catalogue.groups if name != "none"))


def spawn_pools_field(directory: Path) -> SpawnPoolsField:
    unavailable = None
    revision = None
    configuration: SpawnConfig | None = None
    families: dict[str, tuple[str, ...]] = {}
    try:
        configuration = load_spawn_abundance(directory)
        revision = spawn_catalogue_revision(directory)
        pools, replacements = _installed_pools(directory, revision)
        families = available_families(configuration, {name for pool in pools for name in pool.enemies})
    except (OSError, ValueError, ET.ParseError):
        pools, replacements = (), ()
        unavailable = (
            "Cannot load Spawn Abundance. Check spawn-abundance.json."
            if configuration is None
            else "Cannot load the outdoor groups. Check the game files and spawn rules."
        )
    value = configuration or SpawnConfig(version=2)
    if any(
        (rule if isinstance(rule, int) else rule.percent or 0) > MAX_SAFE_INTEGER
        for scope in value.scopes()
        for rule in (*scope.entities.values(), *scope.families.values())
    ):
        value = SpawnConfig(version=2)
        unavailable = "A weight exceeds the editor limit. Edit spawn-abundance.json."
    return SpawnPoolsField(
        key=SPAWN_POOLS_KEY, label=SPAWN_ABUNDANCE_MOD.label, group_label=SevenDaysSettingGroup.SPAWNING.value,
        source_label=SPAWN_ABUNDANCE_MOD.label,
        description="Set outdoor spawn weights. Restart the server to apply changes.",
        permission_level=_SPAWN_ACCESS.name, shape=SettingShape(kind="object"),
        value=value,
        pools=pools, replacements=replacements, families=families, unavailable=unavailable,
        source_revision=configuration_revision(configuration, revision) if configuration else "",
    )


def spawn_abundance_files(directory: Path, configuration: SpawnConfig) -> dict[Path, bytes]:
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
            raise SettingValidationError.structured(SPAWN_POOLS_KEY, str(error), *error.path) from None
        except ValueError as error:
            raise SettingValidationError.structured(SPAWN_POOLS_KEY, str(error)) from None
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
