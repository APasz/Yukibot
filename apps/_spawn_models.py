"""Wire types shared by the outdoor pool editor and the 7D2D adapter."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from _json_data import MAX_SAFE_INTEGER
from apps._setting_metadata import SettingValidationError
from apps._structured_settings import SettingChange, StructuredFieldBase
from spawn_abundance.models import GameName, Percentage, SpawnBiome as SpawnBiome, SpawnConfig, require_entities

_EditorPercentage = Annotated[Percentage, Field(le=MAX_SAFE_INTEGER)]


class SpawnAbundanceKey(StrEnum):
    CHUCK = "ChuckAbundance"
    RANCHER = "RancherAbundance"


class SpawnPoolRule(BaseModel):
    """Legacy group overrides from unversioned settings files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    replacement_group: GameName | None = None
    enemies: Annotated[dict[GameName, _EditorPercentage], Field(min_length=1)]

    @field_validator("enemies")
    @classmethod
    def validate_enemies(cls, enemies: dict[str, int]) -> dict[str, int]:
        return dict(sorted(require_entities(enemies).items()))


class OutdoorPool(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    enemies: tuple[GameName, ...]
    spawners: tuple[GameName, ...]


class SpawnPoolsField(StructuredFieldBase):
    renderer: Literal["spawn-pools"] = "spawn-pools"
    value: SpawnConfig
    pools: tuple[OutdoorPool, ...]
    replacements: tuple[GameName, ...]
    families: dict[GameName, tuple[GameName, ...]]

    def parse_change(self, change: SettingChange) -> SpawnConfig:
        if self.unavailable:
            raise ValueError(self.unavailable)
        if change.op != "set":
            raise SettingValidationError.structured(self.key, "Set the spawn rules to clear overrides.")
        try:
            config = SpawnConfig.model_validate(change.value)
        except ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            raise SettingValidationError.structured(self.key, issue["msg"], *issue["loc"]) from None
        if config.custom_families != self.value.custom_families:
            raise SettingValidationError.structured(self.key, "Edit family membership in spawn-abundance.json.")
        return config
