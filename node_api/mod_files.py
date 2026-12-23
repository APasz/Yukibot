"""Filesystem identity for reviewed mod selections and archive inputs."""

from _file import artifact_state as artifact_state

from fastapi import HTTPException

from apps._mod import Mod, Mod_Manager
from .mod import NodeModEntry


def installation_state(mod: Mod) -> tuple[str, str]:
    return mod.cfg.installation_id.hex, artifact_state(mod.storage_path)[1]


def reviewed_mod(manager: Mod_Manager, entry: NodeModEntry) -> Mod:
    """Resolve and restat a reviewed installation while holding the mutation lock."""
    mod = manager.index.get(entry.name)
    expected = entry.reference.source_key, entry.artifact_revision
    if mod is None or installation_state(mod) != expected:
        raise HTTPException(412, "The selected installation changed. Refresh before retrying.")
    return mod
