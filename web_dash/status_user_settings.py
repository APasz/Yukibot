"""Account preferences and guest utility defaults."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException, Request

import config
from _async_utils import run_blocking, wait_with_deferred_cancellation
from _security import Power_Level
from _utils import Utilities
from country import Country
from mod_web_auth import ModWebUser
from user_appearance import APPEARANCE_COLOR_SPECS, default_appearance_colors
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    UserSettingsAuthorityUpgradeRequiredError,
    UserSettingsConflictError,
    user_settings_revision,
)
from web_api.user_settings_models import (
    UserSettingsActionOption,
    UserSettingsColorOption,
    UserSettingsConfiguration,
    UserSettingsCountryOption,
    UserSettingsProfile,
    UserSettingsSaveResult,
    UserSettingsTimezoneOption,
)

from .service_base import ModWebServiceSupport
from .user_plate import user_plate_action_spec
from .user_settings import ModWebUserPlateAction, ModWebUserSettings


def _settings_profile(user_id: int, values: ModWebUserSettings) -> UserSettingsProfile:
    return UserSettingsProfile(
        values=values,
        revision=user_settings_revision(user_id, values),
    )


class ModWebStatusUserSettingsMixin(ModWebServiceSupport):
    def authorize_utility(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=Power_Level.guest)

    def utility_country(self, request: Request) -> Country | None:
        user = self.authorize_utility(request)
        return self._backend.user_settings_for(user_id=user.discord_id).country

    def utility_profile(self, request: Request) -> UserSettingsProfile:
        user = self.authorize_utility(request)
        return self._current_profile(user)

    def _current_profile(self, user: ModWebUser) -> UserSettingsProfile:
        return _settings_profile(user.discord_id, self._backend.user_settings_for(user_id=user.discord_id, refresh=True))

    def user_settings_configuration(self, request: Request) -> UserSettingsConfiguration:
        user = self.authorize_utility(request)
        profile = self._current_profile(user)
        defaults = default_appearance_colors()
        return UserSettingsConfiguration(
            identity=self.browser_identity_for(user, settings=profile.values),
            profile=profile,
            defaults=DEFAULT_USER_SETTINGS,
            colors=tuple(
                UserSettingsColorOption(
                    key=spec.key,
                    label=spec.label,
                    default=defaults[spec.key],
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
        )

    async def save_browser_user_settings(
        self, request: Request, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult:
        task = asyncio.create_task(run_blocking(self._save_browser_user_settings, request, payload))
        if await wait_with_deferred_cancellation(task):
            raise asyncio.CancelledError
        return task.result()

    def _save_browser_user_settings(
        self, request: Request, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult:
        """Keep writes serialized through authority sync, including disconnected requests."""
        user = self.authorize_utility(request)
        # Resolve fallible account metadata before committing any preference changes.
        identity = self.browser_identity_for(user, settings=payload.values)
        try:
            changed = self._backend.save_user_settings(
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

    def user_settings_timezones(self, request: Request, query: str) -> tuple[UserSettingsTimezoneOption, ...]:
        self.authorize_utility(request)
        options = Utilities.timezone_selection_options(query)
        return tuple(
            UserSettingsTimezoneOption(
                value=option.value,
                timezone_code=option.timezone_code,
                offset_text=option.offset_text,
                location_text=option.location_text,
            )
            for option in options
        )
