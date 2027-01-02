"""Identity and alias services for the standalone browser editor."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException, Request

import authority_service
import config
import identity
import profile_service
from _async_utils import run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _security import Power_Level
from mod_web_auth import ModWebUser
from profile_models import DirectoryQuery, ProfileConflictError, ProfileEdit, UserDirectory
from web_api.aliases_models import (
    AliasConfiguration,
    AliasProfile,
    AliasSaveRequest,
    AliasSaveResult,
    AliasScope,
    AliasValues,
)

from .browser import browser_deployment
from .constants import log
from .service_base import ModWebServiceSupport


class ModWebStatusAliasesMixin(ModWebServiceSupport):
    _alias_save_lock: asyncio.Lock | None = None
    profile_history = staticmethod(profile_service.history)

    def user_directory(self, query: DirectoryQuery) -> UserDirectory:
        directory = profile_service.directory(query)
        if query.change and query.change.affects_settings and not profile_service.store():
            self._backend.invalidate_user_settings()
        return directory

    @property
    def _aliases_lock(self) -> asyncio.Lock:
        if self._alias_save_lock is None:
            self._alias_save_lock = asyncio.Lock()
        return self._alias_save_lock

    def _alias_known_scopes(self) -> tuple[str, ...]:
        scopes = {scope.value for scope in config.AppScopes}
        if self._manager is not None:
            scopes.update(scope.strip().lower() for scope in self._manager.list_known_scopes() if scope.strip())
        return tuple(sorted(scopes, key=str.casefold))

    def _can_edit_profile(self, viewer: ModWebUser, user_id: int) -> bool:
        if user_id == viewer.discord_id:
            return True
        return self._user_has_level(viewer, Power_Level.sudo) and (
            self._acl is None or self._acl.can_manage_target(viewer.discord_id, user_id)
        )

    def _alias_viewer(self, request: Request, user_id: int | None = None) -> ModWebUser:
        viewer = self._require_http_user(request=request, required_level=Power_Level.visitor)
        if user_id is not None and not self._can_edit_profile(viewer, user_id):
            raise HTTPException(403, "You cannot edit this profile.")
        return viewer

    def _alias_profile(self, cache: identity.Name_Cache, user_id: int, viewer: ModWebUser) -> AliasProfile:
        own = user_id == viewer.discord_id
        names = cache.by_id.get(user_id)
        if names is None:
            if not own:
                raise HTTPException(404, "Profile not found. To create one, select Add user on the Users page.")
            names = identity.UserNames()
        values = AliasValues.from_names(names, self._alias_known_scopes())
        level_label = None
        if own:
            level_label = self._user_level_label(viewer)
        elif self._acl is not None:
            level_label = self._acl.assigned_level(user_id).name.title()
        return AliasProfile(
            user_id=str(user_id),
            label=next(iter(names.labels()), viewer.display_name if own else str(user_id)),
            avatar_hash=names.avatar_hash,
            level_label=level_label,
            is_manual=names.is_manual,
            values=values,
            revision=values.revision(generation=authority_service.access.generation(user_id)),
            read_only=not self._can_edit_profile(viewer, user_id),
        )

    async def alias_configuration(self, request: Request) -> AliasConfiguration:
        viewer = self._alias_viewer(request)
        scope_labels = {scope.value: scope.display_name for scope in config.AppScopes}
        scopes = (AliasScope(key=key, label=scope_labels.get(key, key)) for key in self._alias_known_scopes())
        async with self._aliases_lock:
            return AliasConfiguration(
                identity=await run_blocking_owned(self.browser_identity_for, viewer),
                deployment=browser_deployment(),
                can_manage_users=self._user_has_level(viewer, Power_Level.sudo),
                scopes=sorted(scopes, key=lambda scope: scope.label.casefold()),
            )

    async def alias_profile(self, request: Request, user_id: int) -> AliasProfile:
        viewer = self._alias_viewer(request)
        if user_id != viewer.discord_id and not self._user_has_level(viewer, Power_Level.admin):
            raise HTTPException(403, "Admin access is required to view other profiles.")
        async with self._aliases_lock:
            cache = identity.Name_Cache()
            if profile_service.active() and config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
                try:
                    await self._sync_name_cache_with_authority_if_remote_async(name_cache=cache)
                except (OSError, RuntimeError) as error:
                    raise HTTPException(503, "Cannot refresh the profile. Try again.") from error
            elif profile_service.store():
                await run_blocking_owned(cache.sync_profile_id, user_id)
            return self._alias_profile(cache, user_id, viewer)

    async def save_alias_profile(self, request: Request, user_id: int, payload: AliasSaveRequest) -> AliasSaveResult:
        viewer = self._alias_viewer(request, user_id)
        if payload.create_manual and not self._user_has_level(viewer, Power_Level.sudo):
            raise HTTPException(403, "Creating manual users requires sudo access.")
        if payload.manual_display_name and not payload.create_manual:
            raise HTTPException(422, "Manual display name is only valid for a new manual user.")
        if payload.create_manual != (payload.expected_revision is None):
            raise HTTPException(422, "Existing profiles require a saved revision; new profiles must not have one.")
        scopes = set(self._alias_known_scopes())
        if set(payload.values.app_aliases) != scopes:
            raise HTTPException(422, "App scopes have changed. Reload the page before saving.")
        task = asyncio.create_task(self._save_alias_profile(user_id, payload, viewer))
        if await wait_with_deferred_cancellation(task):
            raise asyncio.CancelledError
        return task.result()

    async def _save_alias_profile(self, user_id: int, payload: AliasSaveRequest, viewer: ModWebUser) -> AliasSaveResult:
        """Retain the save lock until cache writes and authority sync finish, even after disconnects."""
        async with self._aliases_lock:
            cache = identity.Name_Cache()
            if payload.create_manual:
                if user_id in cache.by_id:
                    raise HTTPException(409, "This profile already exists. Select Reload profile to discard your draft.")
            elif self._alias_profile(cache, user_id, viewer).revision != payload.expected_revision:
                raise HTTPException(409, str(ProfileConflictError()))
            try:
                if profile_service.active():
                    edit = ProfileEdit(
                        actor=viewer.discord_id,
                        discord_id=user_id,
                        values=payload.values,
                        expected_revision=payload.expected_revision,
                        manual_display_name=payload.manual_display_name,
                    )
                    changed = await run_blocking(profile_service.edit_profile, edit)
                else:
                    changed = await run_blocking(
                        cache.save_alias_profile,
                        user_id,
                        display_name=payload.values.display_name,
                        general_aliases=payload.values.general_aliases,
                        app_aliases=payload.values.app_aliases,
                        steam_id=payload.values.steam_id,
                        minecraft_uuid=payload.values.minecraft_uuid,
                        create_manual=payload.create_manual,
                        manual_display_name=payload.manual_display_name,
                    )
            except ProfileConflictError as error:
                raise HTTPException(409, str(error)) from error
            except PermissionError as error:
                raise HTTPException(403, str(error)) from error
            except OSError as error:
                raise HTTPException(503, "Cannot reach Yuki. Try again.") from error
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            pending = False
            if not profile_service.active() and config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.REMOTE:
                try:
                    await self._sync_name_cache_with_authority_if_remote_async(name_cache=cache)
                except Exception:
                    log.exception("Alias authority sync failed: user=%s", user_id)
                    pending = True
            return AliasSaveResult(
                profile=self._alias_profile(cache, user_id, viewer),
                changed=changed,
                sync_state="pending" if pending else "synced",
                message=(
                    "Saved locally. Sync with Yuki is pending."
                    if pending
                    else "Profile saved."
                    if changed
                    else "No changes to save."
                ),
            )

    @staticmethod
    def _sync_name_cache_with_authority_if_remote(*, name_cache: identity.Name_Cache) -> None:
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
            return
        name_cache.flush_pending_mutations()
        if authority_service.authority_pending_names_path().exists():
            raise RuntimeError("Alias authority sync is incomplete; pending name mutations remain queued.")
        if not name_cache.refresh_from_authority():
            raise RuntimeError("Alias authority refresh failed after syncing mutations.")

    @classmethod
    async def _sync_name_cache_with_authority_if_remote_async(cls, *, name_cache: identity.Name_Cache) -> None:
        await run_blocking_owned(cls._sync_name_cache_with_authority_if_remote, name_cache=name_cache)
