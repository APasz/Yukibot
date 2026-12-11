from __future__ import annotations

import asyncio
import contextvars
import functools
import os
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import ParamSpec, TypeVar

_P = ParamSpec("_P")
_T = TypeVar("_T")

_BLOCKING_WORKER_COUNT = min(32, (os.cpu_count() or 1) + 4)
_BLOCKING_EXECUTOR = ThreadPoolExecutor(
    max_workers=_BLOCKING_WORKER_COUNT,
    thread_name_prefix="yukibot-blocking",
)
_BLOCKING_RESULT_POLL_SECONDS = 0.005


def _submit_blocking(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> Future[_T]:
    context = contextvars.copy_context()
    call = functools.partial(context.run, func, *args, **kwargs)
    return _BLOCKING_EXECUTOR.submit(call)


async def _blocking_result(future: Future[_T]) -> _T:
    while not future.done():
        await asyncio.sleep(_BLOCKING_RESULT_POLL_SECONDS)
    return future.result()


async def wait_with_deferred_cancellation(future: asyncio.Future[_T]) -> bool:
    """Finish owned work and report cancellation so its caller can complete cleanup."""

    cancellation_requested = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            cancellation_requested = True
    future.result()
    return cancellation_requested


async def run_on_loop(
    loop: asyncio.AbstractEventLoop | None, operation: Callable[[], Coroutine[object, object, _T]],
) -> _T:
    """Run on the owning loop and retain cancelled work until cleanup finishes."""
    if loop is None or loop is asyncio.get_running_loop():
        return await operation()
    if not loop.is_running():
        raise RuntimeError("App runtime loop is not running.")

    completion: Future[_T] = Future()
    task: asyncio.Task[_T] | None = None

    def complete(completed: asyncio.Task[_T]) -> None:
        try:
            result = completed.result()
        except BaseException as error:
            completion.set_exception(error)
        else:
            completion.set_result(result)

    def start() -> None:
        nonlocal task
        work: Coroutine[object, object, _T] | None = None
        try:
            work = operation()
            task = loop.create_task(work)
        except BaseException as error:
            if work is not None:
                work.close()
            completion.set_exception(error)
        else:
            task.add_done_callback(complete)

    def cancel() -> None:
        if task is not None:
            task.cancel()

    loop.call_soon_threadsafe(start)
    result = asyncio.wrap_future(completion)
    try:
        return await asyncio.shield(result)
    except asyncio.CancelledError:
        # Cancelling a proxy future does not wait for the remote task's cleanup.
        loop.call_soon_threadsafe(cancel)
        try:
            await wait_with_deferred_cancellation(result)
        except asyncio.CancelledError:
            pass
        raise


async def run_blocking(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    future = _submit_blocking(func, *args, **kwargs)
    try:
        return await _blocking_result(future)
    except BaseException:
        future.cancel()
        raise


async def run_blocking_cancellable(
    cancelled: Event, func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs,
) -> _T:
    """Signal cancellation and retain ownership until the worker has stopped."""
    future = _submit_blocking(func, *args, **kwargs)
    try:
        return await _blocking_result(future)
    except asyncio.CancelledError:
        cancelled.set()
        future.cancel()
        while not future.done():
            try:
                await asyncio.sleep(_BLOCKING_RESULT_POLL_SECONDS)
            except asyncio.CancelledError:
                continue
        # The original cancellation takes precedence over the worker's result.
        raise


def shutdown_blocking_executor(*, wait: bool = False, cancel_futures: bool = True) -> None:
    _BLOCKING_EXECUTOR.shutdown(wait=wait, cancel_futures=cancel_futures)
