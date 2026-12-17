from __future__ import annotations

from _thread import RLock
from collections.abc import Mapping
from pathlib import Path

import authority_service
import config
from _authority import AuthorityResource
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    parse_user_settings_payload,
    serialize_user_settings_payload,
    validate_user_settings_user_id,
    UserSettingsConflictError,
    user_settings_revision,
)
from user_preferences import (
    ModWebAppearanceSettings as ModWebAppearanceSettings,
)
from user_preferences import (
    ModWebChatSettings as ModWebChatSettings,
)
from user_preferences import (
    ModWebColorScheme as ModWebColorScheme,
)
from user_preferences import (
    ModWebTimestampSettings as ModWebTimestampSettings,
)
from user_preferences import (
    ModWebUserPlateAction as ModWebUserPlateAction,
)
from user_preferences import (
    ModWebUserPlateSettings as ModWebUserPlateSettings,
)
from user_preferences import (
    ModWebUserSettings as ModWebUserSettings,
)


class ModWebUserSettingsStore:
    """Persistent, authority-aware storage for per-user mod-web preferences."""

    def __init__(self, path: Path | None = None) -> None:
        self._path: Path = path or config.USER_SETTINGS
        self._lock: RLock = authority_service.USER_SETTINGS_LOCK
        self._loaded = False
        self._settings_by_user_id: dict[int, ModWebUserSettings] = {}

    def get(self, *, user_id: int, refresh: bool = False) -> ModWebUserSettings:
        validated_user_id: int = validate_user_settings_user_id(user_id)
        if refresh or not self._loaded:
            with self._lock:
                if refresh:
                    self.refresh()
                else:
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
        if not isinstance(settings, ModWebUserSettings):
            raise TypeError("settings must be a ModWebUserSettings instance.")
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
                    user_settings_revision(validated_user_id, settings) != expected_revision
                    if expected_revision is not None
                    else current != settings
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

                next_settings: dict[int, ModWebUserSettings] = dict[int, ModWebUserSettings](self._settings_by_user_id)
                next_settings[validated_user_id] = settings
                self._save(next_settings)
                self._settings_by_user_id = next_settings
                return True

    def refresh(self) -> None:
        with self._lock:
            loaded = self._load()
            if loaded != self._settings_by_user_id:
                self._settings_by_user_id = loaded
            self._loaded = True

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self._settings_by_user_id = self._load()
            self._loaded = True

    def _load(self) -> dict[int, ModWebUserSettings]:
        if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL and not self._path.exists():
            return {}
        payload: dict[str, object] = authority_service.load_authority_json(AuthorityResource.USER_SETTINGS, self._path)
        return parse_user_settings_payload(payload)

    def _save(self, settings_by_user_id: Mapping[int, ModWebUserSettings]) -> None:
        payload: dict[str, object] = serialize_user_settings_payload(settings_by_user_id)
        saved_payload: dict[str, object] = authority_service.save_authority_json(
            AuthorityResource.USER_SETTINGS,
            self._path,
            payload,
        )
        parsed: dict[int, ModWebUserSettings] = parse_user_settings_payload(saved_payload)
        if parsed != settings_by_user_id:
            raise RuntimeError("Saved user settings did not match the requested values.")

__all__ = (
    "ModWebAppearanceSettings",
    "ModWebChatSettings",
    "ModWebColorScheme",
    "ModWebTimestampSettings",
    "ModWebUserPlateAction",
    "ModWebUserPlateSettings",
    "ModWebUserSettings",
    "ModWebUserSettingsStore",
)
