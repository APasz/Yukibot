"""Blueprint filenames and pairing rules shared by storage and the upload clients."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

_INVALID_NAME_CHARACTERS: Final = frozenset("'<>:\"|?*")


class AppBlueprintFileType(StrEnum):
    MODULE = ".sbp"
    CONFIG = ".sbpcfg"


MAX_BLUEPRINT_FILES: Final = len(AppBlueprintFileType)


@dataclass(frozen=True, slots=True, kw_only=True)
class AppBlueprintEntry:
    id: str
    size_bytes: int
    modified_at: datetime
    uploaded_by_user_id: int | None
    ownership_conflict: bool = False
    config_file: "AppBlueprintEntry | None" = None

    @property
    def relative_path(self) -> str:
        return self.id

    @property
    def label(self) -> str:
        return self.id.partition("/")[2]

    @property
    def session_name(self) -> str:
        return self.id.partition("/")[0]

    def can_delete(self, actor_user_id: int, *, sudo: bool) -> bool:
        if sudo:
            return True
        if self.ownership_conflict or self.uploaded_by_user_id != actor_user_id:
            return False
        return self.config_file is None or self.config_file.can_delete(actor_user_id, sudo=sudo)


def _component(raw: str, kind: str) -> str:
    if not raw or raw in {".", ".."} or "/" in raw or "\\" in raw or any(ord(char) < 32 for char in raw):
        raise ValueError(f"Blueprint {kind} must be a single path component.")
    return raw


def validate_blueprint_session_name(raw: str) -> str:
    if raw != raw.strip() or ":" in raw:
        raise ValueError("Invalid blueprint session name.")
    return _component(raw, "session name")


type BlueprintFileKey = tuple[str, AppBlueprintFileType]


def blueprint_file_key(filename: str) -> BlueprintFileKey:
    """Pair exact stems and case-insensitive extensions, including legacy names."""
    stem, dot, suffix = _component(filename, "filename").rpartition(".")
    if not stem:
        raise ValueError("Blueprint filename must include a name before the extension.")
    try:
        return stem, AppBlueprintFileType(dot + suffix.casefold())
    except ValueError:
        raise ValueError(f"Unsupported blueprint file type: {filename}") from None


def normalise_blueprint_file_id(raw: str) -> str:
    session, _, filename = raw.partition("/")
    _component(session, "session name")
    blueprint_file_key(filename)
    return raw


def _upload_stem(filename: str, expected: AppBlueprintFileType) -> str:
    stem, kind = blueprint_file_key(filename)
    if kind is not expected:
        raise ValueError(f"Expected a {expected} blueprint file.")
    if filename != filename.strip() or stem != stem.strip(" ."):
        raise ValueError("Blueprint names must not start or end with a space or period.")
    if _INVALID_NAME_CHARACTERS.intersection(stem):
        raise ValueError("Blueprint names contain unsupported characters.")
    return stem


@dataclass(frozen=True, slots=True)
class BlueprintUploadPair:
    module_filename: str
    config_filename: str | None = None

    def __post_init__(self) -> None:
        module = _upload_stem(self.module_filename, AppBlueprintFileType.MODULE)
        if self.config_filename is not None:
            config = _upload_stem(self.config_filename, AppBlueprintFileType.CONFIG)
            if config != module:
                raise ValueError("Blueprint config filename must match the blueprint module filename.")


def classify_blueprint_upload_filenames(filenames: Sequence[str]) -> BlueprintUploadPair:
    if len(filenames) > MAX_BLUEPRINT_FILES:
        raise ValueError("Blueprint upload accepts one .sbp and one optional matching .sbpcfg file.")
    files: dict[AppBlueprintFileType, str] = {}
    for name in filenames:
        _, kind = blueprint_file_key(name)
        if kind in files:
            raise ValueError(f"Blueprint upload accepts only one {kind} file.")
        files[kind] = name
    if AppBlueprintFileType.MODULE not in files:
        raise ValueError("Blueprint upload requires a .sbp module file.")
    return BlueprintUploadPair(files[AppBlueprintFileType.MODULE], files.get(AppBlueprintFileType.CONFIG))
