"""Guest currency comparisons and explicitly requested, quota-limited pair quotes."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, Field

from _async_utils import run_blocking
from currency_amounts import MAX_CURRENCY_EXPRESSION_LENGTH, CurrencyAmount, format_currency_amount, parse_currency_amount
from currency_definitions import CURRENCY_DEFINITIONS, Currency, CurrencyRateProvider, default_currency

from .browser import CURRENCY_PREFIX, BrowserFormRoute, ProfileUtilityBackend, calculation_access
from .user_settings_models import UserSettingsProfile

if TYPE_CHECKING:
    from currency_conversion import CurrencyConversionBatch


def _parse_amount(value: object) -> CurrencyAmount:
    if not isinstance(value, str):
        raise ValueError("Enter a currency amount as text.")
    return parse_currency_amount(value)


class CurrencyRequest(BaseModel, extra="forbid", frozen=True):
    source: Currency
    amount: Annotated[CurrencyAmount, BeforeValidator(
        _parse_amount, json_schema_input_type=Annotated[str, Field(max_length=MAX_CURRENCY_EXPRESSION_LENGTH)],
    )]


class CurrencyQuoteRequest(CurrencyRequest, frozen=True):
    target: Currency


@dataclass(frozen=True, slots=True)
class CurrencyOption:
    code: Currency
    name: str
    symbol: str


_OPTIONS = tuple(
    CurrencyOption(code, definition.display_name, definition.symbol)
    for code, definition in CURRENCY_DEFINITIONS.items()
)


@dataclass(frozen=True, slots=True)
class CurrencyRow:
    code: Currency
    per_unit: str
    amount: str


@dataclass(frozen=True, slots=True)
class CurrencyRateSource:
    provider: CurrencyRateProvider
    as_of: date | None
    stale_days: int | None

    @classmethod
    def from_batch(cls, batch: CurrencyConversionBatch) -> CurrencyRateSource | None:
        if batch.provider is None:
            return None
        days = batch.age.days if batch.is_stale and batch.age is not None else None
        return cls(batch.provider, batch.as_of, days)


@dataclass(frozen=True, slots=True)
class CurrencyQuote:
    amount: str
    rate: CurrencyRateSource | None


@dataclass(frozen=True, slots=True)
class CurrencyComparison:
    total: str
    adjusted: bool
    rate: CurrencyRateSource | None
    needs_backup: bool
    rows: tuple[CurrencyRow, ...]


@dataclass(frozen=True, slots=True)
class CurrencyConfiguration:
    profile: UserSettingsProfile
    default_source: Currency
    default_amount: str
    currencies: tuple[CurrencyOption, ...]
    max_expression_length: int
    daily_call_limit: int
    quote_hours: int
    refresh_required: bool
    cached: CurrencyComparison | None


def _comparison(source: Currency, parsed: CurrencyAmount, batch: CurrencyConversionBatch | None) -> CurrencyComparison:
    total = format_currency_amount(parsed.amount)
    adjusted = parsed.expression is not None
    if batch is None:
        return CurrencyComparison(total=total, adjusted=adjusted, rate=None, needs_backup=True, rows=())
    if batch.provider is None or batch.as_of is None or batch.age is None:
        raise ValueError("A currency comparison requires dated reference rates.")
    return CurrencyComparison(
        total=total,
        adjusted=adjusted,
        rate=CurrencyRateSource.from_batch(batch),
        needs_backup=batch.is_stale,
        rows=tuple(
            CurrencyRow(code, f"{converted / parsed.amount:,.6f}", format_currency_amount(converted))
            for code, converted in batch.amounts.items() if code is not source
        ),
    )


def create_currency_router(backend: ProfileUtilityBackend | None = None) -> APIRouter:
    router = APIRouter(prefix=CURRENCY_PREFIX, tags=["currency"], route_class=BrowserFormRoute)
    access = [Depends(calculation_access(backend))]

    @router.get("/config", operation_id="currency_configuration")
    async def configuration(request: Request) -> CurrencyConfiguration:
        # Schema export must not initialise a bot profile or its authority cache.
        from currency_conversion import cached_conversion_batch, reference_rates
        from currency_fallback import DAILY_CALL_LIMIT, QUOTE_HOURS

        if backend is None:
            raise RuntimeError("Currency backend is not configured.")
        profile = await run_blocking(backend.utility_profile, request)
        source = default_currency(profile.values.country)
        initial = CurrencyAmount(Decimal(1), None)
        batch = cached_conversion_batch(amount=initial.amount, src=source)
        refresh_required = reference_rates.refresh_required
        return CurrencyConfiguration(
            profile=profile,
            default_source=source,
            default_amount=str(initial.amount),
            currencies=_OPTIONS,
            max_expression_length=MAX_CURRENCY_EXPRESSION_LENGTH,
            daily_call_limit=DAILY_CALL_LIMIT,
            quote_hours=QUOTE_HOURS,
            refresh_required=refresh_required,
            cached=_comparison(source, initial, batch) if batch or not refresh_required else None,
        )

    @router.post("/calculate", operation_id="calculate_currency", dependencies=access)
    async def calculate(payload: CurrencyRequest) -> CurrencyComparison:
        from currency_conversion import convert_currency

        batch = await convert_currency(amount=payload.amount.amount, src=payload.source)
        return _comparison(payload.source, payload.amount, batch)

    @router.post("/quote", operation_id="currency_backup_quote", dependencies=access)
    async def quote(payload: CurrencyQuoteRequest) -> CurrencyQuote:
        from currency_conversion import convert_currency

        try:
            batch = await convert_currency(
                amount=payload.amount.amount, src=payload.source, dst=payload.target, use_backup=True,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error
        if batch is None:
            raise HTTPException(503, "No backup rate is available.")
        return CurrencyQuote(
            amount=format_currency_amount(batch.amounts[payload.target]), rate=CurrencyRateSource.from_batch(batch),
        )

    return router
