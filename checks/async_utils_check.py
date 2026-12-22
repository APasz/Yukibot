import asyncio
import inspect
from collections.abc import Coroutine, Iterator
from threading import Event, Thread
from typing import Literal
from unittest.mock import Mock

import pytest

from _async_utils import run_blocking_cancellable, run_on_loop


@pytest.fixture
def owner_loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    ready = Event()
    loop.call_soon(ready.set)
    thread = Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        assert ready.wait(2)
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        assert not thread.is_alive()
        loop.close()


@pytest.mark.parametrize("configured", (False, True))
def test_local_work_keeps_the_calling_task_and_result(configured: bool) -> None:
    async def exercise() -> None:
        caller = asyncio.current_task()
        result = object()

        async def operation() -> object:
            assert asyncio.current_task() is caller
            return result

        loop = asyncio.get_running_loop() if configured else None
        assert await run_on_loop(loop, operation) is result

    asyncio.run(exercise())


@pytest.mark.parametrize("closed", (False, True))
def test_unavailable_loop_does_not_create_work(closed: bool) -> None:
    loop = asyncio.new_event_loop()
    if closed:
        loop.close()

    async def operation() -> None:
        raise AssertionError("Unavailable loops must not run app operations")

    async def exercise() -> None:
        factory = Mock(side_effect=operation)
        with pytest.raises(RuntimeError, match="runtime loop is not running"):
            await run_on_loop(loop, factory)
        factory.assert_not_called()

    try:
        asyncio.run(exercise())
    finally:
        loop.close()


@pytest.mark.parametrize("method", ("call_soon_threadsafe", "create_task"))
def test_rejected_work_propagates_the_error_and_closes_the_coroutine(
    owner_loop: asyncio.AbstractEventLoop,
    monkeypatch: pytest.MonkeyPatch,
    method: Literal["call_soon_threadsafe", "create_task"],
) -> None:
    async def operation() -> None:
        raise AssertionError("Rejected work must not run")

    async def exercise() -> None:
        work: Coroutine[object, object, None] | None = None

        def create() -> Coroutine[object, object, None]:
            nonlocal work
            work = operation()
            return work

        with monkeypatch.context() as patch:
            patch.setattr(owner_loop, method, Mock(side_effect=RuntimeError("work rejected")))
            with pytest.raises(RuntimeError, match="work rejected"):
                await run_on_loop(owner_loop, create)
        if method == "call_soon_threadsafe":
            assert work is None
        else:
            assert work is not None
            assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED

    asyncio.run(exercise())


def test_cancellation_before_remote_work_starts_waits_and_closes_the_coroutine(
    owner_loop: asyncio.AbstractEventLoop,
) -> None:
    blocked = Event()
    release = Event()

    def block() -> None:
        blocked.set()
        assert release.wait(2)

    owner_loop.call_soon_threadsafe(block)
    assert blocked.wait(2)

    async def operation() -> None:
        raise AssertionError("Work cancelled before startup must not run")

    async def exercise() -> None:
        work: Coroutine[object, object, None] | None = None

        def create() -> Coroutine[object, object, None]:
            nonlocal work
            work = operation()
            return work

        task = asyncio.create_task(run_on_loop(owner_loop, create))
        try:
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert work is not None
        assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED

    try:
        asyncio.run(exercise())
    finally:
        release.set()


def test_cancellation_before_dispatch_does_not_create_work() -> None:
    async def exercise() -> None:
        factory = Mock()
        task = asyncio.create_task(run_on_loop(None, factory))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        factory.assert_not_called()

    asyncio.run(exercise())


def test_cancelled_worker_finishes_cleanup_before_returning() -> None:
    async def exercise() -> None:
        started = asyncio.Event()
        cleaning = asyncio.Event()
        cancelled = Event()
        release = Event()
        finished = Event()
        loop = asyncio.get_running_loop()

        def worker() -> None:
            loop.call_soon_threadsafe(started.set)
            assert cancelled.wait(2)
            loop.call_soon_threadsafe(cleaning.set)
            assert release.wait(2)
            finished.set()
            raise ValueError("Worker stopped")

        task = asyncio.create_task(run_blocking_cancellable(cancelled, worker))
        try:
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            await asyncio.wait_for(cleaning.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(exercise())
