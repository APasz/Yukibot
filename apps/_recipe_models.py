"""Minecraft recipe book, item registry and shared editor contracts."""

import re
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, Field, StrictBool, StrictFloat, StrictInt, field_validator, model_validator

from ._config_models import ConfigModel, ConfigRevision

RECIPES_ROUTE: Final = "/minecraft/recipes"
ITEMS_SUFFIX: Final = "/items"
ITEM_ICON_SUFFIX: Final = "/item-icon"
SCHEMA_VERSION: Final = 1
_GRID_SIZE = 3
_MAX_SLOTS = _GRID_SIZE**2

_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_RESOURCE_PATH = re.compile(r"[a-z0-9_./-]+")


def _namespace(raw: str) -> str:
    namespace = raw.strip().casefold()
    if namespace in {".", ".."} or not _NAMESPACE.fullmatch(namespace):
        raise ValueError("Expected a Minecraft namespace.")
    return namespace


def resource_id(raw: str) -> str:
    """Normalise item, tag and recipe identifiers before using them as paths or script data."""
    namespace, _, path = raw.strip().casefold().partition(":")
    if not _RESOURCE_PATH.fullmatch(path) or namespace != namespace.strip():
        raise ValueError("Expected a namespaced Minecraft ID.")
    if any(segment in {"", ".", ".."} for segment in path.split("/")):
        raise ValueError("Minecraft ID contains an invalid resource path.")
    return f"{_namespace(namespace)}:{path}"


type ResourceId = Annotated[str, AfterValidator(resource_id)]
type StackCount = Annotated[StrictInt, Field(ge=1, le=64)]
type NonNegativeInt = Annotated[StrictInt, Field(ge=0)]
type SchemaVersion = Annotated[StrictInt, Field(ge=SCHEMA_VERSION, le=SCHEMA_VERSION)]


def _stack(resource: str, count: int) -> str:
    return resource if count == 1 else f"{count}x {resource}"


class RecipeKind(StrEnum):
    SHAPELESS = "shapeless"
    SHAPED = "shaped"
    SMELTING = "smelting"
    BLASTING = "blasting"
    SMOKING = "smoking"
    CAMPFIRE_COOKING = "campfire_cooking"
    STONECUTTING = "stonecutting"

    @property
    def type_id(self) -> str:
        prefix = "crafting_" if self in (RecipeKind.SHAPED, RecipeKind.SHAPELESS) else ""
        return f"minecraft:{prefix}{self.value}"


class RecipeIngredient(ConfigModel):
    kind: Literal["item", "tag"]
    id: ResourceId
    count: StackCount = 1

    @property
    def value(self) -> str:
        resource = f"#{self.id}" if self.kind == "tag" else self.id
        return _stack(resource, self.count)


def _single(ingredient: RecipeIngredient) -> RecipeIngredient:
    if ingredient.count != 1:
        raise ValueError("This ingredient must have a count of one.")
    return ingredient


type SingleIngredient = Annotated[RecipeIngredient, AfterValidator(_single)]


class RecipeOutput(ConfigModel):
    item: ResourceId
    count: StackCount = 1

    @property
    def value(self) -> str:
        return _stack(self.item, self.count)


class _Entry(ConfigModel):
    # Legacy books may lack IDs. Only the node assigns managed IDs on save.
    id: ResourceId | None = None


class ShapelessRecipe(_Entry):
    kind: Literal[RecipeKind.SHAPELESS]
    output: RecipeOutput
    ingredients: tuple[RecipeIngredient, ...] = Field(min_length=1, max_length=_MAX_SLOTS)

    @model_validator(mode="after")
    def _slots(self) -> Self:
        if sum(item.count for item in self.ingredients) > _MAX_SLOTS:
            raise ValueError(f"Shapeless recipes can use at most {_MAX_SLOTS} ingredient slots.")
        return self


