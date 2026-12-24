"""Platform-specific process control for apps and their launchers."""

import asyncio
import os
import signal
import subprocess


def signal_app_process(
    process: subprocess.Popen[str] | asyncio.subprocess.Process, *, group: bool, force: bool,
) -> None:
    """Stop a launcher and its process group when supported, or just the stored process."""
    kill_group = os.killpg if group and os.name == "posix" else None
    if kill_group is not None:
        kill_group(process.pid, signal.Signals["SIGKILL" if force else "SIGTERM"])
    elif force:
        process.kill()
    else:
        process.terminate()
