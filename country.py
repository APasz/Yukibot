"""Supported country identities shared by configuration and browser contracts."""

from enum import StrEnum


class Country(StrEnum):
    AUSTRALIA = "AU"
    BELGIUM = "BE"
    DENMARK = "DK"
    FINLAND = "FI"
    FRANCE = "FR"
    GERMANY = "DE"
    HUNGARY = "HU"
    IRELAND = "IE"
    JAPAN = "JP"
    NETHERLANDS = "NL"
    NORWAY = "NO"
    SWEDEN = "SE"
    SWITZERLAND = "CH"
    UNITED_KINGDOM = "GB"
    UNITED_STATES = "US"

    @classmethod
    def _missing_(cls, value: object) -> "Country | None":
        """Accept the legacy United Kingdom code while persisting ISO 3166-1 values."""
        if value == "UK":
            return cls.UNITED_KINGDOM
        return None

    @property
    def display_name(self) -> str:
        match self:
            case Country.AUSTRALIA:
                return "Australia"
            case Country.BELGIUM:
                return "Belgium"
            case Country.DENMARK:
                return "Denmark"
            case Country.FINLAND:
                return "Finland"
            case Country.FRANCE:
                return "France"
            case Country.GERMANY:
                return "Germany"
            case Country.HUNGARY:
                return "Hungary"
            case Country.IRELAND:
                return "Ireland"
            case Country.JAPAN:
                return "Japan"
            case Country.NETHERLANDS:
                return "Netherlands"
            case Country.NORWAY:
                return "Norway"
            case Country.SWEDEN:
                return "Sweden"
            case Country.SWITZERLAND:
                return "Switzerland"
            case Country.UNITED_KINGDOM:
                return "United Kingdom"
            case Country.UNITED_STATES:
                return "United States"
