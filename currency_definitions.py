"""Currency identities, input aliases and regional defaults shared by Discord and the dashboard."""

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum

from country import Country


class CurrencyRateProvider(StrEnum):
    ECB = "ECB"
    FRANKFURTER = "Frankfurter"
    EXCHANGE_RATE_HOST = "exchangerate.host"


class Currency(StrEnum):
    AUD = "AUD"
    CHF = "CHF"
    DKK = "DKK"
    EUR = "EUR"
    GBP = "GBP"
    HUF = "HUF"
    JPY = "JPY"
    NOK = "NOK"
    SEK = "SEK"
    USD = "USD"

    @property
    def symbol(self) -> str:
        return CURRENCY_DEFINITIONS[self].symbol


@dataclass(frozen=True, slots=True)
class CurrencyDefinition:
    display_name: str
    symbol: str
    countries: tuple[Country, ...]
    aliases: tuple[str, ...] = ()


CURRENCY_DEFINITIONS = {
    Currency.AUD: CurrencyDefinition("Australian dollar", "A$", (Country.AUSTRALIA,), ("$A", "AU$", "$AU", "AUD$", "$AUD")),
    Currency.CHF: CurrencyDefinition("Swiss franc", "CHF", (Country.SWITZERLAND,), ("SFR", "FR")),
    Currency.DKK: CurrencyDefinition("Danish krone", "kr", (Country.DENMARK,)),
    Currency.EUR: CurrencyDefinition(
        "Euro",
        "€",
        (Country.BELGIUM, Country.FINLAND, Country.FRANCE, Country.GERMANY, Country.IRELAND, Country.NETHERLANDS),
        ("EURO",),
    ),
    Currency.GBP: CurrencyDefinition("British pound", "£", (Country.UNITED_KINGDOM,)),
    Currency.HUF: CurrencyDefinition("Hungarian forint", "Ft", (Country.HUNGARY,)),
    Currency.JPY: CurrencyDefinition("Japanese yen", "¥", (Country.JAPAN,), ("YEN",)),
    Currency.NOK: CurrencyDefinition("Norwegian krone", "kr", (Country.NORWAY,)),
    Currency.SEK: CurrencyDefinition("Swedish krona", "kr", (Country.SWEDEN,)),
    Currency.USD: CurrencyDefinition("US dollar", "$", (Country.UNITED_STATES,), ("US$", "$US", "$USD", "USD$")),
}


# Shared display symbols such as "kr" cannot identify an input currency.
_SYMBOL_COUNTS = Counter(currency.symbol.upper() for currency in Currency)
SUPPORTED_CURRENCY: dict[Currency, frozenset[str]] = {
    currency: frozenset((currency.name, *definition.aliases))
    | ({currency.symbol} if _SYMBOL_COUNTS[currency.symbol.upper()] == 1 else set())
    for currency, definition in CURRENCY_DEFINITIONS.items()
}


def _currency_indexes() -> tuple[dict[str, Currency], dict[Country, Currency]]:
    aliases: dict[str, Currency] = {}
    countries: dict[Country, Currency] = {}
    for currency in Currency:
        definition = CURRENCY_DEFINITIONS[currency]
        for country in definition.countries:
            if country in countries:
                raise ValueError(f"Multiple default currencies for {country.name}.")
            countries[country] = currency
        for alias in SUPPORTED_CURRENCY[currency]:
            key = alias.upper()
            if not key or key in aliases:
                raise ValueError(f"Invalid or duplicate currency alias: {alias!r}")
            aliases[key] = currency

    return aliases, countries


CURRENCY_MAP, CURRENCY_COUNTRIES = _currency_indexes()


def default_currency(country: Country | None) -> Currency:
    return CURRENCY_COUNTRIES.get(country, Currency.AUD) if country is not None else Currency.AUD
