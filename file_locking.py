"""Cross-process file locks shared by startup logging and authority storage."""

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from host_platform import IS_POSIX, IS_WINDOWS

if TYPE_CHECKING:
    class _PosixLocks(Protocol):
        LOCK_EX: int
        LOCK_NB: int
        LOCK_UN: int

        def flock(self, fd: int, operation: int, /) -> None: ...

    class _WindowsLocks(Protocol):
        LK_LOCK: int
        LK_NBLCK: int
        LK_UNLCK: int

        def locking(self, fd: int, mode: int, nbytes: int, /) -> None: ...

    fcntl: _PosixLocks
    msvcrt: _WindowsLocks
else:
    if IS_POSIX:
        import fcntl
    elif IS_WINDOWS:
        import msvcrt


@contextmanager
def exclusive_file_lock(path: Path, *, blocking: bool = True) -> Generator[None]:
    """Lock a stable sidecar file across processes, including atomic data-file replacements."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        if IS_POSIX:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(lock_file.fileno(), flags)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        elif IS_WINDOWS:
            if os.fstat(lock_file.fileno()).st_size == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            except PermissionError as error:
                if blocking:
                    raise
                raise BlockingIOError(f"Lock already held: {path}") from error
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            raise NotImplementedError(f"File locking is not supported on {os.name}.")
