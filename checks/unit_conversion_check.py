from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction

import pytest

from unit_amounts import (
    COPY_SIGNIFICANT_FIGURES,
    MAX_SIGNIFICANT_FIGURES,
    MAX_UNIT_EXPONENT,
    MAX_UNIT_EXPRESSION_LENGTH,
    format_unit_amount,
    parse_unit_amount,
    unit_copy_value,
)
from unit_conversion import convert_unit_amount, convert_unit_category
from unit_definitions import UnitCategory, UnitDefinition, unit_definition, units_for_category


def _unit(category: UnitCategory, code: str) -> UnitDefinition:
    return unit_definition(category=category, code=code)


def test_catalogue_includes_a_populated_set_of_metric_and_customary_categories() -> None:
    assert {unit.code for unit in units_for_category(UnitCategory.VOLUME)} >= {
        "l",
        "us_gal",
        "uk_gal",
    }


def test_display_units_are_grouped_by_system_and_alphabetised_within_each_group() -> None:
    units = units_for_category(UnitCategory.LENGTH)

    assert [(unit.system.display_name, unit.name) for unit in units[:6]] == [
        ("SI", "Centimetre"),
        ("SI", "Kilometre"),
        ("SI", "Metre"),
        ("SI", "Micrometre"),
        ("SI", "Millimetre"),
        ("SI", "Nanometre"),
    ]
    assert [(unit.system.display_name, unit.name) for unit in units[6:10]] == [
        ("US customary", "Foot"),
        ("US customary", "Inch"),
        ("US customary", "Mile"),
        ("US customary", "Yard"),
    ]


@pytest.mark.parametrize(
    ("category", "amount", "source_code", "target_code", "expected"),
    (
        (UnitCategory.LENGTH, Decimal("1"), "mi", "km", Decimal("1.609344")),
        (UnitCategory.VOLUME, Decimal("1"), "us_gal", "l", Decimal("3.785411784")),
        (UnitCategory.VOLUME, Decimal("1"), "uk_gal", "l", Decimal("4.54609")),
        (UnitCategory.MASS, Decimal("1"), "lb", "g", Decimal("453.59237")),
        (UnitCategory.ENERGY, Decimal("1"), "kwh", "mj", Decimal("3.6")),
        (UnitCategory.DATA, Decimal("1"), "gib", "gb", Decimal("1.073741824")),
        (UnitCategory.VOLUME, Decimal("1"), "au_tbsp", "au_tsp", Decimal("4")),
        (UnitCategory.VOLUME, Decimal("1"), "au_cup", "ml", Decimal("250")),
        (UnitCategory.VOLUME, Decimal("1"), "metric_tbsp", "ml", Decimal("15")),
        (UnitCategory.DATA_RATE, Decimal("1"), "mb_s", "mbit_s", Decimal("8")),
        (UnitCategory.DATA_RATE, Decimal("1"), "mib_s", "kb_s", Decimal("1048.576")),
        (UnitCategory.ACCELERATION, Decimal("1"), "g0", "m_s2", Decimal("9.80665")),
        (UnitCategory.FORCE, Decimal("1"), "lbf", "n", Decimal("4.4482216152605")),
        (UnitCategory.TORQUE, Decimal("1"), "lbf_ft", "n_m", Decimal("1.3558179483314004")),
        (UnitCategory.DENSITY, Decimal("1"), "g_ml", "kg_m3", Decimal("1000")),
        (UnitCategory.FUEL_ECONOMY, Decimal("4"), "l_100km", "km_l", Decimal("25")),
        (UnitCategory.FUEL_ECONOMY, Decimal("25"), "us_mpg", "us_gal_100mi", Decimal("4")),
        (UnitCategory.FUEL_ECONOMY, Decimal("3.785411784"), "us_mpg", "uk_mpg", Decimal("4.54609")),
    ),
)
def test_conversions_preserve_defined_unit_values(
    category: UnitCategory,
    amount: Decimal,
    source_code: str,
    target_code: str,
    expected: Decimal,
) -> None:
    conversion = convert_unit_amount(
        amount=amount,
        source=_unit(category, source_code),
        target=_unit(category, target_code),
    )

    assert conversion.converted_amount == expected