class ShapedRecipe(_Entry):
    kind: Literal[RecipeKind.SHAPED]
    output: RecipeOutput
    pattern: tuple[Annotated[str, Field(min_length=1, max_length=_GRID_SIZE)], ...] = Field(min_length=1, max_length=_GRID_SIZE)
    key: dict[str, SingleIngredient]

    @model_validator(mode="after")
    def _symbols(self) -> Self:
        if len({len(row) for row in self.pattern}) != 1:
            raise ValueError("Shaped recipe rows must all have the same width.")
        symbols = set("".join(self.pattern)) - {" "}
        if not symbols:
            raise ValueError("Shaped recipes require at least one non-empty ingredient slot.")
        if missing := symbols - self.key.keys():
            raise ValueError(f"Shaped recipe pattern is missing key symbols: {', '.join(sorted(missing))}")
        if unused := self.key.keys() - symbols:
            raise ValueError(f"Shaped recipe key has unused symbols: {', '.join(sorted(unused))}")
        return self


class StonecuttingRecipe(_Entry):
    kind: Literal[RecipeKind.STONECUTTING]
    output: RecipeOutput
    ingredient: SingleIngredient


class CookingRecipe(_Entry):
    kind: Literal[RecipeKind.SMELTING, RecipeKind.BLASTING, RecipeKind.SMOKING, RecipeKind.CAMPFIRE_COOKING]
    output: RecipeOutput
    ingredient: SingleIngredient
    experience: Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)] | None = None
    cooking_time_ticks: NonNegativeInt | None = None


class RemovalFilter(ConfigModel):
    id: ResourceId | None = None
    output: SingleIngredient | None = None
    input: SingleIngredient | None = None
    recipe_type: RecipeKind | ResourceId | None = None
    mod: Annotated[str, AfterValidator(_namespace)] | None = None

    @model_validator(mode="after")
    def _conditions(self) -> Self:
        if not any((self.id, self.output, self.input, self.recipe_type, self.mod)):
            raise ValueError("Recipe removal filters require at least one condition.")
        return self

    @property
    def type_id(self) -> str | None:
        return self.recipe_type.type_id if isinstance(self.recipe_type, RecipeKind) else self.recipe_type


class RecipeRemoval(_Entry):
    kind: Literal["remove"]
    filter: RemovalFilter


type RecipeMutation = Annotated[
    ShapelessRecipe | ShapedRecipe | StonecuttingRecipe | CookingRecipe | RecipeRemoval,
    Field(discriminator="kind"),
]


class RecipeBook(ConfigModel):
    schema_version: SchemaVersion
    mutations: tuple[RecipeMutation, ...]


class ItemRegistry(ConfigModel):
    schema_version: SchemaVersion
    generated_at_epoch_ms: NonNegativeInt | None = None
    item_ids: tuple[ResourceId, ...]
    # Early snapshots predate block classification. An empty classified set is different.
    block_item_ids: tuple[ResourceId, ...] | None = None

    @field_validator("item_ids", "block_item_ids")
    @classmethod
    def _ordered(cls, ids: tuple[str, ...] | None) -> tuple[str, ...] | None:
        # KubeJS emits unique, sorted IDs. Avoid rebuilding that list at each hop.
        if ids is None or all(a < b for a, b in pairwise(ids)):
            return ids
        return tuple(sorted(set(ids)))

    @model_validator(mode="after")
    def _blocks(self) -> Self:
        if self.block_item_ids and not set(self.block_item_ids).issubset(self.item_ids):
            raise ValueError("Block item IDs must also exist in the item registry.")
        return self


class ItemRegistryState(ConfigModel):
    app_name: str
    snapshot: ItemRegistry | None


class RecipeAddon(StrEnum):
    CREATE = "KubeJS Create"
    IMMERSIVE_ENGINEERING = "KubeJS Immersive Engineering"


class RecipeUnificationMode(StrEnum):
    DISABLED = "disabled"
    EXPECTED_PRESENT = "expected_present"


class RecipeState(ConfigModel):
    app_name: str
    book: RecipeBook
    revision: ConfigRevision
    addons: tuple[RecipeAddon, ...]
    unification_mode: RecipeUnificationMode
    can_edit: StrictBool
    can_delete: StrictBool
    warning: str | None = None


class _Selection(ConfigModel):
    expected_revision: ConfigRevision


class AddRecipe(_Selection):
    action: Literal["add"]
    mutation: RecipeMutation


class ReplaceRecipe(_Selection):
    action: Literal["replace"]
    index: NonNegativeInt
    mutation: RecipeMutation


class DeleteRecipe(_Selection):
    action: Literal["delete"]
    index: NonNegativeInt


type RecipeEdit = Annotated[AddRecipe | ReplaceRecipe | DeleteRecipe, Field(discriminator="action")]
