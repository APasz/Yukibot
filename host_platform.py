"""Host capabilities shared by startup and filesystem operations."""

import os
from pathlib import Path
from typing import Protocol, runtime_checkable

IS_WINDOWS = os.name == "nt"
IS_POSIX = os.name == "posix"


@runtime_checkable
class PosixOwnership(Protocol):
    def geteuid(self) -> int: ...
    def getegid(self) -> int: ...
    def chown(self, path: Path, uid: int, gid: int, /, *, follow_symlinks: bool) -> None: ...


def posix_ownership() -> PosixOwnership:
    """Check ownership support once before traversing an installation."""
    if not IS_POSIX or not isinstance(os, PosixOwnership):
        raise NotImplementedError("POSIX file ownership is unavailable on this platform.")
    return os
