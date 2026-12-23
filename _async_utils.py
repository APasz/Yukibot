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


def create_deferred_task(worker: Coroutine[object, object, _T], *, name: str) -> asyncio.Task[_T]:
    """Give the owner time to record the task before its worker can run."""
    try:
        return asyncio.create_task(worker, name=name, eager_start=False)
    except BaseException:
        worker.close()
        raise


def cancel_task_threadsafe(task: asyncio.Task[object]) -> None:
    """Request cancellation once, on the task's loop and after its first scheduled step."""
    def cancel() -> None:
        if not task.done() and not task.cancelling():
            task.cancel()

    loop = task.get_loop()
    if task.done() or loop.is_closed():
        return
    try:
        loop.call_soon_threadsafe(cancel)
    except RuntimeError:
        if not loop.is_closed():
            raise


def _submit_blocking(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> Future[_T]:
    context = contextvars.copy_context()
    call = functools.partial(context.run, func, *args, **kwargs)
    return _BLOCKING_EXECUTOR.submit(call)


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
    return await asyncio.wrap_future(_submit_blocking(func, *args, **kwargs))


async def run_blocking_owned(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Keep locks and temporary files alive until a non-interruptible worker exits."""
    return await run_blocking_cancellable(None, func, *args, **kwargs)


async def run_blocking_cancellable(
    cancelled: Event | None, func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs,
) -> _T:
    """Signal cancellation and retain ownership until the worker has stopped."""
    future = _submit_blocking(func, *args, **kwargs)
    result = asyncio.wrap_future(future)
    try:
        return await asyncio.shield(result)
    except asyncio.CancelledError:
        if cancelled is not None:
            cancelled.set()
        future.cancel()
        try:
            await wait_with_deferred_cancellation(result)
        except (asyncio.CancelledError, Exception):
            # The original cancellation takes precedence over the worker's result.
            pass
        raise


def shutdown_blocking_executor(*, wait: bool = False, cancel_futures: bool = True) -> None:
    _BLOCKING_EXECUTOR.shutdown(wait=wait, cancel_futures=cancel_futures)
