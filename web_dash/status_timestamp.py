"""Discord timestamp UI helpers."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from functools import cache
from typing import Literal, cast

from nicegui.elements.dialog import Dialog

from _async_utils import run_blocking, run_blocking_owned
from discord_time import (
    MAX_TIME_INPUT_LENGTH,
    ROUNDING_LABELS,
    TIMESTAMP_FORMATS,
    RoundingUnit,
    TimeInputMode,
    TimestampStyle,
    calculate_time,
    timestamp_preview,
)
from mod_web_auth import ModWebUser
from timezones import parse_timezone, require_timezone, timezone_name
from user_preferences import ModWebTimestampSettings, user_settings_revision

from .constants import log
from .nicegui_protocols import ModWebUi, _value_as_text
from .status_timezone import ModWebStatusTimezoneMixin


type _TimestampField = Literal["style", "timezone_name", "rounding_unit"]


class ModWebStatusTimestampMixin(ModWebStatusTimezoneMixin):
    def _build_time_formatter_panel(self, *, ui: ModWebUi, user: ModWebUser) -> Callable[[], Awaitable[None]]:
        format_options: dict[str, str] = {
            item.style.value: f"{item.label} · {item.pattern}" for item in TIMESTAMP_FORMATS
        }

        @cache
        def _dialogs() -> tuple[Dialog, Dialog]:
            # NiceGUI retains each dialog on the page even after it is dismissed.
            formatter, picker = ui.dialog(), ui.dialog()

            def _clear_dialogs() -> None:
                formatter.clear()
                picker.clear()

            formatter.on("hide", _clear_dialogs)
            return formatter, picker

        save_lock = asyncio.Lock()

        async def _show_time_formatter_panel() -> None:
            try:
                async with save_lock:
                    current_settings = await run_blocking(
                        self._backend.user_settings_for, user_id=user.discord_id, refresh=True,
                    )
            except Exception:
                log.exception("Could not load timestamp preferences for user %s", user.discord_id)
                ui.notify("Could not load your timestamp preferences. Try again later.", type="warning")
                return
            time_dialog, date_time_picker_dialog = _dialogs()
            if time_dialog.value:
                return
            active_mode: TimeInputMode = "exact"
            reference = datetime.now(UTC)

            def _handle_mode_change(event: object) -> None:
                nonlocal active_mode
                next_mode = _value_as_text(event)
                if next_mode not in {"exact", "relative"}:
                    return
                active_mode = cast(TimeInputMode, next_mode)
                _update_timestamp()

            async def _commit_timezone(value: str) -> None:
                if parse_timezone(value) is not None:
                    await _save_timestamp_preferences("timezone_name", value)

            def _preset_handler(mode: TimeInputMode, value: str) -> Callable[[object], None]:
                def _on_click(_: object) -> None:
                    if mode == "relative":
                        relative_time_input.set_value(value)
                        _handle_duration_change()
                    else:
                        _apply_exact_preset(value)

                return _on_click

            def _apply_date_time_picker_handler(_: object) -> None:
                _apply_date_time_picker()

            with time_dialog:
                with ui.card().classes(
                    "mod-card mod-dialog-card mod-app-details-dialog-card mod-timestamp-dialog-card"
                ):
                    with ui.column().classes("w-full gap-4 mod-app-details-layout"):
                        with ui.column().classes("gap-1"):
                            ui.label("Discord timestamp").classes("text-xl font-black mod-title-small")
                            ui.label(
                                "Create a Discord timestamp from an exact instant or a duration from now."
                            ).classes("mod-stat-label")
                        with (
                            ui.tabs(value="exact", on_change=_handle_mode_change)
                            .classes("mod-section-tabs")
                            .props(
                                "dense inline-label active-color=primary indicator-color=primary aria-label='Timestamp input mode'"
                            )
                        ) as timestamp_mode_tabs:
                            exact_tab = ui.tab("exact", label="Exact time", icon="event")
                            relative_tab = ui.tab("relative", label="Relative time", icon="schedule")
                        with ui.tab_panels(timestamp_mode_tabs, value="exact", animated=False).classes(
                            "mod-timestamp-mode-panels w-full bg-transparent"
                        ):
                            with ui.tab_panel(exact_tab).classes("w-full mod-app-details-section"):
                                ui.label("Use an epoch, ISO, DMY, or zoned date and time.").classes("mod-stat-label")
                                with ui.element("div").classes("w-full grid grid-cols-1 md:grid-cols-2 gap-2"):
                                    exact_time_input = (
                                        ui.input("Date & time")
                                        .props(
                                            "filled square dense stack-label hide-bottom-space inputmode=text "
                                            f"maxlength={MAX_TIME_INPUT_LENGTH} "
                                            "placeholder='e.g. 06/02/26 14:30 · epoch'"
                                        )
                                        .classes(
                                            "mod-app-details-field mod-config-input mod-timestamp-input w-full min-w-0"
                                        )
                                    )
                                    with exact_time_input.add_slot("append"):
                                        date_time_picker_button = ui.button("", color=None).props(
                                            "icon=event flat dense aria-label='Choose date and time'"
                                        )
                                    timezone_input = self._build_timezone_picker(
                                        ui=ui,
                                        value=current_settings.timestamp.timezone_name,
                                        field_classes=(
                                            "mod-app-details-field mod-config-input mod-timestamp-input w-full min-w-0"
                                        ),
                                        on_input=lambda: _update_timestamp(),
                                        on_commit=_commit_timezone,
                                    )
                                ui.label(
                                    "An explicit offset overrides your timezone for this calculation only."
                                ).classes("mod-stat-label text-xs")
                                with ui.row().classes("w-full gap-2 flex-wrap"):
                                    ui.button("Now", on_click=_preset_handler("exact", "now")).classes(
                                        "mod-list-button secondary"
                                    )
                                    ui.button(
                                        "Tomorrow 9:00", on_click=_preset_handler("exact", "tomorrow")
                                    ).classes("mod-list-button secondary")
                            with ui.tab_panel(relative_tab).classes("w-full mod-app-details-section"):
                                ui.label("Use a duration from now, such as 2h, 3d, 1w, or 1:30.").classes(
                                    "mod-stat-label"
                                )
                                with ui.element("div").classes("w-full grid grid-cols-1 md:grid-cols-2 gap-2"):
                                    relative_time_input = (
                                        ui.input("In")
                                        .props(
                                            "filled square dense stack-label hide-bottom-space inputmode=text "
                                            f"maxlength={MAX_TIME_INPUT_LENGTH} "
                                            "placeholder='2h, 3d, or 1w2d'"
                                        )
                                        .classes(
                                            "mod-app-details-field mod-config-input mod-timestamp-input w-full min-w-0"
                                        )
                                    )
                                    rounding_input = (
                                        ui.select(
                                            {unit.value: label for unit, label in ROUNDING_LABELS.items()},
                                            value=current_settings.timestamp.rounding_unit.value,
                                            label="Round target to nearest",
                                        )
                                        .props(
                                            "filled square dense stack-label hide-bottom-space color=accent options-dark "
                                            "popup-content-class=mod-setting-menu"
                                        )
                                        .classes(
                                            "mod-app-details-field mod-config-select mod-timestamp-input w-full min-w-0"
                                        )
                                    )
                                with ui.row().classes("w-full gap-2 flex-wrap"):
                                    for label, value in (("+1 hour", "1h"), ("+1 day", "1d"), ("+1 week", "1w")):
                                        ui.button(
                                            label,
                                            on_click=_preset_handler("relative", value),
                                        ).classes("mod-list-button secondary")
                        format_input = (
                            ui.select(format_options, value=current_settings.timestamp.style.value, label="Format")
                            .props(
                                "filled square dense stack-label hide-bottom-space color=accent options-dark "
                                "popup-content-class=mod-setting-menu"
                            )
                            .classes("mod-app-details-field mod-config-select mod-timestamp-input w-full min-w-0")
                        )
                        format_input.add_slot(
                            "option",
                            template=r"""
                                <q-item v-bind="props.itemProps" class="mod-timestamp-format-option">
                                    <q-item-section>
                                        <q-item-label>{{ props.opt.label.split(' · ')[0] }}</q-item-label>
                                    </q-item-section>
                                    <q-item-section side class="mod-timestamp-format-pattern">
                                        {{ props.opt.label.split(' · ')[1] }}
                                    </q-item-section>
                                </q-item>
                            """,
                        )
                        result_input = (
                            ui.input("Discord timestamp")
                            .props("filled square dense stack-label readonly hide-bottom-space")
                            .classes("mod-app-details-field mod-config-input mod-timestamp-input w-full")
                        )
                        with result_input.add_slot("append"):
                            copy_timestamp_button = ui.button("", color=None).props(
                                "icon=content_copy flat dense aria-label='Copy timestamp'"
                            )
                        result_preview = ui.label("Enter a time to generate a timestamp.").classes("mod-stat-label")
                        with date_time_picker_dialog:
                            with ui.card().classes("mod-card mod-dialog-card mod-timestamp-picker-dialog-card"):
                                with ui.column().classes("w-full gap-3"):
                                    ui.label("Choose date and time").classes("text-lg font-black mod-title-small")
                                    with ui.element("div").classes("mod-timestamp-picker-workspace"):
                                        date_picker = (
                                            ui.date(value=datetime.now().date().isoformat())
                                            .props("flat square")
                                            .classes("mod-timestamp-picker-date")
                                        )
                                        time_picker = (
                                            ui.time(value=datetime.now().strftime("%H:%M"))
                                            .props("flat square mask=HH:mm")
                                            .classes("mod-timestamp-picker-time")
                                        )
                                        time_picker._props["format24h"] = current_settings.web_chat.use_24_hour_time
                                    with ui.row().classes("w-full justify-end mod-app-details-actions"):
                                        ui.button("Cancel", on_click=date_time_picker_dialog.close).classes(
                                            "mod-list-button secondary"
                                        )
                                        ui.button(
                                            "Use date and time", on_click=_apply_date_time_picker_handler
                                        ).classes("mod-list-button")

                        with ui.row().classes("w-full justify-end mod-app-details-actions"):
                            ui.button("Close", on_click=time_dialog.close).classes("mod-list-button secondary")

            def _save_preference(field: _TimestampField, value: str) -> None:
                latest = self._backend.user_settings_for(user_id=user.discord_id)
                updated = ModWebTimestampSettings.model_validate({**latest.timestamp.model_dump(), field: value})
                if latest.timestamp != updated:
                    self._backend.save_user_settings(
                        user_id=user.discord_id,
                        settings=latest.model_copy(update={"timestamp": updated}),
                        expected_revision=user_settings_revision(user.discord_id, latest),
                    )

            async def _save_timestamp_preferences(field: _TimestampField, value: str) -> None:
                try:
                    async with save_lock:
                        await run_blocking_owned(_save_preference, field, value)
                except Exception as error:
                    log.warning("Timestamp preference update failed: user=%s error=%s", user.discord_id, error)
                    ui.notify("Timestamp preferences could not be saved. Reopen the dialog to reload them.", type="warning")

            def _open_date_time_picker(_: object | None = None) -> None:
                zone = parse_timezone(_value_as_text(timezone_input))
                if zone is None:
                    result_preview.set_text("Choose a valid timezone before opening the picker.")
                    return
                selected_time = datetime.now(zone)
                try:
                    selected_time = calculate_time(
                        _value_as_text(exact_time_input), mode="exact", timezone_name=timezone_name(zone),
                        reference=reference,
                    ).astimezone(zone)
                except (ValueError, OverflowError):
                    # The picker is also a way to replace incomplete text.
                    pass
                date_picker.set_value(selected_time.date().isoformat())
                time_picker.set_value(selected_time.strftime("%H:%M"))
                date_time_picker_dialog.open()

            def _apply_date_time_picker() -> None:
                try:
                    selected_date = date.fromisoformat(_value_as_text(date_picker))
                    selected_time = datetime.strptime(_value_as_text(time_picker), "%H:%M").time()
                except ValueError:
                    result_preview.set_text("Choose a valid date and time.")
                    return
                exact_time_input.set_value(
                    datetime.combine(selected_date, selected_time).isoformat(timespec="minutes")
                )
                date_time_picker_dialog.close()
                _update_timestamp()

            def _update_timestamp(_: object | None = None) -> None:
                relative = active_mode == "relative"
                try:
                    style = TimestampStyle(_value_as_text(format_input))
                    target = calculate_time(
                        _value_as_text(relative_time_input if relative else exact_time_input),
                        mode=active_mode,
                        timezone_name=_value_as_text(timezone_input),
                        reference=reference,
                        rounding=RoundingUnit(_value_as_text(rounding_input)) if relative else None,
                    )
                except ValueError as error:
                    result_input.set_value("")
                    result_preview.set_text(str(error))
                    return
                result_input.set_value(style.token(int(target.timestamp())))
                now_epoch = int(datetime.now(UTC).timestamp())
                military = timestamp_preview(target, style, use_24_hour_time=True, now_epoch=now_epoch)
                standard = timestamp_preview(target, style, use_24_hour_time=False, now_epoch=now_epoch)
                preview = military if military == standard else f"24h: {military}  |  12h: {standard}"
                result_preview.set_text(f"{timezone_name(target.tzinfo)} · {preview}")

            def _handle_duration_change(_: object | None = None) -> None:
                nonlocal reference
                reference = datetime.now(UTC)
                _update_timestamp()

            def _handle_format_change(_: object) -> Awaitable[None]:
                _update_timestamp()
                return _save_timestamp_preferences("style", _value_as_text(format_input))

            def _handle_rounding_change(_: object) -> Awaitable[None]:
                _update_timestamp()
                return _save_timestamp_preferences("rounding_unit", _value_as_text(rounding_input))

            def _apply_exact_preset(value: str) -> None:
                try:
                    now = datetime.now(require_timezone(_value_as_text(timezone_input)))
                except ValueError as error:
                    result_preview.set_text(str(error))
                    return
                if value == "now":
                    exact_time_input.set_value(now.isoformat(timespec="seconds"))
                elif value == "tomorrow":
                    tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0)
                    exact_time_input.set_value(tomorrow.strftime("%Y-%m-%dT%H:%M"))
                else:
                    raise ValueError(f"Unknown timestamp preset: {value}")
                _update_timestamp()

            async def _copy_timestamp(_: object | None = None) -> None:
                timestamp_token = _value_as_text(result_input)
                if not timestamp_token:
                    ui.notify("Generate a timestamp before copying it.", type="warning")
                    return
                script_result = ui.run_javascript(
                    f"return navigator.clipboard.writeText({json.dumps(timestamp_token)});",
                    timeout=1.0,
                )
                if inspect.isawaitable(script_result):
                    await cast(Awaitable[object], script_result)
                ui.notify("Timestamp copied.", type="positive")

            exact_time_input.on("update:value", _update_timestamp)
            relative_time_input.on("update:value", _handle_duration_change)
            copy_timestamp_button.on("click", _copy_timestamp)
            date_time_picker_button.on("click", _open_date_time_picker)
            format_input.on("update:model-value", _handle_format_change)
            rounding_input.on("update:model-value", _handle_rounding_change)
            time_dialog.open()

        return _show_time_formatter_panel
