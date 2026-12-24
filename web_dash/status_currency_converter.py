"""Currency-conversion UI helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import cast

import config
from currency_amounts import format_currency_amount, parse_currency_amount
from currency_conversion import cached_conversion_batch, convert_currency
from currency_definitions import Currency, default_currency
from currency_fallback import DAILY_CALL_LIMIT, QUOTE_HOURS
from mod_web_auth import ModWebUser

from .nicegui_protocols import ModWebUi, _value_as_object, _value_as_text
from .status_support import ModWebStatusFeatureSupport


class ModWebStatusCurrencyConverterMixin(ModWebStatusFeatureSupport):
    def _build_currency_converter_panel(self, *, ui: ModWebUi, user: ModWebUser) -> Callable[[], None]:
        currency_options: dict[str, str] = {currency.name: currency.name for currency in Currency}
        currencies = tuple(Currency)
        table_columns: list[dict[str, str]] = [
            {"name": "symbol", "label": "", "field": "symbol", "align": "center"},
            {"name": "currency", "label": "Currency", "field": "currency", "align": "left"},
            {"name": "amount", "label": "Converted amount", "field": "amount", "align": "right"},
        ]

        def _table_rows(*, amounts: Mapping[Currency, Decimal] | None) -> list[dict[str, str]]:
            return [
                {
                    "symbol": currency.symbol,
                    "currency": currency.name,
                    "amount": "—" if amounts is None else format_currency_amount(amounts[currency]),
                }
                for currency in Currency
            ]

        def _selected_currency(value_container: object) -> Currency:
            raw_value = _value_as_object(value_container)
            if isinstance(raw_value, dict):
                selected_values = cast(dict[str, object], raw_value)
                raw_label = selected_values.get("label")
                if isinstance(raw_label, str) and raw_label in Currency.__members__:
                    return Currency(raw_label)
                raw_value = selected_values.get("value")
            if isinstance(raw_value, str) and raw_value in Currency.__members__:
                return Currency(raw_value)
            if isinstance(raw_value, int) and not isinstance(raw_value, bool) and 0 <= raw_value < len(currencies):
                return currencies[raw_value]
            raise ValueError("Choose a supported currency.")

        def _show_currency_converter_panel() -> None:
            country = self._backend.user_settings_for(user_id=user.discord_id).country
            source_currency = default_currency(country)
            initial_batch = cached_conversion_batch(amount=Decimal(1), src=source_currency)
            with ui.dialog() as currency_dialog:
                with ui.card().classes("mod-card mod-dialog-card mod-app-details-dialog-card"):
                    with ui.column().classes("w-full gap-4 mod-app-details-layout"):
                        with ui.column().classes("gap-1"):
                            ui.label("Currency").classes("text-xl font-black mod-title-small")
                            ui.label(
                                "Compare an amount across every supported currency. "
                                "Amounts support addition, subtraction, and percentage adjustments."
                            ).classes("mod-stat-label")
                        with ui.element("div").classes("w-full grid grid-cols-2 gap-2 items-end"):
                            amount_input = (
                                ui.input("Amount", value="1")
                                .props("filled square dense hide-bottom-space inputmode=decimal")
                                .classes("mod-app-details-field mod-config-input col-span-1 min-w-0")
                            )
                            source_input = (
                                ui.select(currency_options, value=source_currency.name, label="From")
                                .props(
                                    "filled square dense hide-bottom-space color=accent options-dark "
                                    "popup-content-class=mod-setting-menu"
                                )
                                .classes("mod-app-details-field mod-config-select col-span-1 min-w-0")
                            )
                        initial_summary = "Loading reference rates…" if initial_batch is None else initial_batch.summary
                        initial_summary_classes = (
                            "mod-stat-label text-warning"
                            if (initial_batch is not None and initial_batch.is_stale)
                            else "mod-stat-label"
                        )
                        rate_summary_label = ui.label(initial_summary).classes(initial_summary_classes)
                        conversion_table = (
                            ui.table(
                                columns=table_columns,
                                rows=_table_rows(
                                    amounts=None if initial_batch is None else initial_batch.amounts,
                                ),
                                row_key="currency",
                            )
                            .props("dense flat hide-bottom")
                            .classes("w-full mod-currency-table")
                        )

                        table_revision = 0
                        quote_revision = 0
                        fetching = False

                        def _clear_fallback(_: object | None = None) -> None:
                            nonlocal quote_revision
                            quote_revision += 1
                            fallback_result_label.set_text("")

                        async def _update_rates(
                            *, amount_text: str | None = None, source_event: object | None = None,
                        ) -> None:
                            nonlocal table_revision
                            table_revision += 1
                            current = table_revision
                            _clear_fallback()
                            try:
                                parsed = parse_currency_amount(
                                    _value_as_text(amount_input) if amount_text is None else amount_text
                                )
                                source = _selected_currency(source_input if source_event is None else source_event)
                                batch = await convert_currency(amount=parsed.amount, src=source)
                            except ValueError as error:
                                batch = None
                                summary = str(error)
                                offer_backup = False
                            else:
                                summary = "Reference rates are unavailable." if batch is None else batch.summary
                                offer_backup = batch is None or batch.is_stale
                            if current != table_revision:
                                return
                            rate_summary_label.set_text(summary)
                            if batch is None or batch.is_stale:
                                rate_summary_label.classes(add="text-warning")
                            else:
                                rate_summary_label.classes(remove="text-warning")
                            conversion_table.rows = _table_rows(amounts=None if batch is None else batch.amounts)
                            conversion_table.update()
                            fallback_section.set_visibility(offer_backup)

                        with ui.column() as fallback_section:
                            fallback_section.classes("w-full gap-2 mod-app-details-subsection")
                            ui.label("Live fallback").classes("text-base font-black mod-title-small")
                            ui.label(
                                f"Reference rates are missing or stale. Everyone shares {DAILY_CALL_LIMIT} backup "
                                f"requests per UTC day. Quotes are reused for {QUOTE_HOURS} hours."
                            ).classes("mod-stat-label")
                            with ui.element("div").classes("w-full grid grid-cols-2 gap-2 items-end"):
                                fallback_target_input = (
                                    ui.select(
                                        currency_options,
                                        value=(
                                            Currency.USD.name
                                            if source_currency is not Currency.USD
                                            else Currency.AUD.name
                                        ),
                                        label="To",
                                    )
                                    .props(
                                        "filled square dense hide-bottom-space color=accent options-dark "
                                        "popup-content-class=mod-setting-menu"
                                    )
                                    .classes("mod-app-details-field mod-config-select col-span-1 min-w-0")
                                )
                                fallback_result_label = ui.label("").classes("mod-stat-label col-span-1")

                            async def _fetch_fallback(_: object | None = None) -> None:
                                nonlocal fetching
                                if fetching:
                                    return
                                current = quote_revision
                                fetching = True
                                fetch_button.set_enabled(False)
                                try:
                                    parsed = parse_currency_amount(_value_as_text(amount_input))
                                    source = _selected_currency(source_input)
                                    target = _selected_currency(fallback_target_input)
                                    batch = await convert_currency(
                                        amount=parsed.amount, src=source, dst=target, use_backup=True,
                                    )
                                    if batch is None:
                                        raise RuntimeError("No backup rate is available.")
                                    converted = format_currency_amount(batch.amounts[target])
                                    message = f"{converted} {target.name} · {batch.summary}"
                                except (ValueError, RuntimeError) as error:
                                    message = str(error)
                                finally:
                                    fetching = False
                                    fetch_button.set_enabled(True)
                                if current == quote_revision:
                                    fallback_result_label.set_text(message)

                            fallback_target_input.on("update:model-value", _clear_fallback)
                            fetch_button = ui.button("Fetch", icon="download", on_click=_fetch_fallback)
                            fetch_button.classes("mod-list-button")
                        fallback_section.set_visibility(initial_batch is not None and initial_batch.is_stale)

                        amount_input.on(
                            "update:model-value",
                            lambda event: _update_rates(amount_text=_value_as_text(event)),
                        )
                        source_input.on(
                            "update:model-value",
                            lambda event: _update_rates(source_event=event),
                        )

                        with ui.row().classes("w-full justify-end mod-app-details-actions"):
                            if config.INDEV:
                                def _show_live_fallback(_: object) -> None:
                                    fallback_section.set_visibility(True)

                                ui.button(
                                    "Live fallback",
                                    icon="science",
                                    on_click=_show_live_fallback,
                                ).classes("mod-list-button secondary")
                            ui.button("Close", on_click=currency_dialog.close).classes("mod-list-button secondary")
                currency_dialog.open()
            ui.timer(0.1, lambda: asyncio.create_task(_update_rates()), once=True)

        return _show_currency_converter_panel
