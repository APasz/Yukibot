from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from aiohttp import ClientSession, web

import authority_service
import identity
import config
import rupdater
from _authority import AUTHORITY_HEALTH_PATH, write_json_object
from _authority_server import AuthorityServer
from user_preferences import DEFAULT_USER_SETTINGS, ModWebUserSettings, user_settings_revision


class _FakeJsonRequest:
    def __init__(self, payload: Mapping[str, object]) -> None:
        self._payload: dict[str, object] = dict(payload)

    async def json(self) -> dict[str, object]:
        return self._payload


def _response_payload(response: object) -> dict[str, object]:
    body = getattr(response, "body", None)
    if not isinstance(body, (bytes, bytearray)):
        raise AssertionError("response body must be bytes")
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise AssertionError("response payload must be a JSON object")
    return payload


class AuthorityServerHealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_is_authenticated_uncached_and_advertises_the_registered_checked_save_api(self) -> None:
        server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
        with patch.dict(vars(config), {
            "DATA_AUTHORITY_SERVER_ENABLED": True,
            "DATA_AUTHORITY_MODE": config.DataAuthorityMode.LOCAL,
            "DATA_AUTHORITY_ENDPOINT": config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=80),
            "DATA_AUTHORITY_SERVER_BINDING": config.AuthorityServerBinding(host="127.0.0.1", port=0),
            "DATA_AUTHORITY_TOKEN": "health-secret",
        }):
            try:
                self.assertTrue(await server.start())
                assert server._runner is not None
                address = cast(tuple[str, int], server._runner.addresses[0])
                url = f"http://127.0.0.1:{address[1]}{AUTHORITY_HEALTH_PATH}"
                async with ClientSession() as client:
                    for token in (None, "wrong", "health-secret"):
                        headers = {"Authorization": f"Bearer {token}"} if token else {}
                        async with client.get(url, headers=headers) as response:
                            self.assertEqual(response.status, 200 if token == "health-secret" else 401)
                            if response.status == 200:
                                self.assertEqual(await response.json(), {
                                    "ready": True, "user_settings_revision_checks": True,
                                })
                                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertTrue(any(
                    route.method == "POST" and route.resource is not None
                    and route.resource.canonical == "/authority/user-settings/mutate-checked"
                    for route in server._runner.app.router.routes()
                ))
                with (
                    TemporaryDirectory() as directory,
                    patch.object(rupdater, "PENDING_PROCESS_RESTART_KIND_PATH", Path(directory) / "pending-restart.json"),
                    patch.object(config, "DATA_AUTHORITY_ENDPOINT", config.AuthorityEndpoint(
                        scheme="http", host="127.0.0.1", port=address[1],
                    )),
                    patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 1),
                ):
                    await asyncio.to_thread(rupdater.wait_for_authority_ready)
            finally:
                await server.stop()


class AuthorityServerBotRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_reina_registry_sync_and_fetch_preserve_erin(self) -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "configuration.json"
            cache_path = Path(temporary) / "bot_registry.json"
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            snapshots = tuple(
                config.build_local_bot_metadata_snapshot(
                    bot_id=str(index),
                    label=profile.value.title(),
                    bot_profile=profile,
                    oauth=config.PersistedOAuthLinks(),
                )
                for index, profile in enumerate((config.BotProfileName.ERIN, config.BotProfileName.REINA), start=1)
            )
            with (
                patch.object(server, "_bot_configuration_path", path),
                patch.object(authority_service, "authority_cache_path", return_value=cache_path),
            ):
                for snapshot in snapshots:
                    request = _FakeJsonRequest({"data": snapshot.model_dump(mode="json")})
                    await server._handle_bots_sync(cast(web.Request, cast(object, request)))
                response = await server._handle_bots(cast(web.Request, cast(object, SimpleNamespace())))

            expected = {snapshot.profile.id: snapshot.model_dump(mode="json") for snapshot in snapshots}
            self.assertEqual(_response_payload(response), {"data": expected})
            self.assertEqual(json.loads(cache_path.read_text(encoding="utf-8")), expected)

    async def test_handle_bots_sync_persists_snapshot_to_known_bots(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            snapshot = config.BotMetadataSnapshot(
                profile=config.BotMetadataProfile(
                    id="1350601198637551659",
                    label="Erin",
                    bot_profile=config.BotProfileName.ERIN,
                ),
                features=config.BotMetadataFeatures(
                    oauth=config.PersistedOAuthLinks(guild="https://example.com/guild")
                ),
            )

            with patch.object(AuthorityServer, "_BOT_CONFIGURATION_PATH", path):
                server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
                response = await server._handle_bots_sync(
                    cast(web.Request, cast(object, _FakeJsonRequest({"data": snapshot.model_dump(mode="json")})))
                )

            payload = _response_payload(response)
            saved = config.load_bot_configuration(path)

        self.assertTrue(payload["ok"])
        self.assertIn("1350601198637551659", saved.known_bots)
        self.assertEqual(saved.known_bots["1350601198637551659"], snapshot)

    async def test_handle_bots_returns_known_bot_registry(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            snapshot = config.BotMetadataSnapshot(
                profile=config.BotMetadataProfile(
                    id="1350601198637551659",
                    label="Erin",
                ),
                features=config.BotMetadataFeatures(oauth=config.PersistedOAuthLinks(guild=None)),
            )
            config.save_bot_configuration(
                path,
                config.BotConfiguration(KnownBots={"1350601198637551659": snapshot}),
            )

            with (
                patch.object(AuthorityServer, "_BOT_CONFIGURATION_PATH", path),
                patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(tmp)),
            ):
                server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
                response = await server._handle_bots(cast(web.Request, cast(object, SimpleNamespace())))

            payload = _response_payload(response)
            raw_data = payload.get("data")

        self.assertIsInstance(raw_data, dict)
        assert isinstance(raw_data, dict)
        snapshot_payload = raw_data["1350601198637551659"]
        snapshot = config.BotMetadataSnapshot.model_validate(snapshot_payload)

        self.assertEqual(snapshot.profile.label, "Erin")
        self.assertEqual(snapshot.features.oauth, config.PersistedOAuthLinks(guild=None))


class AuthorityServerUserSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_writes_cannot_replace_per_action_pins(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            pins = [{"action": "about", "icon_only": True}, {"action": "settings", "icon_only": False}]
            original = json.dumps({"version": 3, "users": {"42": {"user_plate": {"pins": pins}}}})
            config.USER_SETTINGS.write_text(original)
            legacy = {"user_plate": {"visible_actions": ["settings"], "icon_only": True}}
            with self.assertRaises(web.HTTPBadRequest) as rejected:
                AuthorityServer._replace_user_settings({"version": 2, "users": {"42": legacy}})
            self.assertEqual(rejected.exception.text, "Cannot downgrade the user settings schema.")
            with self.assertRaises(web.HTTPBadRequest):
                AuthorityServer._mutate_user_settings({"user_id": 42, "settings": legacy}, check_revision=False)
            self.assertEqual(config.USER_SETTINGS.read_text(), original)

    async def test_legacy_writes_cannot_break_or_downgrade_migrated_settings(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            original = '{"version":2,"users":{"42":{"timestamp":{"style":"F"}}}}'
            config.USER_SETTINGS.write_text(original)
            invalid = {"timestamp": {"format_template": "<t:{}:F>"}}
            for data in ({}, {"version": 1, "users": {}}, {"version": 2, "users": {"42": invalid}}):
                with self.subTest(data=data), self.assertRaises(web.HTTPBadRequest):
                    AuthorityServer._replace_user_settings(data)
            with self.assertRaises(web.HTTPBadRequest):
                AuthorityServer._mutate_user_settings({"user_id": 42, "settings": invalid}, check_revision=False)
            self.assertEqual(config.USER_SETTINGS.read_text(), original)

    async def test_user_settings_replace_round_trips_through_authority(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_settings.json"
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            user_settings_payload = {
                "version": 1,
                "users": {"42": {"appearance": {"color_scheme": "current", "primary_color_hex": None}}},
            }

            with patch.object(config, "USER_SETTINGS", path):
                initial_response = await server._handle_user_settings(
                    cast(web.Request, cast(object, SimpleNamespace()))
                )
                replace_response = await server._handle_user_settings_replace(
                    cast(web.Request, cast(object, _FakeJsonRequest({"data": user_settings_payload})))
                )
                loaded_response = await server._handle_user_settings(cast(web.Request, cast(object, SimpleNamespace())))

            initial_payload = _response_payload(initial_response)
            replace_payload = _response_payload(replace_response)
            loaded_payload = _response_payload(loaded_response)

        self.assertEqual(initial_payload, {"data": {}})
        self.assertTrue(replace_payload["ok"])
        self.assertEqual(loaded_payload, {"data": user_settings_payload})

    async def test_user_settings_mutation_preserves_other_users(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_settings.json"
            initial_settings = {"web_chat": {"use_24_hour_time": True}}
            initial_payload = {
                "version": 1,
                "users": {"42": initial_settings},
            }
            path.write_text(json.dumps(initial_payload), encoding="utf-8")
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))

            with patch.object(config, "USER_SETTINGS", path):
                response = await server._handle_user_settings_mutate(
                    cast(
                        web.Request,
                        cast(
                            object,
                            _FakeJsonRequest(
                                {
                                    "user_id": 99,
                                    "settings": {"web_chat": {"use_24_hour_time": False}},
                                }
                            ),
                        ),
                    )
                )

            saved_payload = json.loads(path.read_text(encoding="utf-8"))

        response_payload = _response_payload(response)
        self.assertTrue(response_payload["ok"])
        self.assertEqual(saved_payload["users"]["42"], initial_settings)
        self.assertEqual(saved_payload["users"]["99"], {"web_chat": {"use_24_hour_time": False}})

    async def test_checked_user_settings_save_rejects_stale_revisions_without_writing(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            payload: dict[str, object] = {
                "user_id": 42,
                "settings": ModWebUserSettings(country=config.Country.AUSTRALIA).model_dump(mode="json"),
                "expected_revision": user_settings_revision(42, DEFAULT_USER_SETTINGS),
            }
            request = cast(web.Request, cast(object, _FakeJsonRequest(payload)))
            result = await server._handle_user_settings_mutate_checked(request)
            assert _response_payload(result)["ok"]
            before = config.USER_SETTINGS.read_bytes()
            with self.assertRaises(web.HTTPConflict):
                await server._handle_user_settings_mutate_checked(request)
            self.assertEqual(config.USER_SETTINGS.read_bytes(), before)

    async def test_checked_user_settings_save_requires_a_valid_snapshot_and_revision(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            for payload in (
                {"user_id": 42, "settings": {}},
                {"user_id": 42, "settings": {"appearance": {"primary_color_hex": "bad"}}, "expected_revision": "bad"},
            ):
                with self.assertRaises(web.HTTPBadRequest):
                    await server._handle_user_settings_mutate_checked(
                        cast(web.Request, cast(object, _FakeJsonRequest(payload)))
                    )
                self.assertFalse(config.USER_SETTINGS.exists())

    async def test_checked_noop_does_not_create_a_settings_file(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            payload = {
                "user_id": 42,
                "settings": DEFAULT_USER_SETTINGS.model_dump(mode="json"),
                "expected_revision": user_settings_revision(42, DEFAULT_USER_SETTINGS),
            }
            await server._handle_user_settings_mutate_checked(
                cast(web.Request, cast(object, _FakeJsonRequest(payload)))
            )
            self.assertFalse(config.USER_SETTINGS.exists())

    async def test_checked_saves_validate_the_complete_stored_document_before_committing(self) -> None:
        with TemporaryDirectory() as tmp, patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"):
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            for users in (
                {"99": {"appearance": {"primary_color_hex": "bad"}}},
                {"042": {}, "42": {}},
            ):
                with self.subTest(users=users):
                    config.USER_SETTINGS.write_text(json.dumps({"version": 1, "users": users}))
                    before = config.USER_SETTINGS.read_bytes()
                    payload = {
                        "user_id": 42,
                        "settings": ModWebUserSettings(country=config.Country.AUSTRALIA).model_dump(mode="json"),
                        "expected_revision": user_settings_revision(42, DEFAULT_USER_SETTINGS),
                    }
                    with self.assertRaises(web.HTTPBadRequest):
                        await server._handle_user_settings_mutate_checked(
                            cast(web.Request, cast(object, _FakeJsonRequest(payload)))
                        )
                    self.assertEqual(config.USER_SETTINGS.read_bytes(), before)

    async def test_slow_settings_commit_keeps_loop_responsive_and_finishes_before_cancellation(self) -> None:
        started = Event()
        release = Event()

        def slow_save(*, path: Path, payload: Mapping[str, object]) -> None:
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Settings commit was not released")
            write_json_object(path=path, payload=payload)

        with (
            TemporaryDirectory() as tmp,
            patch.object(config, "USER_SETTINGS", Path(tmp) / "settings.json"),
            patch("_authority_server.write_json_object", side_effect=slow_save),
        ):
            server = AuthorityServer(cast(identity.Name_Cache, cast(object, SimpleNamespace())))
            payload = {
                "user_id": 42,
                "settings": ModWebUserSettings(country=config.Country.AUSTRALIA).model_dump(mode="json"),
                "expected_revision": user_settings_revision(42, DEFAULT_USER_SETTINGS),
            }
            task = asyncio.create_task(server._handle_user_settings_mutate_checked(
                cast(web.Request, cast(object, _FakeJsonRequest(payload)))
            ))
            try:
                async with asyncio.timeout(5):
                    while not started.is_set():
                        await asyncio.sleep(0.005)
                response = await asyncio.wait_for(
                    server._handle_user_settings(cast(web.Request, cast(object, SimpleNamespace()))), timeout=0.5
                )
                self.assertEqual(_response_payload(response), {"data": {}})
                _ = task.cancel()
                await asyncio.sleep(0.02)
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            saved = json.loads(config.USER_SETTINGS.read_text(encoding="utf-8"))
            self.assertEqual(saved["users"]["42"]["country"], config.Country.AUSTRALIA.value)


if __name__ == "__main__":
    unittest.main()
