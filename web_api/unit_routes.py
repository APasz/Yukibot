"""Authenticated catalogue and stateless measurement calculations for the browser."""

from dataclasses import dataclass
from fractions import Fraction
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, BeforeValidator, Field

from _async_utils import run_blocking
from unit_amounts import (
    DEFAULT_SIGNIFICANT_FIGURES,
    DEFAULT_UNIT_AMOUNT,
    MAX_SIGNIFICANT_FIGURES,
    MAX_UNIT_EXPONENT,
    MAX_UNIT_EXPRESSION_LENGTH,
    parse_unit_amount,
    unit_copy_value,
)
from unit_conversion import convert_unit_category
from unit_definitions import DEFAULT_UNIT_CATEGORY, UnitCategory, UnitSystem, unit_definition, units_for_category
from user_preferences import SignificantFigures, UnitCode

from .browser import UNITS_PREFIX, BrowserFormRoute, ProfileUtilityBackend, calculation_access
from .user_settings_models import UserSettingsProfile


@dataclass(frozen=True, slots=True)
class UnitOption:
    code: str
    name: str
    symbol: str
    system: UnitSystem


@dataclass(frozen=True, slots=True)
class UnitCategoryOption:
    category: UnitCategory
    name: str
    default_source: str
    units: tuple[UnitOption, ...]


_CATEGORIES = tuple(
    UnitCategoryOption(
        category,
        category.display_name,
        category.default_source,
        tuple(UnitOption(unit.code, unit.name, unit.symbol, unit.system) for unit in units_for_category(category)),
    )
    for category in UnitCategory
)
_SYSTEMS = {system: system.display_name for system in UnitSystem}


@dataclass(frozen=True, slots=True)
class UnitConfiguration:
    profile: UserSettingsProfile
    categories: tuple[UnitCategoryOption, ...]
    systems: dict[UnitSystem, str]
    default_category: UnitCategory
    default_amount: str
    default_significant_figures: int
    max_significant_figures: int
    max_expression_length: int
    max_exponent: int


class UnitRequest(BaseModel, extra="forbid", frozen=True):
    category: UnitCategory
    source: UnitCode
    amount: Annotated[
        Fraction,
        BeforeValidator(
            parse_unit_amount,
            json_schema_input_type=Annotated[str, Field(max_length=MAX_UNIT_EXPRESSION_LENGTH)],
        ),
    ]
    significant_figures: SignificantFigures = DEFAULT_SIGNIFICANT_FIGURES


@dataclass(frozen=True, slots=True)
class UnitRow:
    code: str
    amount: str
    copy_value: str | None


@dataclass(frozen=True, slots=True)
class UnitCalculation:
    total: str
    rows: tuple[UnitRow, ...]


def create_unit_router(backend: ProfileUtilityBackend | None = None) -> APIRouter:
    router = APIRouter(prefix=UNITS_PREFIX, tags=["units"], route_class=BrowserFormRoute)

    @router.get("/config", operation_id="unit_configuration")
    async def configuration(request: Request) -> UnitConfiguration:
        if backend is None:
            raise RuntimeError("Unit converter backend is not configured.")
        profile = await run_blocking(backend.utility_profile, request)
        return UnitConfiguration(
            profile=profile,
            categories=_CATEGORIES,
            systems=_SYSTEMS,
            default_category=DEFAULT_UNIT_CATEGORY,
            default_amount=DEFAULT_UNIT_AMOUNT,
            default_significant_figures=DEFAULT_SIGNIFICANT_FIGURES,
            max_significant_figures=MAX_SIGNIFICANT_FIGURES,
            max_expression_length=MAX_UNIT_EXPRESSION_LENGTH,
            max_exponent=MAX_UNIT_EXPONENT,
        )

    @router.post("/calculate", operation_id="calculate_units", dependencies=[Depends(calculation_access(backend))])
    async def calculate(payload: UnitRequest) -> UnitCalculation:
        try:
            source = unit_definition(category=payload.category, code=payload.source)
        except ValueError as error:
            raise RequestValidationError(
                [{"loc": ("body", "source"), "type": "value_error", "msg": str(error)}]
            ) from error
        total = unit_copy_value(payload.amount)
        conversions = convert_unit_category(amount=payload.amount, source=source)
        return UnitCalculation(
            total=total,
            rows=tuple(
                UnitRow(
                    row.target.code,
                    row.display_amount(payload.significant_figures),
                    total if row.target is source else row.copy_value(),
                )
                for row in conversions
            ),
        )

    return router
