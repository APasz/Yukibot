"""Account defaults and stateless Discord timestamp calculations."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from _async_utils import run_blocking
from discord_time import (
    MAX_TIME_INPUT_LENGTH,
    ROUNDING_LABELS,
    TIMESTAMP_FORMATS,
    InvalidDefaultTimezone,
    RoundingUnit,
    TimeInputKind,
    TimeInputMode,
    TimestampFormat,
    TimestampStyle,
    resolve_time,
)
from timezones import MAX_TIMEZONE_LENGTH, timezone_name

from .browser import DISCORD_TIME_PREFIX, BrowserFormRoute, ProfileUtilityBackend, calculation_access
from .user_settings_models import UserSettingsProfile


@dataclass(frozen=True, slots=True)
class DiscordTimeConfiguration:
    profile: UserSettingsProfile
    formats: tuple[TimestampFormat, ...]
    rounding_units: dict[RoundingUnit, str]
    max_input_length: int


class DiscordTimeRequest(BaseModel, extra="forbid", frozen=True):
    mode: TimeInputMode
    value: Annotated[str, Field(max_length=MAX_TIME_INPUT_LENGTH)]
    timezone_name: Annotated[str, Field(max_length=MAX_TIMEZONE_LENGTH)]
    rounding_unit: RoundingUnit | None = None
    reference: AwareDatetime | None = None

    @field_validator("reference", mode="before")
    @classmethod
    def _datetime_reference(cls, value: object) -> object:
        # AwareDatetime also accepts numbers and numeric strings as Unix timestamps.
        if value is None or isinstance(value, datetime) or (isinstance(value, str) and ":" in value):
            return value
        raise ValueError("Reference must be a date and time with an explicit UTC offset.")


@dataclass(frozen=True, slots=True)
class DiscordTimeResult:
    reference: datetime
    reference_date: date
    next_midnight: int | None
    local_time: str
    timezone_name: str
    timezone_code: str
    input_kind: TimeInputKind
    epoch: int
    tokens: dict[TimestampStyle, str]


def create_discord_time_router(backend: ProfileUtilityBackend | None = None) -> APIRouter:
    router = APIRouter(prefix=DISCORD_TIME_PREFIX, tags=["discord-time"], route_class=BrowserFormRoute)

    @router.get("/config", operation_id="discord_time_configuration")
    async def configuration(request: Request) -> DiscordTimeConfiguration:
        if backend is None:
            raise RuntimeError("Discord Time backend is not configured.")
        profile = await run_blocking(backend.utility_profile, request)
        return DiscordTimeConfiguration(
            profile=profile,
            formats=TIMESTAMP_FORMATS,
            rounding_units=ROUNDING_LABELS,
            max_input_length=MAX_TIME_INPUT_LENGTH,
        )

    @router.post("/calculate", operation_id="calculate_discord_time", dependencies=[Depends(calculation_access(backend))])
    async def calculate(payload: DiscordTimeRequest) -> DiscordTimeResult:
        reference = payload.reference or datetime.now(UTC)
        try:
            resolved = resolve_time(
                payload.value, mode=payload.mode, zone=payload.timezone_name,
                reference=reference, rounding=payload.rounding_unit,
            )
            target = resolved.target
            reference_date = reference.astimezone(target.tzinfo).date()
            next_midnight = None
            if reference_date < date.max:
                tomorrow = reference_date + timedelta(days=1)
                next_midnight = int(datetime.combine(tomorrow, time.min, tzinfo=target.tzinfo).timestamp())
        except OverflowError as error:
            raise HTTPException(422, "Reference is outside the supported date range.") from error
        except InvalidDefaultTimezone as error:
            raise RequestValidationError([
                {"loc": ("body", "timezone_name"), "type": "value_error", "msg": str(error)},
            ]) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        epoch = int(target.timestamp())
        name = timezone_name(target.tzinfo)
        return DiscordTimeResult(
            reference=reference,
            reference_date=reference_date,
            next_midnight=next_midnight,
            # The default serializer truncates historical IANA offsets containing seconds.
            local_time=target.isoformat(),
            timezone_name=name,
            timezone_code=target.tzname() or name,
            input_kind=resolved.kind,
            epoch=epoch,
            tokens={style: style.token(epoch) for style in TimestampStyle},
        )

    return router
