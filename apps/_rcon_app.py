"""Lifecycle shared by game servers that start log readers and poll over RCON."""

from abc import ABCMeta, abstractmethod
from contextlib import AsyncExitStack
from typing import Protocol

from apps._app import App
from apps._config import App_Config
from apps._rcon import RconClient
from apps._tailer import Tailer


class _RuntimeService(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...


class RconApp[Config: App_Config, Players: _RuntimeService, Activities: _RuntimeService](App[Config], metaclass=ABCMeta):
    _relay: RconClient
    _tail: Tailer | None = None
    _players: Players
    _activities: Activities

    @abstractmethod
    async def _start_readers(self) -> None: ...

    @abstractmethod
    async def _wait_for_startup_ready(self) -> None: ...

    async def _check_startup_process(self) -> None:
        if not self.check_running():
            raise RuntimeError(f"{self.name} exited during startup.")

    async def _abort_startup(self) -> None:
        if self.process is not None and self.process.poll() is not None:
            await super().handle_unexpected_stop()
        else:
            await self._terminate()

    async def _start_runtime(self) -> None:
        """Undo partial startup on failure or cancellation. End the process before closing its stdout pipe."""
        self._running = False
        async with AsyncExitStack() as rollback:
            rollback.push_async_callback(self._close_runtime_io)
            rollback.push_async_callback(self._abort_startup)
            await self._start_readers()
            await self._wait_for_startup_ready()
            rollback.push_async_callback(self._players.stop)
            await self._players.start()
            rollback.push_async_callback(self._activities.stop)
            await self._activities.start()
            await self._check_startup_process()
            self._running = True
            rollback.pop_all()

    async def _stop_runtime_services(self) -> None:
        self._running = False
        try:
            await self._activities.stop()
        finally:
            await self._players.stop()

    async def _close_runtime_io(self) -> None:
        tail, self._tail = self._tail, None
        try:
            if tail is not None:
                await tail.stop()
        finally:
            await self._relay.teardown()

    async def handle_unexpected_stop(self) -> None:
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(super().handle_unexpected_stop)
            cleanup.push_async_callback(self._close_runtime_io)
            await self._stop_runtime_services()

    async def kill(self) -> bool:
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(self._close_runtime_io)
            cleanup.push_async_callback(self._terminate)
            await self._stop_runtime_services()
        return True


# AiviA APasz
