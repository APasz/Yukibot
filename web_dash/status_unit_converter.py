"""Unit-conversion UI helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from unit_amounts import DEFAULT_UNIT_AMOUNT, MAX_UNIT_EXPRESSION_LENGTH, format_unit_amount, parse_unit_amount
from unit_conversion import UnitConversion, convert_unit_category
from unit_definitions import DEFAULT_UNIT_CATEGORY, UnitCategory, unit_definition, units_for_category

from .nicegui_protocols import ModWebUi, _value_as_text
from .status_support import ModWebStatusFeatureSupport

if TYPE_CHECKING:
    from nicegui.elements.dialog import Dialog
    from nicegui.elements.input import Input
    from nicegui.elements.select import Select


def _unit_options(category: UnitCategory) -> dict[str, str]:
    return {unit.code: f"{unit.display_name} · {unit.system.display_name}" for unit in units_for_category(category)}


def _select(ui: ModWebUi, label: str, options: dict[str, str], value: str) -> Select:
    return (
        ui.select(options, value=value, label=label)
        .props("filled square dense hide-bottom-space color=accent options-dark popup-content-class=mod-setting-menu")
        .classes("mod-app-details-field mod-config-select col-span-1 min-w-0")
    )


def _table_rows(conversions: tuple[UnitConversion, ...]) -> list[dict[str, str]]:
    return [
        {
            "unit": row.target.display_name,
            "system": row.target.system.display_name,
            "amount": f"{row.display_amount()} {row.target.symbol}",
        }
        for row in conversions
    ]


def _render_converter(ui: ModWebUi, dialog: Dialog) -> None:
    category_options = {category.value: category.display_name for category in UnitCategory}
    with (
        ui.card().classes("mod-card mod-dialog-card mod-app-details-dialog-card"),
        ui.column().classes("w-full gap-4 mod-app-details-layout"),
    ):
        with ui.column().classes("gap-1"):
            ui.label("Unit converter").classes("text-xl font-black mod-title-small")
            ui.label(
                "Convert metric, scientific, US customary, UK imperial, and other common units. "
                "Choose a category to compare every compatible unit."
            ).classes("mod-stat-label")
        with ui.element("div").classes("w-full grid grid-cols-3 gap-2 items-end"):
            category_input = _select(ui, "Category", category_options, DEFAULT_UNIT_CATEGORY.value)
            amount_input = (
                ui.input("Amount", value=DEFAULT_UNIT_AMOUNT)
                .props(f"filled square dense hide-bottom-space maxlength={MAX_UNIT_EXPRESSION_LENGTH}")
                .classes("mod-app-details-field mod-config-input col-span-1 min-w-0")
            )
            source_input = _select(
                ui, "From", _unit_options(DEFAULT_UNIT_CATEGORY), DEFAULT_UNIT_CATEGORY.default_source
            )
            source_input.add_slot(
                "option",
                template=r"""
                    <q-item v-bind="props.itemProps" class="mod-unit-conversion-option">
                        <q-item-section>
                            <q-item-label>{{ props.opt.label.split(' · ')[0] }}</q-item-label>
                        </q-item-section>
                        <q-item-section side class="mod-unit-conversion-system">
                            {{ props.opt.label.split(' · ')[1] }}
                        </q-item-section>
                    </q-item>
                """,
            )
        table = (
            ui.table(
                columns=[
                    {"name": "unit", "label": "Unit", "field": "unit", "align": "left"},
                    {"name": "system", "label": "System", "field": "system", "align": "left"},
                    {"name": "amount", "label": "Converted amount", "field": "amount", "align": "right"},
                ],
                rows=[],
                row_key="unit",
            )
            .props("dense flat hide-bottom")
            .classes("w-full mod-unit-conversion-table")
        )

        def _filter_input(name: str) -> Input:
            with table.add_slot(f"header-cell-{name}"):
                with ui.element("th").classes("mod-unit-conversion-filter-heading"):
                    return ui.input(placeholder=f"Filter {name}").props("dense borderless clearable")

        unit_filter = _filter_input("unit")
        system_filter = _filter_input("system")
        with table.add_slot("header-cell-amount"):
            with ui.element("th").classes("mod-unit-conversion-amount-heading text-right"):
                summary_label = ui.label("").classes("mod-unit-conversion-source").props("aria-live=polite")
                ui.label("Converted amount")

        rows: list[dict[str, str]] = []

        def _filter_rows() -> None:
            unit = _value_as_text(unit_filter).strip().casefold()
            system = _value_as_text(system_filter).strip().casefold()
            if not unit and not system:
                table.rows = rows
                return
            table.rows = [row for row in rows if unit in row["unit"].casefold() and system in row["system"].casefold()]

        unit_filter.on_value_change(_filter_rows)
        system_filter.on_value_change(_filter_rows)

        def _update_conversions() -> None:
            nonlocal rows
            try:
                category = UnitCategory(_value_as_text(category_input))
                source = unit_definition(category=category, code=_value_as_text(source_input))
                amount = parse_unit_amount(_value_as_text(amount_input))
                rows = _table_rows(convert_unit_category(amount=amount, source=source))
                summary = f"{format_unit_amount(amount)} {source.symbol} · {source.name}"
            except ValueError as error:
                rows = []
                summary = str(error)
            summary_label.set_text(summary)
            _filter_rows()

        def _change_category() -> None:
            category = UnitCategory(_value_as_text(category_input))
            previous = _value_as_text(source_input)
            source_input.set_options(_unit_options(category), value=category.default_source)
            # A shared code would not trigger the source's value change handler.
            if previous == category.default_source:
                _update_conversions()

        amount_input.on_value_change(_update_conversions)
        category_input.on_value_change(_change_category)
        source_input.on_value_change(_update_conversions)
        _update_conversions()
        with ui.row().classes("w-full justify-end mod-app-details-actions"):
            ui.button("Close", on_click=dialog.close).classes("mod-list-button secondary")


class ModWebStatusUnitConverterMixin(ModWebStatusFeatureSupport):
    def _build_unit_converter_panel(self, *, ui: ModWebUi) -> Callable[[], None]:
        dialog: Dialog | None = None

        def _show_unit_converter_panel() -> None:
            nonlocal dialog
            if dialog is None:
                dialog = ui.dialog()
            else:
                dialog.clear()
            with dialog:
                _render_converter(ui, dialog)
            dialog.open()

        return _show_unit_converter_panel
