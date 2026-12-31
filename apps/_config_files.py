"""One operation's config roots, effective access and file operations."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import blake2b
from pathlib import Path, PurePosixPath

from pydantic import TypeAdapter

import config
from _file import atomic_create_bytes, atomic_write_bytes, atomic_write_files, has_linked_component
from _security import Power_Level
from ._config_models import (
    MAX_CONFIG_FILE_BYTES, AppConfigFileKind, ConfigAction, ConfigDeleted, ConfigDocument, ConfigEntry, ConfigId,
    ConfigRoot, ConfigRootId, ConfigRootMode, ConfigSelection, ConfigWrite,
)
from ._config_syntax import ConfigSyntax, config_syntax, validate_syntax
from ._instances import AppInstanceStore

DEFAULT_CONFIG_FILE_SUFFIXES = frozenset({
    ".cfg", ".conf", ".ini", ".json", ".properties", ".snbt", ".toml", ".txt", ".yaml", ".yml",
})
_ROOT_ID = TypeAdapter(ConfigRootId)
_FILE_ID = TypeAdapter(ConfigId)
_REVISION_KEY = secrets.token_bytes(32)


class ConfigChangedError(RuntimeError):
    """The document being edited no longer matches its destination."""


class ConfigAccessError(PermissionError):
    """The actor cannot access this config root."""


def prepare_instance_config_update(
    pointer: Path, instance_key: str, updates: Mapping[str, object], *, expected: Mapping[str, object] | None = None,
) -> bytes:
    """Prepare instance metadata for a batch commit with the associated game settings."""
    return AppInstanceStore(pointer).prepare_update(instance_key, updates, expected=expected)


def _valid_segment(part: str) -> bool:
    return (
        not part.startswith(".") and not any(char in part for char in ("\\", ":", "\x00"))
        and (os.name != "nt" or not os.path.isreserved(part))
    )


def _relative_path(raw: str) -> PurePosixPath:
    relative = PurePosixPath(raw)
    if (
        not relative.parts or relative.is_absolute() or relative.as_posix() != raw
        or not all(map(_valid_segment, relative.parts))
    ):
        raise ValueError("Config file path contains an invalid segment.")
    return relative


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def config_revision(path: Path, data: bytes) -> str:
    # Two worlds can have identical relative paths and identical contents.
    digest = blake2b(key=_REVISION_KEY, digest_size=32)
    digest.update(os.fsencode(path))
    digest.update(b"\0")
    digest.update(data)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class AppConfigFileRoot:
    id: str
    label: str
    path: Path
    kind: AppConfigFileKind
    mode: ConfigRootMode = ConfigRootMode.TREE
    suffixes: frozenset[str] = DEFAULT_CONFIG_FILE_SUFFIXES
    read_power_level_override: Power_Level | None = None
    write_power_level_override: Power_Level | None = None
    allow_file_creation: bool = False
    allow_file_deletion: bool = False
    protected_relative_paths: frozenset[str] = frozenset()
    write_notice: str | None = None
    syntax: ConfigSyntax | Callable[[Path], ConfigSyntax] = config_syntax
    content_validator: Callable[[str], None] | None = None
    display_content: Callable[[str], tuple[str, str | None]] | None = None

    def __post_init__(self) -> None:
        _ROOT_ID.validate_python(self.id)
        if not self.label.strip():
            raise ValueError("Config root label must not be empty.")
        if self.mode is ConfigRootMode.FILE and (self.allow_file_creation or self.allow_file_deletion):
            raise ValueError(f"Config root {self.id!r} must be a directory for file management.")
        if self.display_content and self.mode is not ConfigRootMode.FILE:
            raise ValueError("A redacted config must have its own file root.")
        if self.mode is ConfigRootMode.FILE:
            _relative_path(self.path.name)
        for relative in self.protected_relative_paths:
            _relative_path(relative)
        if self.write_notice is not None and not self.write_notice.strip():
            raise ValueError("Config root write notice must be non-empty.")

    def read_level(self, default: Power_Level) -> Power_Level:
        return default if self.read_power_level_override is None else self.read_power_level_override

    def write_level(self, default: Power_Level) -> Power_Level:
        return default if self.write_power_level_override is None else self.write_power_level_override

    def protected(self, relative: str) -> bool:
        return relative in self.protected_relative_paths or (
            os.name == "nt" and any(Path(relative) == Path(name) for name in self.protected_relative_paths)
        )

    def _accepts(self, path: Path) -> bool:
        return not self.suffixes or path.suffix.casefold() in self.suffixes

    def resolve(self, relative_path: str) -> Path:
        relative = _relative_path(relative_path)
        if _linked(self.path):
            raise ValueError("Config roots cannot be links.")
        path = self.path.resolve()
        if self.mode is ConfigRootMode.FILE:
            if relative_path != self.path.name:
                raise ValueError(f"Config file is not in root {self.id}.")
            return path
        if self.mode is ConfigRootMode.DIRECTORY and len(relative.parts) != 1:
            raise ValueError("Config root does not allow nested files.")
        target = path / relative
        if has_linked_component(path, target):
            raise ValueError("Config paths cannot contain links.")
        if not self._accepts(target):
            raise ValueError("Config file suffix is not allowed.")
        return target

    def _candidates(self) -> Iterator[Path]:
        if _linked(self.path):
            return
        if self.mode is ConfigRootMode.FILE:
            yield self.path
            return
        for parent, directories, filenames in self.path.walk():
            directories[:] = [
                name for name in directories if _valid_segment(name) and not (parent / name).is_junction()
            ]
            for name in filenames:
                if _valid_segment(name) and self._accepts(path := parent / name):
                    yield path
            if self.mode is ConfigRootMode.DIRECTORY:
                break

    def files(self) -> Iterator[tuple[Path, os.stat_result]]:
        """Take one metadata snapshot per regular file, ignoring links and concurrent removal."""
        for path in self._candidates():
            try:
                info = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield path, info

    def encode(self, path: Path, content: str) -> bytes:
        data = content.encode(config.STR_ENCODE)
        if len(data) > MAX_CONFIG_FILE_BYTES:
            raise ValueError(f"Config file content exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
        validate_syntax(self.syntax(path) if callable(self.syntax) else self.syntax, content)
        if self.content_validator:
            self.content_validator(content)
        return data


def _check_file(path: Path) -> os.stat_result:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular config file.")
    if info.st_size > MAX_CONFIG_FILE_BYTES:
        raise ValueError(f"Config file exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
    return info


def read_config_file(path: Path) -> tuple[bytes, os.stat_result]:
    info = _check_file(path)
    with path.open("rb") as stream:
        data = stream.read(MAX_CONFIG_FILE_BYTES + 1)
    if len(data) > MAX_CONFIG_FILE_BYTES:
        raise ValueError(f"Config file exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
    return data, info


def read_config_bytes(path: Path) -> bytes:
    return read_config_file(path)[0]


@dataclass(frozen=True, slots=True)
class ConfigFiles:
    roots: tuple[AppConfigFileRoot, ...]
    default_read_level: Power_Level
    default_write_level: Power_Level
    level: Power_Level
    refresh_settings: Callable[[tuple[Path, ...]], str | None] | None = None
    settings_warning: str | None = None
    instance_directory: Path | None = None

    def __post_init__(self) -> None:
        if len({root.id for root in self.roots}) != len(self.roots):
            raise ValueError("Duplicate config root IDs.")

    @property
    def lowest_read_level(self) -> Power_Level:
        default = self.default_read_level
        return min((root.read_level(default) for root in self.roots), default=default)

    def _linked_root(self, root: AppConfigFileRoot) -> bool:
        path = root.path.absolute()
        base = self.instance_directory
        if base is not None and path.is_relative_to(base):
            return has_linked_component(base, path)
        return _linked(path)

    def root(self, root_id: str, *, writing: bool = False) -> AppConfigFileRoot:
        for root in self.roots:
            if root.id != root_id:
                continue
            if self.level < root.read_level(self.default_read_level):
                raise ConfigAccessError("Config read access required.")
            if writing and self.level < root.write_level(self.default_write_level):
                raise ConfigAccessError("Config write access required.")
            if self._linked_root(root):
                raise ValueError("Config roots cannot contain links.")
            return root
        raise FileNotFoundError("Config root is unavailable.")

    def _target(self, file_id: str, *, writing: bool = False) -> tuple[AppConfigFileRoot, Path, str]:
        root_id, _, relative = file_id.partition("/")
        root = self.root(root_id, writing=writing)
        return root, root.resolve(relative), relative

    def _entry(self, root: AppConfigFileRoot, relative: str, info: os.stat_result) -> ConfigEntry:
        actions = [ConfigAction.READ]
        disabled: dict[ConfigAction, str] = {}
        if self.level >= root.write_level(self.default_write_level):
            actions.append(ConfigAction.WRITE)
            if root.allow_file_deletion:
                actions.append(ConfigAction.DELETE)
            if root.protected(relative):
                disabled.update(dict.fromkeys(actions[1:], "Managed by Yukibot."))
        if info.st_size > MAX_CONFIG_FILE_BYTES:
            disabled.update(dict.fromkeys(actions, "File exceeds the editor size limit."))
        return ConfigEntry(
            id=f"{root.id}/{relative}", root_id=root.id, root_label=root.label, kind=root.kind,
            relative_path=relative, size_bytes=info.st_size, modified_at=datetime.fromtimestamp(info.st_mtime, UTC),
            actions=tuple(action for action in actions if action not in disabled), disabled=disabled,
            write_notice=root.write_notice,
        )

    def catalogue(self) -> tuple[tuple[ConfigRoot, ...], tuple[ConfigEntry, ...]]:
        visible: list[ConfigRoot] = []
        files: list[ConfigEntry] = []
        for root in self.roots:
            if self.level < root.read_level(self.default_read_level) or self._linked_root(root):
                continue
            start = len(files)
            for path, info in root.files():
                relative = path.name if root.mode is ConfigRootMode.FILE else path.relative_to(root.path).as_posix()
                files.append(self._entry(root, relative, info))
            can_download = len(files) > start and (
                root.mode is not ConfigRootMode.FILE or ConfigAction.READ in files[-1].actions
            )
            visible.append(ConfigRoot(
                id=root.id, label=root.label, kind=root.kind, mode=root.mode, suffixes=tuple(sorted(root.suffixes)),
                can_create=root.allow_file_creation and self.level >= root.write_level(self.default_write_level),
                can_download=can_download,
            ))
        files.sort(key=lambda item: (item.kind, item.root_label.casefold(), item.relative_path.casefold(), item.id))
        return tuple(visible), tuple(files)

    def read(self, file_id: str) -> ConfigDocument:
        root, path, relative = self._target(file_id)
        data, info = read_config_file(path)
        try:
            text = data.decode(config.STR_ENCODE)
        except UnicodeDecodeError:
            raise ValueError(f"Config file is not valid {config.STR_ENCODE}.") from None
        return self._document(root, path, relative, data, text, self.settings_warning, info)

    def _document(
        self, root: AppConfigFileRoot, path: Path, relative: str, data: bytes, text: str, settings_warning: str | None,
        info: os.stat_result | None = None,
    ) -> ConfigDocument:
        text, warning = root.display_content(text) if root.display_content else (text, None)
        return ConfigDocument(
            file=self._entry(root, relative, info or path.stat(follow_symlinks=False)), content=text,
            revision=config_revision(path, data), warning=warning, settings_warning=settings_warning,
        )

    def _existing(
        self, file_id: str, revision: str | None, *, deleting: bool = False,
    ) -> tuple[AppConfigFileRoot, Path, str]:
        try:
            root, path, relative = self._target(file_id, writing=True)
        except FileNotFoundError:
            if revision is None:
                raise
            raise ConfigChangedError("Config root is no longer available.") from None
        if deleting and not root.allow_file_deletion:
            raise ValueError("Config root does not allow file deletion.")
        if root.protected(relative):
            action = "deleted" if deleting else "modified"
            raise ValueError(f"Managed config file cannot be {action}.")
        return root, path, relative

    @staticmethod
    def _check_revision(path: Path, revision: str | None) -> None:
        if revision is None:
            _check_file(path)
            return
        try:
            data = read_config_bytes(path)
        except (FileNotFoundError, ValueError):
            raise ConfigChangedError("Config file is no longer available.") from None
        if revision != config_revision(path, data):
            raise ConfigChangedError("Config file changed. Reload before continuing.")

    def write(self, file_id: str, content: str, *, revision: str | None) -> ConfigDocument:
        root, path, relative = self._existing(file_id, revision)
        data = root.encode(path, content)
        try:
            atomic_write_bytes(path, data, before_replace=lambda: self._check_revision(path, revision))
        except FileNotFoundError:
            if revision is None:
                raise
            raise ConfigChangedError("Config file is no longer available.") from None
        return self._document(root, path, relative, data, content, self._refresh(path))

    def write_batch(
        self, updates: Sequence[ConfigSelection], *, before_replace: Callable[[], None] | None = None,
    ) -> dict[str, str]:
        """Check all selections at publication and stage only the supplied writes."""
        pending: dict[Path, bytes] = {}
        reviewed: dict[Path, str] = {}
        revisions: dict[str, str] = {}
        for update in updates:
            root, path, _ = self._existing(update.id, update.revision)
            if path in reviewed:
                raise ValueError("Duplicate config destination.")
            reviewed[path] = update.revision
            if not isinstance(update, ConfigWrite):
                revisions[update.id] = update.revision
                continue
            # Batch staging reads originals for rollback before the final revision check.
            try:
                _check_file(path)
            except (FileNotFoundError, ValueError):
                raise ConfigChangedError("Config file is no longer available.") from None
            data = root.encode(path, update.content)
            revisions[update.id] = config_revision(path, data)
            if revisions[update.id] != update.revision:
                pending[path] = data

        def check_revisions() -> None:
            if before_replace is not None:
                before_replace()
            for path, revision in reviewed.items():
                self._check_revision(path, revision)

        try:
            atomic_write_files(pending, before_replace=check_revisions)
        except FileNotFoundError:
            raise ConfigChangedError("Config file is no longer available.") from None
        if pending:
            self._refresh(*pending)
        return revisions

    def create(self, root_id: str, relative: str, content: str) -> ConfigDocument:
        root = self.root(root_id, writing=True)
        _FILE_ID.validate_python(f"{root_id}/{relative}")
        path = root.resolve(relative)
        if not root.allow_file_creation:
            raise ValueError("Config root does not allow file creation.")
        if root.protected(relative):
            raise ValueError("Managed config file cannot be created.")
        data = root.encode(path, content)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_create_bytes(path, data)
        return self._document(root, path, relative, data, content, self._refresh(path))

    def _refresh(self, *paths: Path) -> str | None:
        return self.refresh_settings(paths) if self.refresh_settings else None

    def delete(self, file_id: str, *, revision: str) -> ConfigDeleted:
        root, path, relative = self._existing(file_id, revision, deleting=True)
        self._check_revision(path, revision)
        path.unlink()
        return ConfigDeleted(
            id=file_id, message=f"Deleted {root.label} / {relative}.", settings_warning=self._refresh(path),
        )