def test_temperature_conversion_supports_negative_values_and_affine_units() -> None:
    conversion = convert_unit_amount(
        amount=Decimal("-40"),
        source=_unit(UnitCategory.TEMPERATURE, "f"),
        target=_unit(UnitCategory.TEMPERATURE, "c"),
    )

    assert conversion.converted_amount == Decimal("-40.00")


def test_angle_conversion_uses_one_shared_pi_definition() -> None:
    conversion = convert_unit_amount(
        amount=Decimal("1"),
        source=_unit(UnitCategory.ANGLE, "turn"),
        target=_unit(UnitCategory.ANGLE, "deg"),
    )

    assert conversion.converted_amount == Decimal("360")


def test_parsec_is_not_rounded_to_a_whole_metre() -> None:
    conversion = convert_unit_amount(
        amount=1,
        source=_unit(UnitCategory.LENGTH, "pc"),
        target=_unit(UnitCategory.LENGTH, "m"),
    )
    assert conversion.display_amount(20) == "30,856,775,814,913,672.789"


def test_incompatible_units_are_rejected() -> None:
    with pytest.raises(ValueError, match="same category"):
        convert_unit_amount(
            amount=Decimal("1"),
            source=_unit(UnitCategory.LENGTH, "m"),
            target=_unit(UnitCategory.MASS, "g"),
        )


def test_amount_parsing_and_formatting_are_finite_and_readable() -> None:
    assert parse_unit_amount("-1,024.50") == Decimal("-1024.50")
    assert format_unit_amount(Decimal("1234.56789")) == "1,234.5679"
    assert format_unit_amount(Decimal("1000")) == "1,000"
    assert format_unit_amount(Decimal("0.0000000001234")) == "1.234e-10"
    with pytest.raises(ValueError, match="finite"):
        parse_unit_amount("NaN")


@pytest.mark.parametrize("category", UnitCategory)
def test_every_unit_is_reversible_and_preserves_its_own_amount(category: UnitCategory) -> None:
    units = units_for_category(category)
    assert _unit(category, category.default_source) in units
    for source in units:
        for amount in (Decimal(0), Decimal("-123.456789")):
            batch = convert_unit_category(amount=amount, source=source)
            assert tuple(row.target for row in batch) == units
            for row in batch:
                if source == row.target:
                    assert row.converted_amount == amount
                if amount == 0 and source.reciprocal != row.target.reciprocal:
                    assert row.converted_amount is None
                    assert row.display_amount() == "∞"
                    assert row.copy_value() is None
                    continue
                assert row.converted_amount is not None
                restored = convert_unit_amount(amount=row.converted_amount, source=row.target, target=source)
                assert restored.converted_amount is not None
                assert restored.converted_amount == amount


@pytest.mark.parametrize(
    ("source", "amount", "target", "expected"),
    [
        ("f", "0", "f", "0"),
        ("f", "-459.67", "k", "0"),
        ("k", "-1", "c", "-274.15"),
        ("c", "1e-50", "f", "32.000000000000000000000000000000000000000000000000018"),
    ],
)
def test_temperature_is_mathematical_and_preserves_offsets(
    source: str,
    amount: str,
    target: str,
    expected: str,
) -> None:
    category = UnitCategory.TEMPERATURE
    result = convert_unit_amount(amount=Decimal(amount), source=_unit(category, source), target=_unit(category, target))
    assert result.converted_amount == Decimal(expected)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1,5", "1.5"),
        ("1,234.50", "1234.5"),
        ("1.234,50", "1234.5"),
        ("1’234,50", "1234.5"),
        ("1_024", "1024"),
        ("1 234 567,89", "1234567.89"),
        ("−1.2e-2 × 5", "-0.06"),
        (" (2+3) x -4 ÷ 2 ", "-10"),
        ("2 + 3 * 4 - 12 / 2 / 3", "12"),
        ("1/3*3-1", "0"),
        ("1e+3 * .5", "500"),
        ("-(-2 + 4) * -3", "6"),
        ("1+-2", "-1"),
        ("12.50%", ".125"),
        ("100 + 20% - 10%", "108"),
        ("50 * 20%", "10"),
        ("100 / 50%", "200"),
        ("(10+10) + (10+5)%", "23"),
        ("100+10%*2", "120"),
        ("0 + 10%", "0"),
    ],
)
def test_measurement_expressions(expression: str, expected: str) -> None:
    assert parse_unit_amount(expression) == Decimal(expected)


