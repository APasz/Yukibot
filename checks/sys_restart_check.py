from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import hikari

import _sys
from _manager import App_Manager
from restart_state import DEV_CLUSTER_RESTART_ENV, DEV_CLUSTER_RESTART_EXIT_CODE, RestartKind


def _restart_bot() -> Mock:
    bot = Mock(spec=hikari.GatewayBot)
    bot.rest.create_message = AsyncMock(return_value=Mock(id=42))
    return bot


class RestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_dev_cluster_restarts_use_the_dedicated_exit_code(self) -> None:
        for env, code in (({}, 1), ({DEV_CLUSTER_RESTART_ENV: "1"}, DEV_CLUSTER_RESTART_EXIT_CODE)):
            with self.subTest(code=code), patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit) as raised:
                await _sys._finish_restart(restart_sys=False, ctx=None)
            self.assertEqual(raised.exception.code, code)

    async def test_command_restart_records_the_public_reply_for_startup(self) -> None:
        ctx = Mock(channel_id=123, respond=AsyncMock(return_value=hikari.Snowflake(456)))
        bot = _restart_bot()
        bot.get_me.return_value.display_name = "Yuki"
        with (
            patch("_sys._prepare_restart", new=AsyncMock()),
            patch("_sys._finish_restart", new=AsyncMock()) as finish,
            patch("_sys.mark_pending_process_restart") as mark_restart,
            patch("_sys.RESTART_MESSAGE_PATH") as path,
            patch("_sys.asyncio.sleep", new=AsyncMock()),
        ):
            await _sys.restart(ctx, bot, Mock(spec=App_Manager), "bot")
        mark_restart.assert_called_once_with(RestartKind.MANUAL_BOT)
        ctx.respond.assert_awaited_once_with("Yuki is restarting the bot.")
        path.write_text.assert_called_once_with("123:456", encoding="utf-8")
        finish.assert_awaited_once_with(restart_sys=False, ctx=ctx)

    async def test_scheduled_restart_suppresses_notifications_when_requested(self) -> None:
        bot = _restart_bot()

        with (
            patch("_sys._prepare_restart", new=AsyncMock()) as prepare_restart,
            patch("_sys._finish_restart", new=AsyncMock()) as finish_restart,
            patch("_sys.mark_pending_process_restart") as mark_restart,
            patch("_sys.RESTART_MESSAGE_PATH"),
            patch("_sys.asyncio.sleep", new=AsyncMock()) as sleep_mock,
        ):
            await _sys.scheduled_restart(
                bot=bot,
                manager=Mock(spec=App_Manager),
                restart_type="system",
                reason="Scheduled maintenance restarting `system` at `04:30`.",
                message_channel_id=1234,
                suppress_notifications=True,
            )

        mark_restart.assert_called_once_with(RestartKind.SCHEDULED_SYS)
        prepare_restart.assert_awaited_once()
        finish_restart.assert_awaited_once_with(restart_sys=True, ctx=None)
        bot.rest.create_message.assert_awaited_once_with(
            1234,
            "Scheduled maintenance restarting `system` at `04:30`.",
            flags=hikari.MessageFlag.SUPPRESS_NOTIFICATIONS,
        )
        sleep_mock.assert_awaited_once_with(0.1)

    async def test_scheduled_restart_leaves_notifications_enabled_by_default(self) -> None:
        bot = _restart_bot()

        with (
            patch("_sys._prepare_restart", new=AsyncMock()),
            patch("_sys._finish_restart", new=AsyncMock()),
            patch("_sys.mark_pending_process_restart") as mark_restart,
            patch("_sys.RESTART_MESSAGE_PATH"),
            patch("_sys.asyncio.sleep", new=AsyncMock()),
        ):
            await _sys.scheduled_restart(
                bot=bot,
                manager=Mock(spec=App_Manager),
                restart_type="bot",
                reason="Scheduled maintenance restarting `bot` at `04:30`.",
                message_channel_id=1234,
            )

        mark_restart.assert_called_once_with(RestartKind.SCHEDULED_BOT)
        bot.rest.create_message.assert_awaited_once_with(
            1234,
            "Scheduled maintenance restarting `bot` at `04:30`.",
            flags=hikari.UNDEFINED,
        )

    async def test_scheduled_restart_writes_silent_sentinel_when_requested(self) -> None:
        bot = _restart_bot()

        with (
            patch("_sys._prepare_restart", new=AsyncMock()),
            patch("_sys._finish_restart", new=AsyncMock()) as finish_restart,
            patch("_sys.mark_pending_process_restart") as mark_restart,
            patch("_sys.SILENT_RESTART_PATH") as path,
        ):
            await _sys.scheduled_restart(
                bot=bot,
                manager=Mock(spec=App_Manager),
                restart_type="bot",
                reason="Web dashboard requested restart_process.",
                message_channel_id=None,
                scheduled=False,
                silent=True,
            )

        mark_restart.assert_called_once_with(RestartKind.MANUAL_BOT)
        path.touch.assert_called_once_with()
        finish_restart.assert_awaited_once_with(restart_sys=False, ctx=None)
        bot.rest.create_message.assert_not_called()

    async def test_scheduled_restart_proceeds_when_discord_requests_fail(self) -> None:
        bot = _restart_bot()
        bot.update_presence.side_effect = RuntimeError("Discord API returned 503")
        bot.rest.create_message.side_effect = RuntimeError("Discord API returned 503")

        with (
            patch("_sys._prepare_restart", new=AsyncMock()),
            patch("_sys._finish_restart", new=AsyncMock()) as finish_restart,
            patch("_sys.mark_pending_process_restart"),
        ):
            await _sys.scheduled_restart(
                bot=bot,
                manager=Mock(spec=App_Manager),
                restart_type="bot",
                reason="Scheduled maintenance restarting `bot` at `04:30`.",
                message_channel_id=1234,
            )

        finish_restart.assert_awaited_once_with(restart_sys=False, ctx=None)


if __name__ == "__main__":
    unittest.main()
