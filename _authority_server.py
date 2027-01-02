from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import cast

from aiohttp import web
from aiohttp.web_app import Application

import authority_service
import config
import profile_service
from _async_utils import run_blocking, wait_with_deferred_cancellation
from _authority import AUTHORITY_HEALTH_PATH, AuthorityHealth, AuthorityResource, read_json_object, write_json_object
from _json_data import is_integer
from config import BotConfiguration, BotMetadataSnapshot
from currency_conversion import reference_rates
from currency_fallback import CURRENCY_RATE_PATH, FALLBACK_RESULT, CurrencyPair, fallback_rate
from currency_rates import REFERENCE_RATES_PATH
from identity import Name_Cache
from profile_models import (
    DirectoryQuery,
    HistoryQuery,
    LevelUpdate,
    LinkPendingError,
    LinkQuery,
    Observation,
    ProfileConflictError,
    ProfileEdit,
)
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    USER_SETTINGS_SCHEMA_VERSION,
    ModWebUserSettings,
    UserSettingsConflictError,
    parse_user_settings_payload,
    serialize_user_settings_payload,
    user_settings_revision,
    validate_user_settings_user_id,
)

log = logging.getLogger(__name__)

RequestHandler = Callable[[web.Request], Awaitable[web.StreamResponse]]
_HEALTH_RESPONSE = AuthorityHealth(ready=True, user_settings_revision_checks=True).model_dump_json()


