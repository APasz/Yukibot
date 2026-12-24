"""Measurement catalogue with exact ratios, offsets and category defaults."""

from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Final


class UnitCategory(StrEnum):
    """A group of units that can be converted to one another."""

    LENGTH = "length"
    AREA = "area"
    VOLUME = "volume"
    MASS = "mass"
    TEMPERATURE = "temperature"
    SPEED = "speed"
    TIME = "time"
    PRESSURE = "pressure"
    ENERGY = "energy"
    POWER = "power"
    DATA = "data"
    ANGLE = "angle"
    FREQUENCY = "frequency"
    FUEL_ECONOMY = "fuel_economy"
    DATA_RATE = "data_rate"
    ACCELERATION = "acceleration"
    FORCE = "force"
    TORQUE = "torque"
    DENSITY = "density"

    @property
    def display_name(self) -> str:
        return self.value.replace("_", " ").capitalize()

    @property
    def default_source(self) -> str:
        return _DEFAULT_SOURCES[self]


class UnitSystem(StrEnum):
    """The convention a unit belongs to, for concise user-facing labels."""

    SI = "si"
    METRIC = "metric"
    US_CUSTOMARY = "us_customary"
    IMPERIAL = "imperial"
    AUSTRALIAN = "australian"
    US_SURVEY = "us_survey"
    INTERNATIONAL = "international"
    ASTRONOMICAL = "astronomical"
    SCIENTIFIC = "scientific"
    COMPUTING = "computing"
    COMMON = "common"
    TROY = "troy"

    @property
    def display_name(self) -> str:
        return _UNIT_SYSTEM_DISPLAY_NAMES[self]


_ZERO = Fraction()


@dataclass(frozen=True, slots=True)
class UnitDefinition:
    """The amount in base units is value × scale + offset.

    Reciprocal units measure the inverse dimension, e.g. litres per kilometre
    instead of kilometres per litre. Invert only when crossing dimensions.
    """

    category: UnitCategory
    code: str
    name: str
    symbol: str
    system: UnitSystem
    scale: Fraction
    offset: Fraction = _ZERO
    reciprocal: bool = False

    def __post_init__(self) -> None:
        if not self.code or not self.name or not self.symbol:
            raise ValueError("Units need a code, name and symbol.")
        if self.scale <= 0:
            raise ValueError(f"{self.name} must have a positive conversion ratio.")
        if self.reciprocal and self.offset:
            raise ValueError("Reciprocal units cannot have an offset.")

    @property
    def display_name(self) -> str:
        return f"{self.name} ({self.symbol})"


DEFAULT_UNIT_CATEGORY = UnitCategory.LENGTH
_DEFAULT_SOURCES: Final = {
    UnitCategory.LENGTH: "m",
    UnitCategory.AREA: "m2",
    UnitCategory.VOLUME: "l",
    UnitCategory.MASS: "kg",
    UnitCategory.TEMPERATURE: "c",
    UnitCategory.SPEED: "km_h",
    UnitCategory.TIME: "s",
    UnitCategory.PRESSURE: "kpa",
    UnitCategory.ENERGY: "j",
    UnitCategory.POWER: "w",
    UnitCategory.DATA: "gb",
    UnitCategory.ANGLE: "deg",
    UnitCategory.FREQUENCY: "hz",
    UnitCategory.FUEL_ECONOMY: "l_100km",
    UnitCategory.DATA_RATE: "mbit_s",
    UnitCategory.ACCELERATION: "m_s2",
    UnitCategory.FORCE: "n",
    UnitCategory.TORQUE: "n_m",
    UnitCategory.DENSITY: "kg_m3",
}
_UNIT_SYSTEM_DISPLAY_NAMES: Final[dict[UnitSystem, str]] = {
    UnitSystem.SI: "SI",
    UnitSystem.METRIC: "Metric",
    UnitSystem.US_CUSTOMARY: "US customary",
    UnitSystem.IMPERIAL: "UK imperial",
    UnitSystem.AUSTRALIAN: "Australian",
    UnitSystem.US_SURVEY: "US survey",
    UnitSystem.INTERNATIONAL: "International",
    UnitSystem.ASTRONOMICAL: "Astronomical",
    UnitSystem.SCIENTIFIC: "Scientific",
    UnitSystem.COMPUTING: "Computing",
    UnitSystem.COMMON: "Common",
    UnitSystem.TROY: "Troy",
}