@pytest.mark.parametrize("text", ["1,234", "-1.234", "(12 + 1.234) * 2"])
def test_ambiguous_amounts_explain_both_spellings(text: str) -> None:
    with pytest.raises(ValueError, match=r"1234 for thousands or 1[.,]2340 for a decimal"):
        parse_unit_amount(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "1,,2",
        "1_2_3",
        "1,25.30",
        "1 2",
        "1e",
        "1.2e--3",
        "(-)",
        "1/0",
        "0/(1-1)",
        "20%%",
        "1 +",
        "1**2",
        "2(3)",
        "()",
        "(3+2",
        "3+2)",
        "1 kg",
        "__import__('os')",
        "nan",
        "Infinity",
        "1e999999",
        "1e-999999",
        f"1e{MAX_UNIT_EXPONENT} * 10",
        f"1e-{MAX_UNIT_EXPONENT}/10",
        "1" * (MAX_UNIT_EXPRESSION_LENGTH + 1),
    ],
)
def test_invalid_expressions_fail_explicitly(text: str) -> None:
    with pytest.raises(ValueError):
        parse_unit_amount(text)


@pytest.mark.parametrize(
    "text",
    [
        "1.234",
        "-12.345",
        "0.123",
        "1234",
        "0.0000001234",
        "9.876e27",
        "1234.567",
        f"1e{MAX_UNIT_EXPONENT}",
        f"-1e-{MAX_UNIT_EXPONENT}",
    ],
)
def test_copied_decimals_can_be_reentered(text: str) -> None:
    original = Decimal(text)
    assert parse_unit_amount(unit_copy_value(original)) == original


def test_display_precision_does_not_change_copy_value() -> None:
    value = parse_unit_amount("1/3")
    assert format_unit_amount(value, significant_figures=1) == "0.3"
    assert (
        format_unit_amount(value, significant_figures=MAX_SIGNIFICANT_FIGURES) == "0." + "3" * MAX_SIGNIFICANT_FIGURES
    )
    assert unit_copy_value(value) == "0." + "3" * COPY_SIGNIFICANT_FIGURES
    for precision in (False, True, 0, MAX_SIGNIFICANT_FIGURES + 1):
        with pytest.raises(ValueError):
            format_unit_amount(value, significant_figures=precision)


def test_expression_is_exact_until_each_result_is_rounded() -> None:
    result = convert_unit_amount(
        amount=parse_unit_amount("32+1e-100"),
        source=_unit(UnitCategory.TEMPERATURE, "f"),
        target=_unit(UnitCategory.TEMPERATURE, "c"),
    )
    assert result.converted_amount == Fraction(5, 9 * 10**100)
    assert result.display_amount() == "5.5555556e-101"
    assert format_unit_amount(parse_unit_amount("1.25+1e-100"), significant_figures=2) == "1.3"


def test_decimal_context_does_not_change_calculator_results() -> None:
    with localcontext(prec=2, rounding=ROUND_DOWN, capitals=0) as context:
        context.traps[Inexact] = True
        assert format_unit_amount(parse_unit_amount("2/3")) == "0.66666667"
        assert format_unit_amount(parse_unit_amount("99.99"), significant_figures=2) == "1e+2"
        assert format_unit_amount(parse_unit_amount("9.99e-7"), significant_figures=2) == "0.000001"
        assert unit_copy_value(parse_unit_amount("1.2340e-7")) == "1.2340e-7"


@pytest.mark.parametrize("amount", [Decimal("NaN"), Decimal("Infinity"), Decimal("1e999999"), float("-inf")])
def test_direct_conversions_reject_invalid_numbers(amount: Decimal | float) -> None:
    with pytest.raises(ValueError):
        convert_unit_category(amount=amount, source=_unit(UnitCategory.LENGTH, "m"))
