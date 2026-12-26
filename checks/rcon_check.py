from __future__ import annotations

import asyncio
import threading
import unittest
from typing import cast
from unittest.mock import AsyncMock, patch

from factorio_rcon import AsyncRCONClient, RCONConnectError

from apps._rcon import RconClient


class _FakeAsyncRcon:
    def __init__(self) -> None:
        self.active_commands = 0
        self.max_active_commands = 0
        self.commands: list[str] = []
        self.command_loops: list[asyncio.AbstractEventLoop] = []

    async def send_command(self, command: str) -> str:
        self.commands.append(command)
        self.command_loops.append(asyncio.get_running_loop())
        self.active_commands += 1
        self.max_active_commands = max(self.max_active_commands, self.active_commands)
        await asyncio.sleep(0)
        self.active_commands -= 1
        return command

    async def close(self) -> None:
        return None


class RconClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_clients_for_the_same_app_keep_their_own_configuration(self) -> None:
        def alive() -> bool:
            return True

        with patch("apps._rcon.config.env_opt", return_value="secret"):
            first = RconClient(alive, 25575, "PRIMARY", max_attempts=1)
            second = RconClient(alive, 25575, "SECONDARY", max_attempts=2)
        self.assertIsNot(first, second)
        self.assertEqual(second._password_env, "SECONDARY")
        self.assertEqual(second._max_attempts, 2)

    async def test_connect_timeout_retries_and_never_marks_an_unready_client_connected(self) -> None:
        relay = self._connected_relay()
        await relay.teardown()
        relay._max_attempts = 2
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.connect.side_effect = TimeoutError
        with (
            patch("apps._rcon.AsyncRCONClient", return_value=transport),
            patch("apps._rcon.asyncio.sleep", new_callable=AsyncMock),
            self.assertRaises(RuntimeError),
        ):
            await relay.setup()
        self.assertEqual(transport.connect.await_count, 2)
        self.assertEqual(transport.close.await_count, 2)
        self.assertFalse(relay.is_connected)

    def test_reply_timeout_defaults_and_validation(self) -> None:
        with patch("apps._rcon.config.env_opt", return_value="secret"):
            self.assertEqual(RconClient(lambda: True, 25575)._reply_timeout_seconds, 60)
            for value in (0, -1, float("nan"), float("inf")):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    RconClient(lambda: True, 25575, reply_timeout_seconds=value)

    def test_empty_quoted_password_is_rejected_before_connecting(self) -> None:
        with patch("apps._rcon.config.env_opt", return_value='"  "'), self.assertRaisesRegex(ValueError, "empty"):
            RconClient(lambda: True, 25575)

    async def test_stalled_request_closes_connection_and_releases_next_command_without_replay(self) -> None:
        async def stall(_command: object) -> None:
            await asyncio.Event().wait()

        for command in ("save-all", {"players": "list", "clock": "time query gametime"}):
            with self.subTest(command=command), patch("apps._rcon.config.env_opt", return_value="secret"):
                relay = RconClient(lambda: True, 25575, reply_timeout_seconds=0.02)
                stalled = AsyncMock(spec=AsyncRCONClient)
                stalled.send_command.side_effect = stalled.send_commands.side_effect = stall
                relay._rcon = stalled
                replacement = AsyncMock(spec=AsyncRCONClient)
                replacement.send_command.return_value = "ready"
                with (
                    patch("apps._rcon.AsyncRCONClient", return_value=replacement),
                    self.assertLogs("apps._rcon", level="WARNING") as captured,
                ):
                    first, second = await asyncio.wait_for(
                        asyncio.gather(relay.send(command), relay.send("next")), 1,
                    )
                self.assertIn("timeout_seconds=0.02", " ".join(captured.output))
                self.assertIsNone(first)
                self.assertEqual(second, "ready")
                stalled.close.assert_awaited_once()
                replacement.send_command.assert_awaited_once_with("next")
                replacement.send_commands.assert_not_awaited()

    async def test_process_exit_during_reconnect_cannot_deliver_a_command(self) -> None:
        relay = self._connected_relay()
        await relay.teardown()
        transport = AsyncMock(spec=AsyncRCONClient)

        async def stop() -> None:
            relay.app_alive = lambda: False

        transport.connect.side_effect = stop
        with patch("apps._rcon.AsyncRCONClient", return_value=transport):
            self.assertIsNone(await relay.send("list"))
        transport.send_command.assert_not_awaited()
        transport.close.assert_awaited_once()
        self.assertFalse(relay.is_connected)

    async def test_close_error_preserves_cancellation_and_omits_payload(self) -> None:
        relay = self._connected_relay(log_payloads=False)
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.send_command.side_effect = asyncio.CancelledError
        transport.close.side_effect = OSError("private data")
        relay._rcon = transport
        with self.assertLogs("apps._rcon", level="WARNING") as captured, self.assertRaises(asyncio.CancelledError):
            await relay.send("/time")
        self.assertNotIn("private", " ".join(captured.output))
        self.assertFalse(relay.is_connected)

    def _start_worker_loop(self) -> tuple[asyncio.AbstractEventLoop, threading.Thread]:
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _run_loop() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

        thread = threading.Thread(target=_run_loop, name="rcon-worker-loop", daemon=True)
        thread.start()
        self.assertTrue(ready.wait(timeout=2))

        def _cleanup() -> None:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

        self.addCleanup(_cleanup)
        return loop, thread

    @staticmethod
    def _connected_relay(*, log_payloads: bool = True) -> RconClient:
        with patch("apps._rcon.config.env_opt", return_value="secret"):
            relay = RconClient(lambda: True, 25575, log_payloads=log_payloads)
        relay._rcon = cast(AsyncRCONClient, _FakeAsyncRcon())
        return relay

    @patch("apps._rcon.config.SILENT_DEBUG", False)
    async def test_metadata_only_logs_omit_commands_results_and_transport_errors(self) -> None:
        relay = self._connected_relay(log_payloads=False)
        transport = AsyncMock(spec=AsyncRCONClient)
        relay._rcon = transport
        command = "/yuki parse-map-exchange >>>private<<<"
        transport.send_command.side_effect = ["private settings", ValueError("private error")]
        transport.send_commands.return_value = {"private key": "private result"}
        with self.assertLogs("apps._rcon", level="DEBUG") as captured:
            self.assertEqual(await relay.send(command), "private settings")
            self.assertEqual(await relay.send({"private key": command}), {"private key": "private result"})
            self.assertIsNone(await relay.send(command, reconnect_on_failure=False))
        output = " ".join(captured.output)
        self.assertNotIn("private", output)
        self.assertIn("commands=1", output)
        self.assertIn("ValueError", output)

    @patch("apps._rcon.config.SILENT_DEBUG", False)
    async def test_payload_logging_is_retained_for_other_clients(self) -> None:
        relay = self._connected_relay()
        with self.assertLogs("apps._rcon", level="DEBUG") as captured:
            await relay.send("time query gametime")
        self.assertIn("time query gametime", " ".join(captured.output))

    async def test_send_failure_reconnects_without_replaying_the_command(self) -> None:
        relay = self._connected_relay(log_payloads=False)
        broken = AsyncMock(spec=AsyncRCONClient)
        broken.send_command.side_effect = ConnectionError("lost reply")
        relay._rcon = broken
        replacement = AsyncMock(spec=AsyncRCONClient)
        replacement.send_command.return_value = "ready"
        with patch("apps._rcon.AsyncRCONClient", return_value=replacement):
            self.assertIsNone(await relay.send("/yuki say Alice|hello"))
            broken.close.assert_awaited_once()
            replacement.connect.assert_awaited_once()
            self.assertTrue(relay.is_connected)
            self.assertEqual(await relay.send("/time"), "ready")
            replacement.send_command.assert_awaited_once_with("/time")

    async def test_no_reconnect_never_opens_a_new_connection(self) -> None:
        relay = self._connected_relay()
        await relay.teardown()
        with patch("apps._rcon.AsyncRCONClient") as client:
            self.assertIsNone(await relay.send("/yuki map-exchange", reconnect_on_failure=False))
            client.assert_not_called()

    async def test_failed_recovery_does_not_stop_polling_or_queue_startup_retries(self) -> None:
        relay = self._connected_relay(log_payloads=False)
        await relay.teardown()
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.connect.side_effect = [RCONConnectError("private reply"), None]
        transport.send_command.return_value = "ready"
        with (
            patch("apps._rcon.AsyncRCONClient", return_value=transport),
            patch("apps._rcon.asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertLogs("apps._rcon", level="WARNING") as captured,
        ):
            self.assertIsNone(await relay.send("/players online"))
            self.assertFalse(relay.is_connected)
            self.assertEqual(await relay.send("/time"), "ready")
        sleep.assert_not_awaited()
        transport.send_command.assert_awaited_once_with("/time")
        self.assertNotIn("private reply", " ".join(captured.output))

    async def test_setup_waits_only_between_attempts_and_reuses_a_connected_client(self) -> None:
        relay = self._connected_relay()
        await relay.teardown()
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.connect.side_effect = [RCONConnectError("refused"), None]
        with (
            patch("apps._rcon.AsyncRCONClient", return_value=transport),
            patch("apps._rcon.asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            await relay.setup()
            await relay.setup()
            self.assertTrue(relay.is_connected)
            sleep.assert_awaited_once()
            self.assertEqual(transport.connect.await_count, 2)

    async def test_cancelled_receive_releases_connection_before_next_command(self) -> None:
        relay = self._connected_relay()
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.send_command.side_effect = asyncio.CancelledError
        relay._rcon = transport
        with self.assertRaises(asyncio.CancelledError):
            await relay.send("/yuki map-exchange", reconnect_on_failure=False)
        transport.close.assert_awaited_once()
        self.assertFalse(relay.is_connected)

    async def test_failed_setup_cannot_signal_ready_or_log_private_content(self) -> None:
        relay = self._connected_relay(log_payloads=False)
        await relay.teardown()
        transport = AsyncMock(spec=AsyncRCONClient)
        transport.connect.side_effect = ValueError("private response")
        with (
            patch("apps._rcon.AsyncRCONClient", return_value=transport),
            patch("apps._rcon.asyncio.sleep", new_callable=AsyncMock),
            self.assertLogs("apps._rcon", level="INFO") as captured,
            self.assertRaises(RuntimeError) as raised,
        ):
            await relay.setup()
        self.assertFalse(relay.is_connected)
        self.assertNotIn("private response", str(raised.exception) + " ".join(captured.output))

    async def test_send_serialises_concurrent_commands(self) -> None:
        relay = self._connected_relay()

        results = await asyncio.gather(
            relay.send("list"),
            relay.send("time query gametime"),
        )

        self.assertEqual(results, ["list", "time query gametime"])
        fake_rcon = cast(_FakeAsyncRcon, relay._rcon)
        self.assertEqual(fake_rcon.commands, ["list", "time query gametime"])
        self.assertEqual(fake_rcon.max_active_commands, 1)

    async def test_send_routes_cross_loop_commands_to_owner_loop(self) -> None:
        owner_loop, _ = self._start_worker_loop()
        relay = self._connected_relay()
        relay._owner_loop = owner_loop

        result = await relay.send("list")

        self.assertEqual(result, "list")
        fake_rcon = cast(_FakeAsyncRcon, relay._rcon)
        self.assertEqual(fake_rcon.commands, ["list"])
        self.assertEqual(fake_rcon.command_loops, [owner_loop])

    async def test_cross_loop_cancellation_waits_for_the_socket_to_close(self) -> None:
        owner_loop, _ = self._start_worker_loop()
        relay = self._connected_relay()
        relay._owner_loop = owner_loop
        transport = AsyncMock(spec=AsyncRCONClient)
        relay._rcon = transport
        current_loop = asyncio.get_running_loop()
        started = asyncio.Event()
        closed = threading.Event()

        async def receive(command: str) -> None:
            current_loop.call_soon_threadsafe(started.set)
            await asyncio.Event().wait()

        async def close() -> None:
            await asyncio.sleep(0.05)
            closed.set()

        transport.send_command.side_effect = receive
        transport.close.side_effect = close
        task = asyncio.create_task(relay.send("/time"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())


if __name__ == "__main__":
    unittest.main()
