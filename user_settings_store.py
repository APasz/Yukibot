from __future__ import annotations

from _thread import RLock
from collections.abc import Mapping
from pathlib import Path

import authority_service
import config
from _authority import read_json_object, write_json_object
from _errors import require_type
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    ModWebUserSettings,
    UserSettingsConflictError,
    parse_user_settings_payload,
    serialize_user_settings_payload,
    user_settings_revision,
    validate_user_settings_user_id,
)


class ModWebUserSettingsStore:
    """Persistent, authority-aware storage for per-user mod-web preferences."""

    def __init__(self, path: Path | None = None) -> None:
        self._store = authority_service.profile_store if path is None else None
        self._path: Path = path or config.USER_SETTINGS
        self._lock: RLock = authority_service.USER_SETTINGS_LOCK
        self._loaded = False
        self._file_identity: tuple[int, int, int, int] | None = None
        self._settings_by_user_id: dict[int, ModWebUserSettings] = {}

    def get(self, *, user_id: int, refresh: bool = False) -> ModWebUserSettings:
        validated_user_id: int = validate_user_settings_user_id(user_id)
        if self._store:
            return self._store.user_preferences(validated_user_id, refresh=refresh)
        if refresh:
            self.refresh()
        elif not self._loaded:
            with self._lock:
                self._ensure_loaded()
        # Writers replace the entire snapshot only after persistence succeeds.
        return self._settings_by_user_id.get(validated_user_id, DEFAULT_USER_SETTINGS)

    def set(
        self,
        *,
        user_id: int,
        settings: ModWebUserSettings,
        expected_revision: str | None = None,
    ) -> bool:
        validated_user_id: int = validate_user_settings_user_id(user_id)
        require_type(settings, ModWebUserSettings, "settings must be a ModWebUserSettings instance.")
        # model_copy(update=...) bypasses Pydantic validation, including for nested fields.
        if ModWebUserSettings.model_validate(settings.model_dump(warnings="error")) != settings:
            raise ValueError("Settings must be valid and normalized before saving.")
        with self._lock:
            if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
                if expected_revision is None:
                    self._ensure_loaded()
                current = self._settings_by_user_id.get(validated_user_id, DEFAULT_USER_SETTINGS)
                try:
                    saved = authority_service.mutate_remote_user_settings(
                        user_id=validated_user_id,
                        settings=settings,
                        expected_revision=expected_revision,
                    )
                except UserSettingsConflictError:
                    self._loaded = False
                    raise
                self._settings_by_user_id = saved
                self._loaded = True
                return (
                    authority_service.settings_revision(validated_user_id, settings) != expected_revision
                    if expected_revision is not None
                    else current != settings
                )

            if self._store:
                return self._store.save_preferences(
                    validated_user_id,
                    settings,
                    expected_revision,
                    generation=authority_service.access.generation(validated_user_id),
                )
            with authority_service.user_settings_transaction(self._path):
                self.refresh()
                current = self._settings_by_user_id.get(validated_user_id, DEFAULT_USER_SETTINGS)
                if (
                    expected_revision is not None
                    and user_settings_revision(validated_user_id, current) != expected_revision
                ):
                    raise UserSettingsConflictError
                if current == settings:
                    return False

                next_settings = self._settings_by_user_id.copy()
                next_settings[validated_user_id] = settings
                self._save(next_settings)
                self._settings_by_user_id = next_settings
                self._file_identity = None
                return True

    def refresh(self) -> None:
        with self._lock:
            if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
                self._settings_by_user_id = authority_service.load_remote_user_settings(self._path)
            elif self._store:
                self._store.invalidate_preferences()
                return
            else:
                # Atomic replacement changes the inode even for same-size edits in one clock tick.
                try:
                    stat = self._path.stat()
                except FileNotFoundError:
                    identity = None
                else:
                    identity = stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size
                if identity is not None and identity == self._file_identity:
                    return
                loaded = parse_user_settings_payload(read_json_object(self._path)) if identity else {}
                if loaded != self._settings_by_user_id:
                    self._settings_by_user_id = loaded
                self._file_identity = identity
            self._loaded = True

    def invalidate(self) -> None:
        if self._store:
            self._store.invalidate_preferences()
            return
        with self._lock:
            self._loaded = False
            self._file_identity = None

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.refresh()

    def _save(self, settings_by_user_id: Mapping[int, ModWebUserSettings]) -> None:
        write_json_object(self._path, serialize_user_settings_payload(settings_by_user_id))