def _unit(
    category: UnitCategory,
    code: str,
    name: str,
    symbol: str,
    system: UnitSystem,
    scale: int | str | Fraction,
    *,
    offset: Fraction = _ZERO,
    reciprocal: bool = False,
) -> UnitDefinition:
    return UnitDefinition(category, code, name, symbol, system, Fraction(scale), offset, reciprocal)


_PI = Fraction("3.1415926535897932384626433832795028841971693993751")
_DEGREE = _PI / 180
_ARCMINUTE = _DEGREE / 60
_ARCSECOND = _ARCMINUTE / 60
_ASTRONOMICAL_UNIT = 149_597_870_700
_FOOT = Fraction("0.3048")
_INCH = _FOOT / 12
_YARD = 3 * _FOOT
_MILE = 5_280 * _FOOT
_NAUTICAL_MILE = 1_852
_HOUR = 3_600
_KM_H = Fraction(1_000, _HOUR)
_MPH = _MILE / _HOUR
_US_GALLON = Fraction("3.785411784")
_UK_GALLON = Fraction("4.54609")
_POUND_KG = Fraction("0.45359237")
_POUND_G = _POUND_KG * 1_000
_GRAIN = _POUND_G / 7_000
_GRAVITY = Fraction("9.80665")
_POUND_FORCE = _POUND_KG * _GRAVITY
_FOOT_POUND = _POUND_FORCE * _FOOT
_BTU = Fraction("1055.05585262")
_CELSIUS_ZERO = Fraction("273.15")
_RANKINE_SCALE = Fraction(5, 9)


def _data_units() -> tuple[UnitDefinition, ...]:
    """Use the same byte and bit scales for storage and transfer rates."""
    units: list[UnitDefinition] = []
    for prefix, name, symbol, factor, system in (
        ("", "", "", 1, UnitSystem.COMPUTING),
        ("k", "kilo", "k", 1_000, UnitSystem.SI),
        ("m", "mega", "M", 1_000**2, UnitSystem.SI),
        ("g", "giga", "G", 1_000**3, UnitSystem.SI),
        ("t", "tera", "T", 1_000**4, UnitSystem.SI),
        ("ki", "kibi", "Ki", 1_024, UnitSystem.COMPUTING),
        ("mi", "mebi", "Mi", 1_024**2, UnitSystem.COMPUTING),
        ("gi", "gibi", "Gi", 1_024**3, UnitSystem.COMPUTING),
        ("ti", "tebi", "Ti", 1_024**4, UnitSystem.COMPUTING),
    ):
        for kind, suffix, scale in (("bit", "bit", Fraction(factor, 8)), ("byte", "B", Fraction(factor))):
            code = prefix + ("b" if prefix and kind == "byte" else kind)
            label = (name + kind).capitalize()
            units.append(_unit(UnitCategory.DATA, code, label, symbol + suffix, system, scale))
            units.append(
                _unit(
                    UnitCategory.DATA_RATE,
                    f"{code}_s",
                    f"{label}s per second",
                    f"{symbol}{suffix}/s",
                    system,
                    scale,
                )
            )
    return tuple(units)


