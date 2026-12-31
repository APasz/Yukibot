"""Host-specific lock handling with a simulated Windows runtime."""

from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest

import file_locking


def test_windows_lock_releases_the_same_byte_after_an_error(tmp_path: Path) -> None:
    path = tmp_path / "queue.lock"
    runtime = Mock()
    with (
        patch.object(file_locking, "IS_POSIX", False),
        patch.object(file_locking, "IS_WINDOWS", True),
        patch.object(file_locking, "msvcrt", runtime, create=True),
        pytest.raises(RuntimeError, match="interrupted"),
        file_locking.exclusive_file_lock(path),
    ):
        assert path.read_bytes() == b"\0"
        raise RuntimeError("interrupted")

    descriptor = runtime.locking.call_args_list[0].args[0]
    assert runtime.locking.call_args_list == [
        call(descriptor, runtime.LK_LOCK, 1),
        call(descriptor, runtime.LK_UNLCK, 1),
    ]
