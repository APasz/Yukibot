"""Filesystem identity for reviewed mod selections and archive inputs."""

import hashlib
import os
import stat
from pathlib import Path

from fastapi import HTTPException

from apps._mod import Mod, Mod_Manager
from .mod import NodeModEntry


def artifact_state(path: Path) -> tuple[int, str]:
    """Collect size and a change token in one traversal, never following directory links."""
    digest = hashlib.sha256()

    def scan(pointer: Path | os.DirEntry[str]) -> int:
        try:
            info = pointer.stat()
        except FileNotFoundError:
            return 0
        # A rollback may move an intact directory back into place, changing only its ctime.
        changed_at = info.st_ctime_ns if stat.S_ISREG(info.st_mode) else None
        identity = pointer.name, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed_at
        digest.update(repr(identity).encode("utf-8", "surrogateescape"))
        if stat.S_ISREG(info.st_mode):
            return info.st_size
        if not stat.S_ISDIR(info.st_mode) or pointer.is_symlink():
            return 0
        with os.scandir(pointer) as directory:
            children = sorted(directory, key=lambda item: item.name)
        return sum(scan(child) for child in children)

    return scan(path), digest.hexdigest()


def installation_state(mod: Mod) -> tuple[str, str]:
    return mod.cfg.installation_id.hex, artifact_state(mod.storage_path)[1]


def reviewed_mod(manager: Mod_Manager, entry: NodeModEntry) -> Mod:
    """Resolve and restat a reviewed installation while holding the mutation lock."""
    mod = manager.index.get(entry.name)
    expected = entry.reference.source_key, entry.artifact_revision
    if mod is None or installation_state(mod) != expected:
        raise HTTPException(412, "The selected installation changed. Refresh before retrying.")
    return mod