def _json_object(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise web.HTTPBadRequest(text=f"{label} must be a JSON object")
    mapping = cast(Mapping[object, object], value)
    result: dict[str, object] = {}
    for key, item in mapping.items():
        if not isinstance(key, str):
            raise web.HTTPBadRequest(text=f"{label} keys must be strings")
        result[key] = item
    return result


async def _request_json_object(request: web.Request, *, label: str) -> dict[str, object]:
    payload = cast(object, await request.json())
    return _json_object(payload, label=label)


class AuthorityServer:
    _BOT_CONFIGURATION_PATH: Path = Path("configuration.json")

    def __init__(self, names: Name_Cache) -> None:
        self._names: Name_Cache = names
        self._bot_configuration_path: Path = self._BOT_CONFIGURATION_PATH
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    async def start(self) -> bool:
        if not config.DATA_AUTHORITY_SERVER_ENABLED:
            return False
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.LOCAL:
            raise RuntimeError("Authority server can only run in local authority mode")
        if config.DATA_AUTHORITY_ENDPOINT is None:
            raise ValueError("Authority server endpoint is not configured")
        if config.DATA_AUTHORITY_SERVER_BINDING is None:
            raise ValueError("Authority server binding is not configured")
        if not config.DATA_AUTHORITY_TOKEN:
            raise ValueError("DATA_AUTHORITY_TOKEN must be set to run the authority server")

        app: Application = web.Application(middlewares=[self._auth_middleware])
        _ = app.router.add_get(path=AUTHORITY_HEALTH_PATH, handler=self._handle_health)
        _ = app.router.add_get(path=REFERENCE_RATES_PATH, handler=self._handle_reference_rates)
        _ = app.router.add_post(path=CURRENCY_RATE_PATH, handler=self._handle_currency_rate)
        _ = app.router.add_get(path="/authority/bots", handler=self._handle_bots)
        _ = app.router.add_post(path="/authority/bots/sync", handler=self._handle_bots_sync)
        _ = app.router.add_post(profile_service.PROFILE_PATH + "{operation}", self._handle_profiles)
        _ = app.router.add_get(path="/authority/users", handler=self._handle_users)
        _ = app.router.add_post(path="/authority/users/replace", handler=self._handle_users_replace)
        _ = app.router.add_get(path="/authority/names", handler=self._handle_names)
        _ = app.router.add_post(path="/authority/names/mutate", handler=self._handle_names_mutate)
        _ = app.router.add_get(path="/authority/user-settings", handler=self._handle_user_settings)
        _ = app.router.add_post(path="/authority/user-settings/replace", handler=self._handle_user_settings_replace)
        _ = app.router.add_post(path="/authority/user-settings/mutate", handler=self._handle_user_settings_mutate)
        _ = app.router.add_post(
            path="/authority/user-settings/mutate-checked", handler=self._handle_user_settings_mutate_checked
        )
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(
            runner=self._runner,
            host=config.DATA_AUTHORITY_SERVER_BINDING.host,
            port=config.DATA_AUTHORITY_SERVER_BINDING.port,
        )
        await self._site.start()
        log.info(
            "Authority server listening on %s:%s (public endpoint %s)",
            config.DATA_AUTHORITY_SERVER_BINDING.host,
            config.DATA_AUTHORITY_SERVER_BINDING.port,
            config.DATA_AUTHORITY_ENDPOINT.base_url,
        )
        return True

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    @web.middleware
    async def _auth_middleware(self, request: web.Request, handler: RequestHandler) -> web.StreamResponse:
        expected: str = f"Bearer {config.DATA_AUTHORITY_TOKEN}"
        if request.headers.get("Authorization") != expected:
            raise web.HTTPUnauthorized()
        return await handler(request)

    async def _handle_health(self, request: web.Request) -> web.Response:
        del request
        return web.Response(
            text=_HEALTH_RESPONSE, content_type="application/json", headers={"Cache-Control": "no-store"}
        )

    async def _handle_reference_rates(self, request: web.Request) -> web.Response:
        del request
        rates = await reference_rates.latest()
        return web.json_response(data={"data": rates.model_dump(mode="json")}, headers={"Cache-Control": "no-store"})

    async def _handle_currency_rate(self, request: web.Request) -> web.Response:
        try:
            pair = CurrencyPair.model_validate_json(await request.read(), strict=True)
        except ValueError as error:
            raise web.HTTPBadRequest(text="Invalid currency pair.") from error
        if not (await reference_rates.latest()).needs_backup:
            raise web.HTTPConflict(text="Current reference rates are available.")
        result = await fallback_rate(pair)
        return web.json_response(
            data={"data": FALLBACK_RESULT.dump_python(result, mode="json")}, headers={"Cache-Control": "no-store"}
        )

    async def _handle_profiles(self, request: web.Request) -> web.Response:
        raw = await request.read()
        if not profile_service.store():
            raise web.HTTPServiceUnavailable()
        try:
            data = await run_blocking(self._profile_operation, request.match_info["operation"], raw)
        except PermissionError as exc:
            raise web.HTTPForbidden(text=str(exc)) from exc
        except ProfileConflictError as exc:
            raise web.HTTPPreconditionFailed(text=str(exc)) from exc
        except ValueError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
        return web.json_response({"data": data}, headers={"Cache-Control": "no-store"})

    @staticmethod
    def _profile_operation(operation: str, raw: bytes) -> object:
        match operation:
            case "edit":
                return profile_service.edit_profile(ProfileEdit.model_validate_json(raw))
            case "directory":
                return profile_service.directory(DirectoryQuery.model_validate_json(raw)).model_dump(mode="json")
            case "history":
                return [
                    item.model_dump(mode="json")
                    for item in profile_service.history(HistoryQuery.model_validate_json(raw))
                ]
            case "levels":
                profile_service.change_levels(LevelUpdate.model_validate_json(raw))
            case "observe":
                profile_service.observe(Observation.model_validate_json(raw))
            case "link":
                query = LinkQuery.model_validate_json(raw)
                db = profile_service.store()
                if db is None:
                    raise web.HTTPServiceUnavailable()
                return db.request_link(query)
            case _:
                raise web.HTTPNotFound()
        return None

    async def _handle_users(self, request: web.Request) -> web.Response:
        del request
        if db := profile_service.store():
            return web.json_response(data={"data": await run_blocking(db.permissions)})
        data: dict[str, object] = read_json_object(path=config.FILE_USERS)
        return web.json_response(data={"data": data})

    async def _handle_bots(self, request: web.Request) -> web.Response:
        del request
        bot_config: BotConfiguration = config.load_bot_configuration(path=self._bot_configuration_path)
        data: dict[str, object] = {
            bot_id: snapshot.model_dump(mode="json") for bot_id, snapshot in bot_config.known_bots.items()
        }
        write_json_object(path=authority_service.authority_cache_path(resource=AuthorityResource.BOTS), payload=data)
        return web.json_response(data={"data": data})

    async def _handle_bots_sync(self, request: web.Request) -> web.Response:
        payload = await _request_json_object(request, label="payload")

        data = _json_object(payload.get("data"), label="payload.data")

        try:
            snapshot: BotMetadataSnapshot = config.BotMetadataSnapshot.model_validate(data)
        except ValueError as xcp:
            raise web.HTTPBadRequest(text=str(xcp)) from xcp

        config.upsert_known_bot_snapshot(path=self._bot_configuration_path, snapshot=snapshot)
        return web.json_response(data={"ok": True, "data": snapshot.model_dump(mode="json")})

    async def _handle_users_replace(self, request: web.Request) -> web.Response:
        payload = await _request_json_object(request, label="payload")

        data = _json_object(payload.get("data"), label="payload.data")

        if profile_service.store():
            raise web.HTTPConflict(text="Update individual permissions.")
        write_json_object(path=config.FILE_USERS, payload=data)
        return web.json_response(data={"ok": True, "data": data})

    @staticmethod
    def _read_user_settings() -> dict[str, object]:
        if db := profile_service.store():
            return db.preferences()
        try:
            return read_json_object(path=config.USER_SETTINGS)
        except FileNotFoundError:
            return {}

    @staticmethod
    def _validated_settings(data: Mapping[str, object]) -> dict[int, ModWebUserSettings]:
        try:
            return parse_user_settings_payload(data)
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error

    async def _handle_user_settings(self, request: web.Request) -> web.Response:
        del request
        data = await run_blocking(self._read_user_settings)
        return web.json_response(data={"data": data})

    async def _handle_user_settings_replace(self, request: web.Request) -> web.Response:
        payload = await _request_json_object(request, label="payload")
        data = _json_object(payload.get("data"), label="payload.data")

        task = asyncio.create_task(run_blocking(self._replace_user_settings, data))
        if await wait_with_deferred_cancellation(task):
            raise asyncio.CancelledError
        return web.json_response(data={"ok": True, "data": data})

    @classmethod
    def _replace_user_settings(cls, data: Mapping[str, object]) -> None:
        if profile_service.store():
            raise web.HTTPConflict(text="Update individual settings.")
        if not data:
            raise web.HTTPBadRequest(text="Expected a versioned user settings document.")
        cls._validated_settings(data)
        with authority_service.user_settings_transaction(config.USER_SETTINGS):
            version = data["version"]
            stored = cls._read_user_settings().get("version")
            if isinstance(version, int) and isinstance(stored, int) and stored > version:
                raise web.HTTPBadRequest(text="Cannot downgrade the user settings schema.")
            write_json_object(path=config.USER_SETTINGS, payload=data)

    async def _handle_user_settings_mutate_checked(self, request: web.Request) -> web.Response:
        return await self._handle_user_settings_mutate(request, check_revision=True)

    async def _handle_user_settings_mutate(self, request: web.Request, *, check_revision: bool = False) -> web.Response:
        """Atomically replace one user's settings while preserving every other user."""
        payload = await _request_json_object(request, label="payload")
        task = asyncio.create_task(run_blocking(self._mutate_user_settings, payload, check_revision=check_revision))
        if await wait_with_deferred_cancellation(task):
            raise asyncio.CancelledError
        return web.json_response(data={"ok": True, "data": task.result()})

    @classmethod
    def _mutate_user_settings(cls, payload: dict[str, object], *, check_revision: bool) -> dict[str, object]:
        try:
            user_id = validate_user_settings_user_id(payload.get("user_id"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        settings = _json_object(payload.get("settings"), label="payload.settings")
        requested: ModWebUserSettings | None = None
        if check_revision:
            try:
                requested = ModWebUserSettings.model_validate(settings)
            except ValueError as error:
                raise web.HTTPBadRequest(text=str(error)) from error

        if db := profile_service.store():
            expected = payload.get("expected_revision") if check_revision else None
            if check_revision and not isinstance(expected, str):
                raise web.HTTPBadRequest(text="Missing settings revision.")
            generation = payload.get("generation", 0)
            if not is_integer(generation) or generation < 0:
                raise web.HTTPBadRequest(text="Invalid account generation.")
            try:
                return db.save_preferences_snapshot(
                    user_id,
                    requested or ModWebUserSettings.model_validate(settings),
                    expected if isinstance(expected, str) else None,
                    generation=generation,
                )
            except UserSettingsConflictError as exc:
                raise web.HTTPConflict(text=str(exc)) from exc
            except PermissionError as exc:
                raise web.HTTPForbidden(text=str(exc)) from exc
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from exc
        with authority_service.user_settings_transaction(config.USER_SETTINGS):
            existing = cls._read_user_settings()
            data: dict[str, object]
            if requested is not None:
                saved = cls._validated_settings(existing)
                expected_revision = payload.get("expected_revision")
                if not isinstance(expected_revision, str):
                    raise web.HTTPBadRequest(text="payload.expected_revision must be a string")
                current = saved.get(user_id, DEFAULT_USER_SETTINGS)
                if user_settings_revision(user_id, current) != expected_revision:
                    raise web.HTTPConflict(text="User settings have changed")
                changed = current != requested
                if changed:
                    saved[user_id] = requested
                data = serialize_user_settings_payload(saved)
                if changed:
                    write_json_object(path=config.USER_SETTINGS, payload=data)
                return data

            users = _json_object(existing.get("users", {}), label="Stored user settings users")
            users[str(user_id)] = settings
            data = {**(existing or {"version": USER_SETTINGS_SCHEMA_VERSION}), "users": users}
            cls._validated_settings(data)
            write_json_object(path=config.USER_SETTINGS, payload=data)
        return data

    async def _handle_names(self, request: web.Request) -> web.Response:
        del request
        if db := profile_service.store():
            data = await run_blocking(db.name_snapshot)
        else:
            data = self._names.serializable()
        return web.json_response(data={"data": data})

    async def _handle_names_mutate(self, request: web.Request) -> web.Response:
        payload = await _request_json_object(request, label="payload")
        event = _json_object(payload.get("event"), label="payload.event")

        try:
            changed = await run_blocking(self._names.apply_mutation_event, event)
        except LinkPendingError:
            # The request is durable. Retrying would stall every subsequent name update.
            return web.json_response(data={"ok": True, "changed": False, "pending_review": True})
        except (TypeError, ValueError, KeyError) as xcp:
            raise web.HTTPBadRequest(text=str(xcp)) from xcp
        return web.json_response(data={"ok": True, "changed": changed})
