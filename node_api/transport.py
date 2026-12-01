"""Reusable annotations for strict node transport fields."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, Protocol, Self, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    GetCoreSchemaHandler,
    GetPydanticSchema,
    PlainSerializer,
    PlainValidator,
    SerializerFunctionWrapHandler,
    WrapSerializer,
)
from pydantic_core import core_schema

from _security import Power_Level
from apps._node_api import power_level


class MappingContract(Protocol):
    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> Self: ...

    def to_mapping(self) -> Mapping[str, object]: ...


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must contain non-whitespace characters.")
    return value


def _sequence(value: object) -> list[object] | tuple[object, ...]:
    if not isinstance(value, list | tuple):
        raise ValueError("Value must be a list or tuple.")
    return cast(list[object] | tuple[object, ...], value)


def _mapping_object(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("Value must be an object.")
    return cast(Mapping[str, object], value)


def _mapping_schema(
    source: type[MappingContract], _handler: GetCoreSchemaHandler
) -> core_schema.CoreSchema:
    """Reuse a nested contract's parser and serializer without revalidating it."""

    def decode(value: object) -> MappingContract:
        return source.from_mapping(_mapping_object(value))

    def encode(value: MappingContract) -> Mapping[str, object]:
        return value.to_mapping()

    return core_schema.no_info_plain_validator_function(
        decode,
        serialization=core_schema.plain_serializer_function_ser_schema(encode),
    )


def _json_model(value: BaseModel) -> dict[str, object]:
    return value.model_dump(mode="json")


def _record_list(
    value: tuple[object, ...], handler: SerializerFunctionWrapHandler
) -> list[object]:
    return list(cast(Iterable[object], handler(value)))


def _power_level(value: object) -> Power_Level:
    return power_level({"level": value}, "level", default=Power_Level.sudo)


def _power_level_name(value: Power_Level) -> str:
    return value.name


type NodeString = Annotated[str, Field(strict=True, min_length=1)]
type NodeNonBlankString = Annotated[NodeString, AfterValidator(_nonblank)]
type NodeTuple[T] = Annotated[tuple[T, ...], BeforeValidator(_sequence)]
type NodeRecords[T] = Annotated[NodeTuple[T], WrapSerializer(_record_list)]
type NodeMapping[T: MappingContract] = Annotated[T, GetPydanticSchema(_mapping_schema)]
type NodeJsonModel[T: BaseModel] = Annotated[
    T, BeforeValidator(_mapping_object), PlainSerializer(_json_model)
]
type NodePowerLevel = Annotated[
    Power_Level, PlainValidator(_power_level), PlainSerializer(_power_level_name)
]