UNIT_DEFINITIONS: Final[tuple[UnitDefinition, ...]] = (
    # Length: metre
    _unit(UnitCategory.LENGTH, "nm", "Nanometre", "nm", UnitSystem.SI, Fraction(1, 1_000_000_000)),
    _unit(UnitCategory.LENGTH, "um", "Micrometre", "µm", UnitSystem.SI, Fraction(1, 1_000_000)),
    _unit(UnitCategory.LENGTH, "mm", "Millimetre", "mm", UnitSystem.SI, Fraction(1, 1_000)),
    _unit(UnitCategory.LENGTH, "cm", "Centimetre", "cm", UnitSystem.SI, Fraction(1, 100)),
    _unit(UnitCategory.LENGTH, "m", "Metre", "m", UnitSystem.SI, 1),
    _unit(UnitCategory.LENGTH, "km", "Kilometre", "km", UnitSystem.SI, 1_000),
    _unit(UnitCategory.LENGTH, "in", "Inch", "in", UnitSystem.US_CUSTOMARY, _INCH),
    _unit(UnitCategory.LENGTH, "ft", "Foot", "ft", UnitSystem.US_CUSTOMARY, _FOOT),
    _unit(
        UnitCategory.LENGTH, "us_survey_ft", "US survey foot", "ft (US)", UnitSystem.US_SURVEY, Fraction(1_200, 3_937)
    ),
    _unit(UnitCategory.LENGTH, "yd", "Yard", "yd", UnitSystem.US_CUSTOMARY, _YARD),
    _unit(UnitCategory.LENGTH, "mi", "Mile", "mi", UnitSystem.US_CUSTOMARY, _MILE),
    _unit(UnitCategory.LENGTH, "nmi", "Nautical mile", "nmi", UnitSystem.INTERNATIONAL, _NAUTICAL_MILE),
    _unit(UnitCategory.LENGTH, "au", "Astronomical unit", "au", UnitSystem.ASTRONOMICAL, _ASTRONOMICAL_UNIT),
    _unit(UnitCategory.LENGTH, "ly", "Light-year", "ly", UnitSystem.ASTRONOMICAL, 9_460_730_472_580_800),
    _unit(UnitCategory.LENGTH, "pc", "Parsec", "pc", UnitSystem.ASTRONOMICAL, _ASTRONOMICAL_UNIT / _ARCSECOND),
    # Area: square metre
    _unit(UnitCategory.AREA, "mm2", "Square millimetre", "mm²", UnitSystem.SI, Fraction(1, 1_000_000)),
    _unit(UnitCategory.AREA, "cm2", "Square centimetre", "cm²", UnitSystem.SI, Fraction(1, 10_000)),
    _unit(UnitCategory.AREA, "m2", "Square metre", "m²", UnitSystem.SI, 1),
    _unit(UnitCategory.AREA, "ha", "Hectare", "ha", UnitSystem.METRIC, 10_000),
    _unit(UnitCategory.AREA, "km2", "Square kilometre", "km²", UnitSystem.SI, 1_000_000),
    _unit(UnitCategory.AREA, "in2", "Square inch", "in²", UnitSystem.US_CUSTOMARY, _INCH**2),
    _unit(UnitCategory.AREA, "ft2", "Square foot", "ft²", UnitSystem.US_CUSTOMARY, _FOOT**2),
    _unit(UnitCategory.AREA, "yd2", "Square yard", "yd²", UnitSystem.US_CUSTOMARY, _YARD**2),
    _unit(UnitCategory.AREA, "acre", "Acre", "ac", UnitSystem.US_CUSTOMARY, _MILE**2 / 640),
    _unit(UnitCategory.AREA, "mi2", "Square mile", "mi²", UnitSystem.US_CUSTOMARY, _MILE**2),
    # Volume: litre
    _unit(UnitCategory.VOLUME, "ml", "Millilitre", "mL", UnitSystem.SI, Fraction(1, 1_000)),
    _unit(UnitCategory.VOLUME, "l", "Litre", "L", UnitSystem.SI, 1),
    _unit(UnitCategory.VOLUME, "m3", "Cubic metre", "m³", UnitSystem.SI, 1_000),
    _unit(UnitCategory.VOLUME, "us_tsp", "US teaspoon", "tsp", UnitSystem.US_CUSTOMARY, _US_GALLON / 768),
    _unit(UnitCategory.VOLUME, "us_tbsp", "US tablespoon", "tbsp", UnitSystem.US_CUSTOMARY, _US_GALLON / 256),
    _unit(UnitCategory.VOLUME, "us_floz", "US fluid ounce", "fl oz", UnitSystem.US_CUSTOMARY, _US_GALLON / 128),
    _unit(UnitCategory.VOLUME, "us_cup", "US cup", "cup", UnitSystem.US_CUSTOMARY, _US_GALLON / 16),
    _unit(UnitCategory.VOLUME, "us_pt", "US pint", "pt", UnitSystem.US_CUSTOMARY, _US_GALLON / 8),
    _unit(UnitCategory.VOLUME, "us_qt", "US quart", "qt", UnitSystem.US_CUSTOMARY, _US_GALLON / 4),
    _unit(UnitCategory.VOLUME, "us_gal", "US gallon", "gal", UnitSystem.US_CUSTOMARY, _US_GALLON),
    _unit(UnitCategory.VOLUME, "uk_floz", "UK fluid ounce", "fl oz", UnitSystem.IMPERIAL, _UK_GALLON / 160),
    _unit(UnitCategory.VOLUME, "uk_pt", "UK pint", "pt", UnitSystem.IMPERIAL, _UK_GALLON / 8),
    _unit(UnitCategory.VOLUME, "uk_qt", "UK quart", "qt", UnitSystem.IMPERIAL, _UK_GALLON / 4),
    _unit(UnitCategory.VOLUME, "uk_gal", "UK gallon", "gal", UnitSystem.IMPERIAL, _UK_GALLON),
    _unit(UnitCategory.VOLUME, "au_tsp", "Australian teaspoon", "tsp", UnitSystem.AUSTRALIAN, "0.005"),
    _unit(UnitCategory.VOLUME, "au_tbsp", "Australian tablespoon", "tbsp", UnitSystem.AUSTRALIAN, "0.02"),
    _unit(UnitCategory.VOLUME, "au_cup", "Australian cup", "cup", UnitSystem.AUSTRALIAN, "0.25"),
    _unit(UnitCategory.VOLUME, "metric_tbsp", "Metric tablespoon", "tbsp", UnitSystem.METRIC, "0.015"),
    # Mass: gram
    _unit(UnitCategory.MASS, "ug", "Microgram", "µg", UnitSystem.SI, Fraction(1, 1_000_000)),
    _unit(UnitCategory.MASS, "mg", "Milligram", "mg", UnitSystem.SI, Fraction(1, 1_000)),
    _unit(UnitCategory.MASS, "g", "Gram", "g", UnitSystem.SI, 1),
    _unit(UnitCategory.MASS, "kg", "Kilogram", "kg", UnitSystem.SI, 1_000),
    _unit(UnitCategory.MASS, "t", "Metric tonne", "t", UnitSystem.METRIC, 1_000_000),
    _unit(UnitCategory.MASS, "gr", "Grain", "gr", UnitSystem.US_CUSTOMARY, _GRAIN),
    _unit(UnitCategory.MASS, "oz", "Ounce", "oz", UnitSystem.US_CUSTOMARY, _POUND_G / 16),
    _unit(UnitCategory.MASS, "lb", "Pound", "lb", UnitSystem.US_CUSTOMARY, _POUND_G),
    _unit(UnitCategory.MASS, "st", "Stone", "st", UnitSystem.IMPERIAL, 14 * _POUND_G),
    _unit(UnitCategory.MASS, "short_ton", "US short ton", "short ton", UnitSystem.US_CUSTOMARY, 2_000 * _POUND_G),
    _unit(UnitCategory.MASS, "long_ton", "UK long ton", "long ton", UnitSystem.IMPERIAL, 2_240 * _POUND_G),
    _unit(UnitCategory.MASS, "troy_oz", "Troy ounce", "ozt", UnitSystem.TROY, 480 * _GRAIN),
    # Temperature: kelvin
    _unit(UnitCategory.TEMPERATURE, "k", "Kelvin", "K", UnitSystem.SI, 1),
    _unit(UnitCategory.TEMPERATURE, "c", "Celsius", "°C", UnitSystem.METRIC, 1, offset=_CELSIUS_ZERO),
    _unit(
        UnitCategory.TEMPERATURE,
        "f",
        "Fahrenheit",
        "°F",
        UnitSystem.US_CUSTOMARY,
        _RANKINE_SCALE,
        offset=_CELSIUS_ZERO - 32 * _RANKINE_SCALE,
    ),
    _unit(UnitCategory.TEMPERATURE, "r", "Rankine", "°R", UnitSystem.US_CUSTOMARY, _RANKINE_SCALE),
    # Speed: metre per second
    _unit(UnitCategory.SPEED, "m_s", "Metres per second", "m/s", UnitSystem.SI, 1),
    _unit(UnitCategory.SPEED, "km_h", "Kilometres per hour", "km/h", UnitSystem.METRIC, _KM_H),
    _unit(UnitCategory.SPEED, "ft_s", "Feet per second", "ft/s", UnitSystem.US_CUSTOMARY, _FOOT),
    _unit(UnitCategory.SPEED, "mph", "Miles per hour", "mph", UnitSystem.US_CUSTOMARY, _MPH),
    _unit(UnitCategory.SPEED, "knot", "Knot", "kn", UnitSystem.INTERNATIONAL, Fraction(_NAUTICAL_MILE, _HOUR)),
    # Time: second
    _unit(UnitCategory.TIME, "ns", "Nanosecond", "ns", UnitSystem.SI, Fraction(1, 1_000_000_000)),
    _unit(UnitCategory.TIME, "us", "Microsecond", "µs", UnitSystem.SI, Fraction(1, 1_000_000)),
    _unit(UnitCategory.TIME, "ms", "Millisecond", "ms", UnitSystem.SI, Fraction(1, 1_000)),
    _unit(UnitCategory.TIME, "s", "Second", "s", UnitSystem.SI, 1),
    _unit(UnitCategory.TIME, "min", "Minute", "min", UnitSystem.COMMON, 60),
    _unit(UnitCategory.TIME, "h", "Hour", "h", UnitSystem.COMMON, _HOUR),
    _unit(UnitCategory.TIME, "day", "Day", "d", UnitSystem.COMMON, 86_400),
    _unit(UnitCategory.TIME, "week", "Week", "wk", UnitSystem.COMMON, 604_800),
    _unit(UnitCategory.TIME, "julian_year", "Julian year", "a", UnitSystem.ASTRONOMICAL, 31_557_600),
    # Pressure: pascal
    _unit(UnitCategory.PRESSURE, "pa", "Pascal", "Pa", UnitSystem.SI, 1),
    _unit(UnitCategory.PRESSURE, "kpa", "Kilopascal", "kPa", UnitSystem.SI, 1_000),
    _unit(UnitCategory.PRESSURE, "mpa", "Megapascal", "MPa", UnitSystem.SI, 1_000_000),
    _unit(UnitCategory.PRESSURE, "bar", "Bar", "bar", UnitSystem.METRIC, 100_000),
    _unit(UnitCategory.PRESSURE, "atm", "Standard atmosphere", "atm", UnitSystem.INTERNATIONAL, 101_325),
    _unit(UnitCategory.PRESSURE, "torr", "Torr", "Torr", UnitSystem.SCIENTIFIC, Fraction(101_325, 760)),
    _unit(UnitCategory.PRESSURE, "mmhg", "Millimetre of mercury", "mmHg", UnitSystem.SCIENTIFIC, "133.322387415"),
    _unit(
        UnitCategory.PRESSURE, "psi", "Pounds per square inch", "psi", UnitSystem.US_CUSTOMARY, _POUND_FORCE / _INCH**2
    ),
    # Energy: joule
    _unit(UnitCategory.ENERGY, "j", "Joule", "J", UnitSystem.SI, 1),
    _unit(UnitCategory.ENERGY, "kj", "Kilojoule", "kJ", UnitSystem.SI, 1_000),
    _unit(UnitCategory.ENERGY, "mj", "Megajoule", "MJ", UnitSystem.SI, 1_000_000),
    _unit(UnitCategory.ENERGY, "wh", "Watt-hour", "Wh", UnitSystem.COMMON, _HOUR),
    _unit(UnitCategory.ENERGY, "kwh", "Kilowatt-hour", "kWh", UnitSystem.COMMON, 1_000 * _HOUR),
    _unit(UnitCategory.ENERGY, "cal", "Thermochemical calorie", "cal", UnitSystem.SCIENTIFIC, Fraction(4_184, 1_000)),
    _unit(UnitCategory.ENERGY, "kcal", "Kilocalorie", "kcal", UnitSystem.SCIENTIFIC, 4_184),
    _unit(UnitCategory.ENERGY, "btu", "BTU (IT)", "BTU", UnitSystem.US_CUSTOMARY, _BTU),
    _unit(UnitCategory.ENERGY, "ft_lbf", "Foot-pound force", "ft·lbf", UnitSystem.US_CUSTOMARY, _FOOT_POUND),
    _unit(UnitCategory.ENERGY, "ev", "Electronvolt", "eV", UnitSystem.SCIENTIFIC, "0.0000000000000000001602176634"),
    # Power: watt
    _unit(UnitCategory.POWER, "w", "Watt", "W", UnitSystem.SI, 1),
    _unit(UnitCategory.POWER, "kw", "Kilowatt", "kW", UnitSystem.SI, 1_000),
    _unit(UnitCategory.POWER, "mw", "Megawatt", "MW", UnitSystem.SI, 1_000_000),
    _unit(UnitCategory.POWER, "hp", "Mechanical horsepower", "hp", UnitSystem.US_CUSTOMARY, 550 * _FOOT_POUND),
    _unit(UnitCategory.POWER, "ps", "Metric horsepower", "PS", UnitSystem.METRIC, 75 * _GRAVITY),
    _unit(UnitCategory.POWER, "btu_h", "BTU per hour", "BTU/h", UnitSystem.US_CUSTOMARY, _BTU / _HOUR),
    # Data and data rate: byte and byte per second
    *_data_units(),
    # Angle: radian
    _unit(UnitCategory.ANGLE, "rad", "Radian", "rad", UnitSystem.SI, 1),
    _unit(UnitCategory.ANGLE, "mrad", "Milliradian", "mrad", UnitSystem.SI, Fraction(1, 1_000)),
    _unit(UnitCategory.ANGLE, "deg", "Degree", "°", UnitSystem.COMMON, _DEGREE),
    _unit(UnitCategory.ANGLE, "arcmin", "Arcminute", "′", UnitSystem.COMMON, _ARCMINUTE),
    _unit(UnitCategory.ANGLE, "arcsec", "Arcsecond", "″", UnitSystem.COMMON, _ARCSECOND),
    _unit(UnitCategory.ANGLE, "turn", "Turn", "turn", UnitSystem.COMMON, 2 * _PI),
    _unit(UnitCategory.ANGLE, "grad", "Gradian", "gon", UnitSystem.METRIC, _PI / 200),
    # Frequency: hertz
    _unit(UnitCategory.FREQUENCY, "hz", "Hertz", "Hz", UnitSystem.SI, 1),
    _unit(UnitCategory.FREQUENCY, "khz", "Kilohertz", "kHz", UnitSystem.SI, 1_000),
    _unit(UnitCategory.FREQUENCY, "mhz", "Megahertz", "MHz", UnitSystem.SI, 1_000_000),
    _unit(UnitCategory.FREQUENCY, "ghz", "Gigahertz", "GHz", UnitSystem.SI, 1_000_000_000),
    _unit(UnitCategory.FREQUENCY, "rpm", "Revolutions per minute", "rpm", UnitSystem.COMMON, Fraction(1, 60)),
    _unit(UnitCategory.FREQUENCY, "bpm", "Beats per minute", "bpm", UnitSystem.COMMON, Fraction(1, 60)),
    # Fuel economy: km/L and its reciprocal L/km
    _unit(UnitCategory.FUEL_ECONOMY, "km_l", "Kilometres per litre", "km/L", UnitSystem.METRIC, 1),
    _unit(
        UnitCategory.FUEL_ECONOMY,
        "l_100km",
        "Litres per 100 kilometres",
        "L/100 km",
        UnitSystem.METRIC,
        "0.01",
        reciprocal=True,
    ),
    _unit(
        UnitCategory.FUEL_ECONOMY,
        "us_mpg",
        "Miles per US gallon",
        "mpg (US)",
        UnitSystem.US_CUSTOMARY,
        _MILE / (1_000 * _US_GALLON),
    ),
    _unit(
        UnitCategory.FUEL_ECONOMY,
        "uk_mpg",
        "Miles per UK gallon",
        "mpg (UK)",
        UnitSystem.IMPERIAL,
        _MILE / (1_000 * _UK_GALLON),
    ),
    _unit(
        UnitCategory.FUEL_ECONOMY,
        "us_gal_100mi",
        "US gallons per 100 miles",
        "gal/100 mi",
        UnitSystem.US_CUSTOMARY,
        10 * _US_GALLON / _MILE,
        reciprocal=True,
    ),
    # Acceleration: metre per second squared
    _unit(UnitCategory.ACCELERATION, "m_s2", "Metres per second squared", "m/s²", UnitSystem.SI, 1),
    _unit(UnitCategory.ACCELERATION, "ft_s2", "Feet per second squared", "ft/s²", UnitSystem.US_CUSTOMARY, _FOOT),
    _unit(UnitCategory.ACCELERATION, "g0", "Standard gravity", "g₀", UnitSystem.SCIENTIFIC, _GRAVITY),
    _unit(UnitCategory.ACCELERATION, "km_h_s", "Kilometres per hour per second", "km/h/s", UnitSystem.METRIC, _KM_H),
    _unit(UnitCategory.ACCELERATION, "mph_s", "Miles per hour per second", "mph/s", UnitSystem.US_CUSTOMARY, _MPH),
    # Force: newton
    _unit(UnitCategory.FORCE, "n", "Newton", "N", UnitSystem.SI, 1),
    _unit(UnitCategory.FORCE, "kn", "Kilonewton", "kN", UnitSystem.SI, 1_000),
    _unit(UnitCategory.FORCE, "dyn", "Dyne", "dyn", UnitSystem.SCIENTIFIC, "0.00001"),
    _unit(UnitCategory.FORCE, "kgf", "Kilogram-force", "kgf", UnitSystem.METRIC, _GRAVITY),
    _unit(UnitCategory.FORCE, "lbf", "Pound-force", "lbf", UnitSystem.US_CUSTOMARY, _POUND_FORCE),
    # Torque: newton metre
    _unit(UnitCategory.TORQUE, "n_m", "Newton metre", "N·m", UnitSystem.SI, 1),
    _unit(UnitCategory.TORQUE, "kn_m", "Kilonewton metre", "kN·m", UnitSystem.SI, 1_000),
    _unit(UnitCategory.TORQUE, "kgf_m", "Kilogram-force metre", "kgf·m", UnitSystem.METRIC, _GRAVITY),
    _unit(UnitCategory.TORQUE, "lbf_ft", "Pound-force foot", "lbf·ft", UnitSystem.US_CUSTOMARY, _FOOT_POUND),
    _unit(UnitCategory.TORQUE, "lbf_in", "Pound-force inch", "lbf·in", UnitSystem.US_CUSTOMARY, _POUND_FORCE * _INCH),
    # Density: kilogram per cubic metre
    _unit(UnitCategory.DENSITY, "kg_m3", "Kilograms per cubic metre", "kg/m³", UnitSystem.SI, 1),
    _unit(UnitCategory.DENSITY, "g_cm3", "Grams per cubic centimetre", "g/cm³", UnitSystem.SI, 1_000),
    _unit(UnitCategory.DENSITY, "g_ml", "Grams per millilitre", "g/mL", UnitSystem.METRIC, 1_000),
    _unit(UnitCategory.DENSITY, "kg_l", "Kilograms per litre", "kg/L", UnitSystem.METRIC, 1_000),
    _unit(
        UnitCategory.DENSITY, "lb_ft3", "Pounds per cubic foot", "lb/ft³", UnitSystem.US_CUSTOMARY, _POUND_KG / _FOOT**3
    ),
    _unit(
        UnitCategory.DENSITY,
        "lb_us_gal",
        "Pounds per US gallon",
        "lb/gal",
        UnitSystem.US_CUSTOMARY,
        _POUND_G / _US_GALLON,
    ),
)


