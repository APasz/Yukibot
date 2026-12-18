"""Account preferences services and the legacy Settings entry point."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from posixpath import normpath
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException, Request

import config
from _async_utils import run_blocking, wait_with_deferred_cancellation
from _security import Power_Level
from _utils import Utilities
from mod_web_auth import ModWebUser
from user_appearance import APPEARANCE_COLOR_SPECS, default_appearance_colors
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    UserSettingsAuthorityUpgradeRequiredError,
    UserSettingsConflictError,
    user_settings_revision,
)
from web_api.browser import USER_SETTINGS_PATH, safe_next_path
from web_api.user_settings_models import (
    UserSettingsActionOption,
    UserSettingsColorOption,
    UserSettingsConfiguration,
    UserSettingsCountryOption,
    UserSettingsProfile,
    UserSettingsSaveResult,
    UserSettingsTimezoneOption,
)

from .nicegui_protocols import ModWebUi
from .service_base import ModWebServiceSupport
from .user_plate import user_plate_action_spec
from .user_settings import ModWebUserPlateAction, ModWebUserSettings


def _settings_profile(user_id: int, values: ModWebUserSettings) -> UserSettingsProfile:
    return UserSettingsProfile(
        values=values,
        revision=user_settings_revision(user_id, values),
    )


class ModWebStatusUserSettingsMixin(ModWebServiceSupport):
    def _user_settings_viewer(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=Power_Level.guest)

    def authorize_user_settings(self, request: Request) -> None:
        self._user_settings_viewer(request)

    def _build_user_settings_panel(self, *, ui: ModWebUi, user: ModWebUser) -> Callable[[], None]:
        """Keep existing plate buttons and utility deep links pointing to the new page."""
        del user

        def open_settings() -> None:
            ui.run_javascript(
                f"window.location.assign({json.dumps(USER_SETTINGS_PATH + '?next_path=')} + "
                "encodeURIComponent(window.location.pathname + window.location.search + window.location.hash))",
                timeout=0.5,
            )

        return open_settings

    async def user_settings_configuration(
        self, request: Request, next_path: str | None = None
    ) -> UserSettingsConfiguration:
        user = self._user_settings_viewer(request)
        values = await run_blocking(self._backend.user_settings_for, user_id=user.discord_id, refresh=True)
        defaults = default_appearance_colors()
        return_href = safe_next_path(next_path or "/mod-web")
        if normpath(unquote(urlsplit(return_href).path)).rstrip("/") == USER_SETTINGS_PATH:
            return_href = "/mod-web"
        destination = urlsplit(return_href)
        query = parse_qsl(destination.query, keep_blank_values=True)
        if ("utility", "settings") in query:
            return_href = urlunsplit(
                destination._replace(
                    query=urlencode([(key, value) for key, value in query if (key, value) != ("utility", "settings")])
                )
            )
        return UserSettingsConfiguration(
            identity=self.browser_identity_for(user, settings=values),
            profile=_settings_profile(user.discord_id, values),
            defaults=DEFAULT_USER_SETTINGS,
            colors=tuple(
                UserSettingsColorOption(
                    key=spec.key,
                    label=spec.label,
                    default=defaults[spec.key],
                    fallback=spec.fallback,
                )
                for spec in APPEARANCE_COLOR_SPECS
            ),
            countries=tuple(
                UserSettingsCountryOption(value=country, label=country.display_name)
                for country in config.supported_conversion_countries()
            ),
            actions=tuple(
                UserSettingsActionOption(value=spec.action, label=spec.label, icon=spec.icon)
                for spec in map(user_plate_action_spec, ModWebUserPlateAction)
            ),
            return_href=return_href,
        )

    async def save_browser_user_settings(
        self, request: Request, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult:
        user = self._user_settings_viewer(request)
        task = asyncio.create_task(self._save_browser_user_settings(user, payload))
        if await wait_with_deferred_cancellation(task):
            raise asyncio.CancelledError
        return task.result()

    async def _save_browser_user_settings(
        self, user: ModWebUser, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult:
        """Keep writes serialized through authority sync, including disconnected requests."""
        # Resolve fallible account metadata before committing any preference changes.
        identity = self.browser_identity_for(user, settings=payload.values)
        try:
            changed = await run_blocking(
                self._backend.save_user_settings,
                user_id=user.discord_id,
                settings=payload.values,
                expected_revision=payload.revision,
            )
        except UserSettingsConflictError as error:
            raise HTTPException(409, str(error)) from error
        except UserSettingsAuthorityUpgradeRequiredError as error:
            raise HTTPException(503, str(error)) from error
        return UserSettingsSaveResult(
            profile=_settings_profile(user.discord_id, payload.values),
            identity=identity,
            changed=changed,
        )

    async def user_settings_timezones(self, request: Request, query: str) -> tuple[UserSettingsTimezoneOption, ...]:
        self._user_settings_viewer(request)
        options = await run_blocking(Utilities.timezone_selection_options, query)
        return tuple(
            UserSettingsTimezoneOption(
                value=option.value,
                timezone_code=option.timezone_code,
                offset_text=option.offset_text,
                location_text=option.location_text,
            )
            for option in options
        )
