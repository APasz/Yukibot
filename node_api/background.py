"""Own a node task independently of the request that started it."""

from collections.abc import Callable, Coroutine
from typing import Self

from _async_utils import cancel_task_threadsafe, create_deferred_task


class BackgroundJob[T]:
    """One task with a domain-specific immutable snapshot, retained by its service."""

    def __init__(
        self, status: T, run: Callable[[Self], Coroutine[object, object, None]], *, name: str
    ) -> None:
        self.status = status
        self.task = create_deferred_task(run(self), name=name)

    def interrupt(self) -> None:
        cancel_task_threadsafe(self.task)