def _index_units() -> dict[UnitCategory, dict[str, UnitDefinition]]:
    index: dict[UnitCategory, dict[str, UnitDefinition]] = {category: {} for category in UnitCategory}
    for unit in UNIT_DEFINITIONS:
        units = index[unit.category]
        if unit.code in units:
            raise ValueError(f"Duplicate {unit.category} unit {unit.code!r}.")
        units[unit.code] = unit
    for category, units in index.items():
        if category.default_source not in units:
            raise ValueError(f"Invalid default source for {category}.")
        if any(unit.reciprocal for unit in units.values()) and any(unit.offset for unit in units.values()):
            raise ValueError(f"{category} cannot combine offsets and reciprocal units.")
    return index


_UNITS_BY_CATEGORY_AND_CODE = _index_units()
_SYSTEM_ORDER = {system: position for position, system in enumerate(UnitSystem)}
_DISPLAY_UNITS = {
    category: tuple(sorted(units.values(), key=lambda unit: (_SYSTEM_ORDER[unit.system], unit.name.casefold())))
    for category, units in _UNITS_BY_CATEGORY_AND_CODE.items()
}
MAX_UNIT_CODE_LENGTH = max(len(unit.code) for unit in UNIT_DEFINITIONS)
MAX_UNITS_PER_CATEGORY = max(map(len, _DISPLAY_UNITS.values()))


def units_for_category(category: UnitCategory) -> tuple[UnitDefinition, ...]:
    """Return units grouped by system and alphabetised within each group."""
    return _DISPLAY_UNITS[category]


def unit_definition(*, category: UnitCategory, code: str) -> UnitDefinition:
    try:
        return _UNITS_BY_CATEGORY_AND_CODE[category][code]
    except KeyError as error:
        raise ValueError(f"Unknown {category.display_name.lower()} unit.") from error
