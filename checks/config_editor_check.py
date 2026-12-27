from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from _security import Power_Level
from apps._config_models import ConfigDocument, ConfigEntry, ConfigCatalogue
from checks.legacy_dashboard import LegacyDashboard as ModWebService


def test_config_editor_warns_before_saving_and_ignores_stale_loads() -> None:
    async def exercise() -> None:
        entries = tuple(
            ConfigEntry(
                id=f"platform/{name}", relative_path=name, root_id="platform",
                root_label="Platform", kind="game", actions=("read", "write", "delete"), disabled={},
                size_bytes=10, modified_at="2026-05-27T12:00:00Z",
                write_notice="Changing this file can change player profiles." if name == "platform.cfg" else None,
            )
            for name in ("platform.cfg", "other.cfg")
        )
        model = SimpleNamespace(
            supports_configs=True, config_read_level=Power_Level.user, config_write_level=Power_Level.root,
            app_scope="sevendays", app_name="test", app_friendly="Test", node_name="local",
            configs=ConfigCatalogue(app_name="test", app_friendly="Test", node="local", configs=entries),
        )
        ui = MagicMock()
        buttons: dict[str, MagicMock] = {}

        def control() -> MagicMock:
            element = MagicMock()
            element.classes.return_value = element
            element.props.return_value = element
            return element

        def button(label: str, **_kwargs: object) -> MagicMock:
            element = control()
            buttons[label] = element
            return element

        ui.button.side_effect = button
        editor, notice = control(), control()
        editor.value = ""
        editor.set_value.side_effect = lambda value: setattr(editor, "value", value)
        ui.codemirror.return_value = editor
        ui.label.return_value = notice
        service = ModWebService()
        responses = {
            entry.id: ConfigDocument(file=entry, content=entry.relative_path, revision="1" * 64)
            for entry in entries
        }
        blocked_read_started, release_read = asyncio.Event(), asyncio.Event()
        blocked_id: str | None = None

        async def read(*, config_id: str, **_kwargs: object) -> ConfigDocument:
            response = responses[config_id]
            if config_id == blocked_id:
                blocked_read_started.set()
                await release_read.wait()
            return response

        with (
            patch.object(service, "_user_has_level", return_value=True),
            patch.object(service, "_render_flat_tab_header", return_value=(MagicMock(), MagicMock())),
            patch.object(service, "_register_timer_cleanup"),
            patch.object(service, "_read_config_content", new=AsyncMock(side_effect=read)),
            patch.object(service, "_write_config_content", new=AsyncMock(return_value=responses[entries[0].id])) as write,
            patch.object(service, "_delete_config_file", new=AsyncMock()) as delete,
        ):
            service._render_config_editor(ui=ui, model=model, user=SimpleNamespace())
            initial_load = ui.timer.call_args.args[1]
            selection_changed = ui.select.call_args.kwargs["on_change"]
            save = next(call.kwargs["on_click"] for call in ui.button.call_args_list if call.args[0] == "Save")

            await initial_load()
            notice.set_text.assert_called_with(entries[0].write_notice)
            notice.set_visibility.assert_called_with(True)
            buttons["Save"].enable.assert_called_once()

            blocked_id = entries[1].id
            pending = asyncio.create_task(selection_changed(SimpleNamespace(value=blocked_id)))
            async with asyncio.timeout(2):
                await blocked_read_started.wait()
                await save()
                write.assert_not_awaited()
                buttons["Save"].disable.assert_called()
                notice.set_visibility.assert_called_with(False)
                await selection_changed(SimpleNamespace(value=entries[0].id))
                release_read.set()
                await pending
            assert editor.value == entries[0].relative_path
            notice.set_visibility.assert_called_with(True)

            blocked_id = entries[0].id
            blocked_read_started.clear()
            release_read.clear()
            pending = asyncio.create_task(selection_changed(SimpleNamespace(value=blocked_id)))
            async with asyncio.timeout(2):
                await blocked_read_started.wait()
                blocked_id = None
                responses[entries[0].id] = responses[entries[0].id].model_copy(update={"content": "new platform contents", "revision": "2" * 64})
                await selection_changed(SimpleNamespace(value=entries[1].id))
                await selection_changed(SimpleNamespace(value=entries[0].id))
                release_read.set()
                await pending
            assert editor.value == "new platform contents"

            write.return_value = responses[entries[0].id].model_copy(update={
                "warning": "Check client pack.", "settings_warning": "Settings unavailable.",
                "revision": "3" * 64, "file": entries[0].model_copy(update={"actions": ()}),
            })
            buttons["Save"].disable.reset_mock()
            await save()
            buttons["Save"].disable.assert_called_once()
            assert ui.notify.call_args.args[0].endswith("Check client pack.\nSettings unavailable.")
            assert write.await_args.kwargs["config_id"] == entries[0].id
            assert write.await_args.kwargs["content"] == editor.value
            assert write.await_args.kwargs["revision"] == "2" * 64
            await selection_changed(SimpleNamespace(value=None))
            await save()
            assert write.await_count == 1
            notice.set_visibility.assert_called_with(False)
            await initial_load()
            assert service._read_config_content.await_count == 6
            await selection_changed(SimpleNamespace(value=entries[1].id))
            open_delete = next(call.kwargs["on_click"] for call in ui.button.call_args_list if call.args[0] == "Delete")
            open_delete()
            assert entries[1].relative_path in notice.set_text.call_args.args[0]
            confirm = ui.button.call_args.kwargs["on_click"]
            await selection_changed(SimpleNamespace(value=entries[0].id))
            await confirm()
            delete.assert_not_awaited()
            assert "selection changed" in ui.notify.call_args.args[0]

    asyncio.run(exercise())
