"""Portable, versioned rules for the outdoor spawn generator."""

from collections.abc import Iterator
from enum import StrEnum
import json
import re
from typing import Annotated, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_GAME_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_NAME_LENGTH = 128
GameName = Annotated[str, Field(strict=True, pattern=_GAME_NAME.pattern, max_length=_MAX_NAME_LENGTH)]
DEFAULT_ABUNDANCE = 100
Percentage = Annotated[int, Field(strict=True, ge=0)]


def valid_game_name(name: str) -> bool:
    """Keep XML identifiers addressable by the same selectors as the JSON and editor."""
    return len(name) <= _MAX_NAME_LENGTH and _GAME_NAME.fullmatch(name) is not None


def decode_config(contents: bytes) -> object:
    """Reject duplicate selectors before JSON decoding can discard a rule."""
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate Spawn Abundance key {key!r}.")
            result[key] = value
        return result

    try:
        return cast(object, json.loads(contents, object_pairs_hook=unique))
    except RecursionError as error:
        raise ValueError("Spawn Abundance configuration is nested too deeply.") from error


class SpawnBiome(StrEnum):
    FOREST = "pine_forest"
    BURNT_FOREST = "burnt_forest"
    DESERT = "desert"
    SNOW = "snow"
    WASTELAND = "wasteland"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Replacement(StrEnum):
    INHERIT = "inherit"
    NONE = "none"
    REDISTRIBUTE = "redistribute"
    STANDARD = "standard"


class FromGroup(_Model):
    group: GameName

    @field_validator("group")
    @classmethod
    def require_group(cls, group: str) -> str:
        if group == "none":
            raise ValueError('Use the "none" replacement policy for no spawn.')
        return group


type Policy = Replacement | FromGroup


class Rule(_Model):
    """Each omitted property inherits independently from the enclosing rule."""

    percent: Percentage | None = None
    replacement: Policy = Replacement.INHERIT

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.percent is None and self.replacement == Replacement.INHERIT:
            raise ValueError("Specify a percentage or a replacement.")
        return self


type Adjustment = Percentage | Rule


def require_entities[T](values: dict[str, T]) -> dict[str, T]:
    if "none" in values:
        raise ValueError("The no-spawn entry is not an enemy.")
    return values


class Scope(_Model):
    replacement: Policy = Replacement.INHERIT
    families: dict[GameName, Adjustment] = Field(default_factory=dict)
    entities: dict[GameName, Adjustment] = Field(default_factory=dict)

    _check_entities = field_validator("entities")(require_entities)


class BiomeRules(Scope):
    groups: dict[GameName, Scope] = Field(default_factory=dict)
    spawners: dict[GameName, Scope] = Field(default_factory=dict)


class SpawnConfig(Scope):
    version: Literal[2]
    custom_families: dict[GameName, Annotated[tuple[GameName, ...], Field(min_length=1)]] = Field(default_factory=dict)
    biomes: dict[SpawnBiome, BiomeRules] = Field(default_factory=dict)

    def scopes(self) -> Iterator[Scope]:
        yield self
        for biome in self.biomes.values():
            yield biome
            yield from biome.groups.values()
            yield from biome.spawners.values()

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Expected an integer configuration version.")
        return value

    @field_validator("custom_families")
    @classmethod
    def unique_members(cls, families: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        for family, members in families.items():
            if len(set(members)) != len(members):
                raise ValueError(f"Duplicate members in family {family}.")
        return families
