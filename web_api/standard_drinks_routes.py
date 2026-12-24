"""Account defaults and stateless standard-drink calculations for the browser."""

from dataclasses import dataclass
from typing import Protocol

from fastapi import APIRouter, Depends, Request

from _async_utils import run_blocking
from country import Country
from standard_drink_definitions import STANDARD_DRINK_DEFINITIONS, StandardDrinkDefinition
from standard_drinks import (
    MAX_DRINK_EXPRESSION_LENGTH,
    MAX_DRINK_ROWS,
    StandardDrinkCalculation,
    StandardDrinkRequest,
    calculate_standard_drinks,
    default_standard_drink_unit,
)

from .browser import STANDARD_DRINKS_PREFIX, BrowserFormRoute, require_same_origin


@dataclass(frozen=True, slots=True)
class StandardDrinksConfiguration:
    default_unit: str
    definitions: tuple[StandardDrinkDefinition, ...]
    max_rows: int
    max_expression_length: int


class StandardDrinksBackend(Protocol):
    def authorize_utility(self, request: Request) -> object: ...
    def utility_country(self, request: Request) -> Country | None: ...


def create_standard_drinks_router(backend: StandardDrinksBackend | None = None) -> APIRouter:
    router = APIRouter(prefix=STANDARD_DRINKS_PREFIX, tags=["standard-drinks"], route_class=BrowserFormRoute)

    def service() -> StandardDrinksBackend:
        if backend is None:
            raise RuntimeError("Standard drinks backend is not configured.")
        return backend

    @router.get("/config", operation_id="standard_drinks_configuration")
    async def configuration(request: Request) -> StandardDrinksConfiguration:
        country = await run_blocking(service().utility_country, request)
        return StandardDrinksConfiguration(
            default_unit=default_standard_drink_unit(country),
            definitions=STANDARD_DRINK_DEFINITIONS,
            max_rows=MAX_DRINK_ROWS,
            max_expression_length=MAX_DRINK_EXPRESSION_LENGTH,
        )

    async def authorize_calculation(request: Request) -> None:
        require_same_origin(request)
        await run_blocking(service().authorize_utility, request)

    @router.post(
        "/calculate", operation_id="calculate_standard_drinks", dependencies=[Depends(authorize_calculation)]
    )
    async def calculate(payload: StandardDrinkRequest) -> StandardDrinkCalculation:
        return calculate_standard_drinks(payload)

    return router
