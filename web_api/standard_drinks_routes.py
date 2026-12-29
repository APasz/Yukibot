"""Account defaults and stateless standard-drink calculations for the browser."""

from dataclasses import dataclass

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError

from _async_utils import run_blocking
from standard_drink_definitions import STANDARD_DRINK_DEFINITIONS, StandardDrinkDefinition
from standard_drinks import (
    MAX_DRINK_EXPRESSION_LENGTH,
    MAX_DRINK_ROWS,
    InvalidFinalVolume,
    StandardDrinkCalculation,
    StandardDrinkRequest,
    calculate_standard_drinks,
    default_standard_drink_unit,
)

from .browser import STANDARD_DRINKS_PREFIX, BrowserFormRoute, ProfileUtilityBackend, calculation_access
from .user_settings_models import UserSettingsProfile


@dataclass(frozen=True, slots=True)
class StandardDrinksConfiguration:
    profile: UserSettingsProfile
    default_unit: str
    definitions: tuple[StandardDrinkDefinition, ...]
    max_rows: int
    max_expression_length: int


def create_standard_drinks_router(backend: ProfileUtilityBackend | None = None) -> APIRouter:
    router = APIRouter(prefix=STANDARD_DRINKS_PREFIX, tags=["standard-drinks"], route_class=BrowserFormRoute)

    @router.get("/config", operation_id="standard_drinks_configuration")
    async def configuration(request: Request) -> StandardDrinksConfiguration:
        if backend is None:
            raise RuntimeError("Standard drinks backend is not configured.")
        profile = await run_blocking(backend.utility_profile, request)
        return StandardDrinksConfiguration(
            profile=profile,
            default_unit=default_standard_drink_unit(profile.values.country),
            definitions=STANDARD_DRINK_DEFINITIONS,
            max_rows=MAX_DRINK_ROWS,
            max_expression_length=MAX_DRINK_EXPRESSION_LENGTH,
        )

    @router.post(
        "/calculate", operation_id="calculate_standard_drinks", dependencies=[Depends(calculation_access(backend))]
    )
    async def calculate(payload: StandardDrinkRequest) -> StandardDrinkCalculation:
        try:
            return calculate_standard_drinks(payload)
        except InvalidFinalVolume as error:
            raise RequestValidationError(
                [{"loc": ("body", "final_volume_millilitres"), "type": "value_error", "msg": str(error)}]
            ) from error

    return router
