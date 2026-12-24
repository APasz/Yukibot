"""Standalone sign-in, local return destinations, and existing session integration."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Literal, cast
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from fastapi.responses import RedirectResponse
from nicegui import ui
from nicegui.app.app import App

import config
from _security import Access_Control, Power_Level
from mod_web_auth import (
    ModWebAuthService,
    ModWebAuthError,
    ModWebSession,
    ModWebSessionPersistence,
    ModWebUser,
    PendingOAuthState,
    _OAUTH_STATE_COOKIE_NAME,
    _SESSION_COOKIE_NAME,
)
from web_api.browser import safe_next_path, sign_in_url
from web_api.home_routes import LEGACY_UTILITIES_PATH
from web_api.signin_routes import SignInNodeState, create_signin_router
from web_dash.backend import ModWebDashboardBackend
from web_dash.nicegui_protocols import ModWebFastApiApp, ModWebRouteUi
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitorSnapshot,
)
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

type SignInFixture = tuple[TestClient, ModWebService]


@pytest.fixture
def signin(tmp_path: Path) -> Iterator[SignInFixture]:
    auth = ModWebAuthService(
        config.ModWebAuthConfig(
            discord_client_id="123456789012345678",
            discord_client_secret="server-only-secret",
            redirect_url="https://portal.example/auth/discord/callback",
            session_cache_directory=tmp_path / "sessions",
        )
    )
    service = ModWebService(backend=ModWebDashboardBackend(auth=auth))
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"root": [42], "admin": [43]}), encoding="utf-8")
    service.set_acl(Access_Control(users))
    names = Mock()
    names.web_display_name.side_effect = lambda user_id, default: {
        42: "Root Riley",
        43: "Admin Alice",
    }.get(user_id, default)
    names.discord_avatar_hash.return_value = None
    assets = tmp_path / "frontend"
    assets.mkdir()
    (assets / "index.html").write_text(
        '<html><div id="app"></div></html>', encoding="utf-8"
    )
    application = FastAPI()
    application.include_router(
        create_signin_router(
            service.signed_in,
            service.sign_in_configuration,
            service.sign_in_nodes,
            frontend_root=assets,
        )
    )
    try:
        with (
            patch.object(config, "INDEV", False),
            patch.object(config, "MOD_WEB_BUILD_SHA", None),
            patch.object(service, "_known_bot_snapshots", return_value=()),
            patch("web_dash.status_pages.identity.Name_Cache", return_value=names),
            TestClient(application) as client,
        ):
            yield client, service
    finally:
        auth.close()


@pytest.mark.parametrize(
    "destination",
    [
        "https://example.com/",
        "//example.com/",
        "/\\example.com/",
        "/%5cexample.com/",
        "/%2fexample.com/",
        "javascript:alert(1)",
        "/\n/example.com",
        "/%0d%0aLocation:bad",
        "%2fapp",
        "/auth/signin",
        "/auth/signin/?next_path=%2Fauth%2Fsignin",
        "/foo/../auth/signin",
        "/%61uth/signin",
        "/auth/login",
        "/auth/dev-login",
        "/auth/logout",
        "/auth/error",
        "/auth/discord/callback",
    ],
)
def test_unsafe_or_cyclic_return_paths_fall_back_to_home(destination: str) -> None:
    assert safe_next_path(destination) == "/"


@pytest.mark.parametrize(
    "destination",
    ["/", "/auth/about", "/mod-web/nodes/erin/mods/ul?tab=mods&filter=abc#list"],
)
def test_local_destinations_keep_their_query_and_fragment(destination: str) -> None:
    assert safe_next_path(destination) == destination
    assert parse_qs(urlsplit(sign_in_url(destination)).query)["next_path"] == [
        destination
    ]


@pytest.mark.parametrize("path", ["/auth/signin", "/auth/error?detail=Cancelled"])
def test_signin_and_error_pages_are_public_and_standalone(
    signin: SignInFixture, path: str
) -> None:
    client, _ = signin
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert 'id="app"' in response.text
    assert "_nicegui" not in response.text and "socket.io" not in response.text
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "destination", ["/mod-web?utility=settings", "/auth/signin", "//example.com/"]
)
def test_existing_sessions_redirect_without_rendering_signin(
    signin: SignInFixture, destination: str
) -> None:
    client, service = signin
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    client.cookies.set(_SESSION_COOKIE_NAME, session.session_id)
    response = client.get(
        "/auth/signin", params={"next_path": destination}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == safe_next_path(destination)
    assert response.headers["cache-control"] == "no-store"


def test_configuration_preserves_contacts_without_exposing_auth_secrets(
    signin: SignInFixture,
) -> None:
    client, service = signin
    with patch.object(
        service,
        "_node_links",
        side_effect=AssertionError("Configuration must not probe nodes."),
    ):
        response = client.get(
            "/api/signin/config", params={"next_path": "/mod-web?dev_api=1&tab=apps"}
        )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["mode"] == "discord"
    assert payload["next_path"] == "/mod-web?dev_api=1&tab=apps"
    assert payload["development_levels"] == [] and payload["dev_previews_href"] is None
    assert [group["label"] for group in payload["administrator_groups"]] == [
        "Root",
        "Sudo",
        "Admin",
    ]
    assert (
        payload["administrator_groups"][0]["administrators"][0]["display_name"]
        == "Root Riley"
    )
    assert payload["administrator_groups"][1]["administrators"] == []
    assert "server-only-secret" not in response.text
    assert "set-cookie" not in response.headers
    assert client.post("/api/signin/config").status_code == 405


def test_development_options_come_from_the_auth_service(signin: SignInFixture) -> None:
    client, service = signin
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    with patch.object(config, "INDEV", True):
        payload = client.get("/api/signin/config").json()
    assert payload["mode"] == "development"
    assert [level["name"] for level in payload["development_levels"]] == [
        level.name for level in service._auth.bypass_levels
    ]
    assert payload["dev_previews_href"] == "/mod-web/dev/previews"


@pytest.mark.parametrize(
    ("query", "enabled"),
    [("dev_api=1&dev_api=", False), ("dev_api=&dev_api=1", True)],
)
def test_signin_api_toggle_matches_the_destination(
    signin: SignInFixture, query: str, enabled: bool
) -> None:
    client, service = signin
    destination = f"/?{query}"
    payload = client.get("/api/signin/config", params={"next_path": destination}).json()
    request = Request({"type": "http", "query_string": query.encode(), "headers": []})
    assert service._app_list_api_actions_enabled(request) is enabled
    assert payload["show_api_actions"] is enabled


def test_unconfigured_auth_and_missing_contacts_have_explicit_states(
    signin: SignInFixture,
) -> None:
    client, service = signin
    service._auth._config = replace(
        service._auth._config, discord_client_id=None, discord_client_secret=None
    )
    service._acl = None
    payload = client.get(
        "/api/signin/config", params={"next_path": "//example.com/"}
    ).json()
    assert payload["mode"] == "unavailable"
    assert payload["callback_url"] == service._auth.redirect_url
    assert payload["administrator_groups"] == []
    assert payload["next_path"] == "/"


@pytest.mark.parametrize(
    "availability, latency_ms, expected",
    [
        (RemoteNodeAvailability.ONLINE, None, "alive"),
        (RemoteNodeAvailability.ONLINE, 499, "alive"),
        (RemoteNodeAvailability.ONLINE, 500, "degraded"),
        (RemoteNodeAvailability.ONLINE, 800, "degraded"),
        (RemoteNodeAvailability.OFFLINE, None, "down"),
        (RemoteNodeAvailability.OFFLINE, 800, "down"),
        (RemoteNodeAvailability.CONNECTING, None, "checking"),
        (RemoteNodeAvailability.CONNECTING, 800, "checking"),
    ],
)
def test_node_status_reuses_monitors_and_only_exposes_presence(
    signin: SignInFixture,
    availability: RemoteNodeAvailability,
    latency_ms: int | None,
    expected: SignInNodeState,
) -> None:
    client, service = signin
    current = ModWebNodeLink(
        "portal", "Portal", "/", "http://private", "/api/node", True
    )
    remote = replace(current, node_name="erin", label="Erin", is_current=False)
    snapshot = RemoteNodeMonitorSnapshot(
        node=remote,
        availability=availability,
        last_error=RuntimeError("private detail"),
    )
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.PORTAL],
        ),
        patch.object(service, "_node_links", return_value=(current, remote)),
        patch.object(
            service._node_api,
            "portal_node_latencies_async",
            return_value={"erin": latency_ms},
        ) as latencies,
        patch.object(
            service, "_remote_node_monitor_snapshot", return_value=snapshot
        ) as monitor,
        patch.object(
            service,
            "_probe_node_status_async",
            side_effect=AssertionError("Use cached status."),
        ),
        patch.object(
            service, "_node_bot_avatar_uri", return_value="/avatars/erin.png"
        ) as avatar,
    ):
        response = client.get("/api/signin/nodes")
    assert response.json() == [
        {
            "name": "erin",
            "label": "Erin",
            "state": expected,
            "avatar_uri": "/avatars/erin.png",
        },
    ]
    assert response.headers["cache-control"] == "no-store"
    monitor.assert_called_with(node=remote)
    if availability is RemoteNodeAvailability.ONLINE:
        latencies.assert_awaited_once()
    else:
        latencies.assert_not_awaited()
    avatar.assert_called_once_with(node_name="erin")
    assert "private" not in response.text


def test_node_status_refreshes_monitors_after_latency_lookup(
    signin: SignInFixture,
) -> None:
    client, service = signin
    portal = ModWebNodeLink(
        "portal", "Portal", "/", "http://private", "/api/node", True
    )
    remote = replace(portal, node_name="erin", label="Erin", is_current=False)
    snapshots = (
        RemoteNodeMonitorSnapshot(
            node=remote, availability=RemoteNodeAvailability.ONLINE
        ),
        RemoteNodeMonitorSnapshot(
            node=remote, availability=RemoteNodeAvailability.OFFLINE
        ),
    )
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.PORTAL],
        ),
        patch.object(service, "_node_links", return_value=(portal, remote)),
        patch.object(
            service, "_remote_node_monitor_snapshot", side_effect=snapshots
        ) as monitor,
        patch.object(service, "_node_bot_avatar_uri", return_value="/avatars/erin.png"),
    ):

        async def measure_latency() -> dict[str, int | None]:
            monitor.assert_called_once_with(node=remote)
            return {"erin": 800}

        with patch.object(
            service._node_api,
            "portal_node_latencies_async",
            side_effect=measure_latency,
        ):
            response = client.get("/api/signin/nodes")
    assert response.status_code == 200
    assert response.json()[0]["state"] == "down"


def test_portal_only_status_skips_latency_probes(signin: SignInFixture) -> None:
    client, service = signin
    portal = ModWebNodeLink(
        "portal", "Portal", "/", "http://private", "/api/node", True
    )
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.PORTAL],
        ),
        patch.object(service, "_node_links", return_value=(portal,)),
        patch.object(service._node_api, "portal_node_latencies_async") as latencies,
        patch.object(service, "_remote_node_monitor_snapshot") as monitor,
        patch.object(service, "_node_bot_avatar_uri") as avatar,
    ):
        assert client.get("/api/signin/nodes").json() == []
    latencies.assert_not_awaited()
    monitor.assert_not_called()
    avatar.assert_not_called()


def test_status_omits_remote_portal_and_keeps_current_bot(
    signin: SignInFixture,
) -> None:
    client, service = signin
    current = ModWebNodeLink("yuki", "Yuki", "/", "http://private", "/api/node", True)
    portal = replace(current, node_name="web-host", label="Dashboard", is_current=False)
    portal_metadata = config.BotMetadataSnapshot(
        profile=config.BotMetadataProfile(
            id="1", bot_profile=config.BotProfileName.PORTAL
        ),
        features=config.BotMetadataFeatures(
            mod_web=config.BotMetadataModWeb(
                node_name=portal.node_name,
                public_base_url="https://portal.example",
                node_api_base_url="https://portal.example/api/node",
            )
        ),
    )
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.YUKI],
        ),
        patch.object(service, "_known_bot_snapshots", return_value=(portal_metadata,)),
        patch.object(service, "_node_links", return_value=(current, portal)),
        patch.object(service._node_api, "portal_node_latencies_async", return_value={}),
        patch.object(service, "_remote_node_monitor_snapshot") as monitor,
        patch.object(
            service, "_node_bot_avatar_uri", return_value="/avatars/yuki.png"
        ) as avatar,
    ):
        assert client.get("/api/signin/nodes").json() == [
            {
                "name": "yuki",
                "label": "Yuki",
                "state": "alive",
                "avatar_uri": "/avatars/yuki.png",
            }
        ]
    monitor.assert_not_called()
    avatar.assert_called_once_with(node_name="yuki")


def test_missing_frontend_build_is_explicit(tmp_path: Path) -> None:
    application = FastAPI()
    application.include_router(
        create_signin_router(lambda _: False, frontend_root=tmp_path)
    )
    with TestClient(application) as client:
        response = client.get("/auth/signin")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "frontend has not been built" in response.text


@pytest.fixture
def dashboard(signin: SignInFixture) -> Iterator[SignInFixture]:
    _, service = signin
    application = App()
    with (
        patch.object(ui, "page", return_value=lambda route: route),
        patch.object(service, "_remote_portal_redirect", return_value=None),
        patch.object(config, "mirror_hosting_enabled", return_value=False),
    ):
        service._register_routes(
            nicegui_app=cast(ModWebFastApiApp, application), ui=cast(ModWebRouteUi, ui)
        )

        @application.get(LEGACY_UTILITIES_PATH)
        def protected_page() -> dict[str, bool]:
            return {"reached": True}

        with TestClient(application) as client:
            yield client, service


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/mod-web",
        "/mod-web/",
        LEGACY_UTILITIES_PATH,
        "/apps/ul",
        "/app/ul",
        "/mods/ul",
        "/mod-web/apps/ul",
        "/chat/ul",
        "/mod-web/chat/ul",
        "/mod-web/mods/ul",
        "/mod-web/nodes/erin/system",
        "/mod-web/nodes/erin/mods/ul",
        "/mod-web/nodes/erin/chat/ul",
        "/mod-web/network",
        "/aliases",
        "/app-installer",
    ],
)
def test_signed_out_entry_points_redirect_before_rendering(
    dashboard: SignInFixture, path: str
) -> None:
    client, _ = dashboard
    response = client.get(path + "?tab=mods&filter=abc", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == sign_in_url(path + "?tab=mods&filter=abc")
    assert response.headers["cache-control"] == "no-store"
    assert "_nicegui" not in response.text


def test_signed_in_requests_keep_the_protected_page(dashboard: SignInFixture) -> None:
    client, service = dashboard
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    client.cookies.set(_SESSION_COOKIE_NAME, session.session_id)
    assert client.get(LEGACY_UTILITIES_PATH, follow_redirects=False).json() == {"reached": True}
    assert client.get(f"{LEGACY_UTILITIES_PATH}?utility=currency", follow_redirects=False).json() == {"reached": True}


@pytest.mark.parametrize("utility", ["standard_drinks", "settings"])
def test_migrated_bookmarks_bypass_the_legacy_page(dashboard: SignInFixture, utility: str) -> None:
    client, service = dashboard
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    client.cookies.set(_SESSION_COOKIE_NAME, session.session_id)
    query = f"utility={utility}&filter=a&filter=b"
    response = client.get(f"{LEGACY_UTILITIES_PATH}?{query}", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/mod-web/settings?{query}"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("remember", [False, True])
@pytest.mark.parametrize("show_api_actions", [False, True])
def test_native_dev_form_preserves_session_choice_and_destination(
    dashboard: SignInFixture, remember: bool, show_api_actions: bool
) -> None:
    client, service = dashboard
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    response = client.get(
        "/auth/dev-login",
        params={
            "level": "sudo",
            "next_path": "/mod-web?tab=apps&filter=a&filter=b&empty=&dev_api=1#content",
            "remember": str(remember).lower(),
            "show_api_actions": str(show_api_actions).lower(),
        },
        follow_redirects=False,
    )
    assert response.status_code == 307
    assert response.headers["cache-control"] == "no-store"
    destination = "/mod-web?tab=apps&filter=a&filter=b&empty="
    if show_api_actions:
        destination += "&dev_api=1"
    destination += "#content"
    assert response.headers["location"] == destination
    cookie = response.headers["set-cookie"]
    assert ("Max-Age=2592000" in cookie) is remember
    session_id = client.cookies.get(_SESSION_COOKIE_NAME)
    assert session_id is not None
    session = service._auth.current_session(
        Request(
            {
                "type": "http",
                "headers": [
                    (b"cookie", f"{_SESSION_COOKIE_NAME}={session_id}".encode())
                ],
            }
        )
    )
    assert session is not None
    assert session.persistence is ModWebSessionPersistence.from_remembered(remember)
    assert session.user.discord_id == Access_Control.dev_bypass_user_id(
        Power_Level.sudo
    )


def test_oauth_entry_and_development_gating_are_unchanged(
    dashboard: SignInFixture,
) -> None:
    client, service = dashboard
    denied = client.get(
        "/auth/dev-login", params={"level": "root"}, follow_redirects=False
    )
    assert denied.status_code == 404
    response = client.get(
        "/auth/login",
        params={"next_path": "/aliases", "remember": "true"},
        follow_redirects=False,
    )
    assert response.headers["cache-control"] == "no-store"
    location = urlsplit(response.headers["location"])
    assert location.netloc == "discord.com"
    state = parse_qs(location.query)["state"][0]
    pending = service._auth._consume_state(
        request=Request(
            {
                "type": "http",
                "headers": [
                    (b"cookie", f"{_OAUTH_STATE_COOKIE_NAME}={state}".encode())
                ],
            }
        ),
        state=state,
    )
    assert pending.next_path == "/aliases"
    assert pending.persistence is ModWebSessionPersistence.REMEMBERED


def test_expired_session_returns_to_signin(signin: SignInFixture) -> None:
    client, service = signin
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    client.cookies.set(_SESSION_COOKIE_NAME, session.session_id)
    with patch.object(service._auth, "_now", return_value=session.expires_at + 1):
        response = client.get("/auth/signin", follow_redirects=False)
    assert response.status_code == 200


def test_unconfigured_login_returns_to_setup(dashboard: SignInFixture) -> None:
    client, service = dashboard
    service._auth._config = replace(
        service._auth._config, discord_client_id=None, discord_client_secret=None
    )
    response = client.get("/auth/login?next_path=%2Faliases", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == sign_in_url("/aliases")
    assert response.headers["cache-control"] == "no-store"


def test_logout_invalidates_the_session_without_caching(
    dashboard: SignInFixture,
) -> None:
    client, service = dashboard
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    client.cookies.set(_SESSION_COOKIE_NAME, session.session_id)
    response = client.get("/auth/logout", follow_redirects=False)
    assert response.headers["cache-control"] == "no-store"
    assert (
        service._auth.current_session(
            Request(
                {
                    "type": "http",
                    "headers": [
                        (
                            b"cookie",
                            f"{_SESSION_COOKIE_NAME}={session.session_id}".encode(),
                        )
                    ],
                }
            )
        )
        is None
    )


def test_callback_logs_do_not_record_oauth_credentials(
    signin: SignInFixture, caplog: pytest.LogCaptureFixture
) -> None:
    _, service = signin
    response = service._auth.login_redirect(next_path="/aliases")
    state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
    code = "private-oauth-authorization-code"
    request = Request(
        {
            "type": "http",
            "path": "/auth/discord/callback",
            "query_string": f"code={code}&state={state}".encode(),
            "headers": [(b"cookie", f"{_OAUTH_STATE_COOKIE_NAME}={state}".encode())],
        }
    )
    with (
        patch.object(
            service._auth, "_exchange_code", return_value="private-access-token"
        ),
        patch.object(
            service._auth,
            "_fetch_user",
            return_value=ModWebUser(42, "Riley", None, None),
        ),
        caplog.at_level(logging.INFO, logger="mod_web_auth"),
    ):
        callback = asyncio.run(
            service._auth.callback_response(request=request, code=code, state=state)
        )
    assert callback.headers["location"] == "/aliases"
    assert callback.headers["cache-control"] == "no-store"
    assert "OAuth callback received" in caplog.text
    assert all(
        secret not in caplog.text for secret in (code, state, "private-access-token")
    )


def test_remote_nodes_forward_signin_paths_and_preserve_query(
    signin: SignInFixture,
) -> None:
    _, service = signin
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.ERIN],
        ),
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(
            service, "_portal_base_url", return_value="https://portal.example"
        ),
    ):
        for path in (
            "/auth/signin",
            "/auth/error",
            "/auth/login",
            "/api/signin/config",
            "/api/signin/nodes",
        ):
            assert service._remote_portal_path(path, target_node_name="erin") == path
        response = service._remote_portal_redirect(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/auth/signin",
                    "query_string": b"next_path=%2Faliases",
                    "headers": [],
                    "scheme": "https",
                    "server": ("node.example", 443),
                }
            )
        )
    assert response is not None
    assert (
        response.headers["location"]
        == "https://portal.example/auth/signin?next_path=%2Faliases"
    )


def test_remote_auth_redirect_logs_exclude_query_credentials(
    dashboard: SignInFixture, caplog: pytest.LogCaptureFixture
) -> None:
    client, service = dashboard
    target = "https://portal.example/auth/discord/callback?code=private-code&state=private-state"
    with (
        patch.object(
            service, "_remote_portal_redirect", return_value=RedirectResponse(target)
        ),
        caplog.at_level(logging.INFO, logger=config.LOGGER_TRAFFIC),
    ):
        response = client.get("/auth/discord/callback", follow_redirects=False)
    assert response.headers["location"] == target
    assert "private-code" not in caplog.text and "private-state" not in caplog.text
    assert response.headers["cache-control"] == "no-store"


def test_failed_exchange_preserves_trusted_return_context(
    dashboard: SignInFixture,
) -> None:
    client, service = dashboard
    destination = "/mod-web/nodes/erin/mods/ul?tab=mods&filter=abc"
    started = client.get(
        "/auth/login",
        params={"next_path": destination, "remember": "true"},
        follow_redirects=False,
    )
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    with patch.object(
        service._auth,
        "_exchange_code",
        side_effect=ModWebAuthError("Temporary Discord outage."),
    ):
        failed = client.get(
            "/auth/discord/callback",
            params={"code": "private-code", "state": state},
            headers={"Cookie": f"{_OAUTH_STATE_COOKIE_NAME}={state}"},
            follow_redirects=False,
        )
    query = parse_qs(urlsplit(failed.headers["location"]).query)
    assert query["next_path"] == [destination]
    assert query["remember"] == ["true"]
    assert query["detail"] == ["Temporary Discord outage."]
    assert "private-code" not in failed.headers["location"]


def test_logout_cannot_resurrect_a_concurrent_cold_session(
    signin: SignInFixture,
) -> None:
    _, service = signin
    session = service._auth._create_session(ModWebUser(42, "Riley", None, None))
    auth = ModWebAuthService(service._auth._config)
    request = Request(
        {
            "type": "http",
            "headers": [
                (b"cookie", f"{_SESSION_COOKIE_NAME}={session.session_id}".encode())
            ],
        }
    )
    read_started = Event()
    release_read = Event()
    logout_started = Event()
    logout_finished = Event()
    original_get = auth._cache.get

    def read_session(key: str, *, retry: bool = False) -> object:
        value = original_get(key, retry=retry)
        read_started.set()
        if not release_read.wait(timeout=5):
            raise TimeoutError("Session read was not released.")
        return value

    def logout() -> None:
        logout_started.set()
        auth.logout_request(request)
        logout_finished.set()

    try:
        with (
            patch.object(auth._cache, "get", side_effect=read_session),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            lookup = executor.submit(auth.current_user, request)
            assert read_started.wait(timeout=5)
            logout_request = executor.submit(logout)
            assert logout_started.wait(timeout=5)
            serialized = not logout_finished.wait(timeout=0.1)
            release_read.set()
            lookup.result(timeout=5)
            logout_request.result(timeout=5)
            assert auth.current_user(request) is None
            assert serialized
    finally:
        release_read.set()
        auth.close()


def test_slow_auth_lookup_does_not_block_public_health(
    dashboard: SignInFixture,
) -> None:
    client, service = dashboard
    started = Event()
    release = Event()

    def slow_lookup(request: Request) -> bool:
        started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("Authentication lookup was not released.")
        return False

    with (
        patch.object(service, "signed_in", side_effect=slow_lookup),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        protected = executor.submit(client.get, LEGACY_UTILITIES_PATH, follow_redirects=False)
        assert started.wait(timeout=5)
        health = executor.submit(client.get, "/mod-web/health")
        try:
            assert health.result(timeout=1).status_code == 200
        finally:
            release.set()
        assert protected.result(timeout=5).status_code == 303


@pytest.mark.parametrize(
    ("destination", "expected"),
    [
        ("/mods/ul", "/mod-web/nodes/erin/mods/ul"),
        ("/mods/Space%20Game", "/mod-web/nodes/erin/mods/Space%20Game"),
        ("/chat/caf%C3%A9", "/mod-web/nodes/erin/chat/caf%C3%A9"),
        ("/mods/100%25", "/mod-web/nodes/erin/mods/100%25"),
        ("/mods/name%23part%3F", "/mod-web/nodes/erin/mods/name%23part%3F"),
        (
            "/mod-web/nodes/erin/mods/name%23part%3F",
            "/mod-web/nodes/erin/mods/name%23part%3F",
        ),
    ],
)
def test_remote_signin_keeps_the_requested_nodes_app(
    signin: SignInFixture, destination: str, expected: str
) -> None:
    _, service = signin
    suffix = "?tab=mods&filter=a&filter=b#content"
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            config.BOT_PROFILES[config.BotProfileName.ERIN],
        ),
        patch.object(
            config, "MOD_WEB_SERVER", replace(config.MOD_WEB_SERVER, node_name="erin")
        ),
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(
            service, "_portal_base_url", return_value="https://portal.example"
        ),
    ):
        response = service._remote_portal_redirect(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/auth/signin",
                    "query_string": urlencode(
                        {"next_path": destination + suffix, "remember": "true"}
                    ).encode(),
                    "headers": [],
                    "scheme": "https",
                    "server": ("node.example", 443),
                }
            )
        )
    assert response is not None
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["next_path"] == [expected + suffix]
    assert query["remember"] == ["true"]


@pytest.mark.parametrize("stage", ["state", "session"])
def test_slow_callback_storage_does_not_block_public_health(
    dashboard: SignInFixture, stage: Literal["state", "session"]
) -> None:
    client, service = dashboard
    started = client.get("/auth/login", follow_redirects=False)
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    storage_started = Event()
    release = Event()
    consume_state = service._auth._consume_state
    create_session = service._auth._create_session

    def delay_storage() -> None:
        storage_started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("OAuth storage was not released.")

    def delayed_state(*, request: Request, state: str | None) -> PendingOAuthState:
        delay_storage()
        return consume_state(request=request, state=state)

    def delayed_session(
        user: ModWebUser,
        *,
        persistence: ModWebSessionPersistence = ModWebSessionPersistence.BROWSER_SESSION,
    ) -> ModWebSession:
        delay_storage()
        return create_session(user, persistence=persistence)

    with (
        patch.object(
            service._auth,
            "_consume_state" if stage == "state" else "_create_session",
            side_effect=delayed_state if stage == "state" else delayed_session,
        ),
        patch.object(service._auth, "_exchange_code", return_value="test-token"),
        patch.object(
            service._auth,
            "_fetch_user",
            return_value=ModWebUser(42, "Riley", None, None),
        ),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        callback = executor.submit(
            client.get,
            "/auth/discord/callback",
            params={"code": "test-code", "state": state},
            headers={"Cookie": f"{_OAUTH_STATE_COOKIE_NAME}={state}"},
            follow_redirects=False,
        )
        assert storage_started.wait(timeout=5)
        health = executor.submit(client.get, "/mod-web/health")
        try:
            assert health.result(timeout=1).status_code == 200
        finally:
            release.set()
        assert callback.result(timeout=5).status_code == 307


@pytest.mark.parametrize("provider_error", ["access_denied", "server_error", None])
def test_provider_failures_keep_validated_retry_choices(
    dashboard: SignInFixture, provider_error: str | None
) -> None:
    client, service = dashboard
    started = client.get(
        "/auth/login", params={"next_path": "/aliases"}, follow_redirects=False
    )
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    parameters = {"state": state}
    if provider_error is not None:
        parameters["error"] = provider_error
    with patch.object(service._auth, "_exchange_code") as exchange:
        failed = client.get(
            "/auth/discord/callback",
            params=parameters,
            headers={"Cookie": f"{_OAUTH_STATE_COOKIE_NAME}={state}"},
            follow_redirects=False,
        )
    retry = parse_qs(urlsplit(failed.headers["location"]).query)
    assert retry["next_path"] == ["/aliases"]
    assert retry["remember"] == ["false"]
    exchange.assert_not_called()


def test_unvalidated_callbacks_cannot_supply_retry_choices(
    dashboard: SignInFixture,
) -> None:
    client, service = dashboard
    with patch.object(service._auth, "_exchange_code") as exchange:
        failed = client.get(
            "/auth/discord/callback",
            params={
                "state": "forged-state",
                "error": "access_denied",
                "next_path": "/aliases",
                "remember": "true",
            },
            follow_redirects=False,
        )
    retry = parse_qs(urlsplit(failed.headers["location"]).query)
    assert "next_path" not in retry and "remember" not in retry
    exchange.assert_not_called()
