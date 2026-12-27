"""Aliases API integration, permissions, and complete-form save regressions."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.testclient import TestClient

import config
from checks.browser_layout import error_toast
import identity
from _security import Power_Level
from _authority import NameMutationKind
from mod_web_auth import ModWebUser
from user_preferences import ModWebUserSettings
from web_api.aliases_models import AliasProfile, AliasSaveRequest
from web_api.aliases_routes import create_aliases_router
from web_api.browser import MAX_BROWSER_JSON_BYTES, BrowserBodyLimitMiddleware
from web_dash.service import ModWebService


type AliasesFixture = tuple[TestClient, identity.Name_Cache, ModWebService]
_SCOPES_WITH_CUSTOM = tuple(scope.value for scope in config.AppScopes) + ("custom-app",)


@pytest.fixture
def aliases(tmp_path: Path) -> Iterator[AliasesFixture]:
    cache = object.__new__(identity.Name_Cache)
    cache.pointer = tmp_path / "names.json"
    cache.by_id = {
        42: identity.UserNames(account="Finch", nicknames={"Old name"}, games={"minecraft": ("Miner", None)}),
        7: identity.UserNames(account="Other", nicknames={"Taken"}, platform_ids={"steam": "76561198000000007"}),
    }
    cache.by_alias = {}
    cache.by_platform_id = {}
    cache._rebuild_aliases()
    cache._dump()
    service = ModWebService()

    def viewer(request: Request, *, required_level: Power_Level) -> ModWebUser:
        raw = request.headers.get("x-test-level")
        if raw is None:
            raise HTTPException(401, "Sign in required.")
        if Power_Level[raw] < required_level:
            raise HTTPException(403, "Insufficient permissions.")
        return ModWebUser(42, "Finch", None, None)

    def has_level(_user: ModWebUser, required: Power_Level) -> bool:
        return level.get() >= required

    level = ContextVar("alias_test_level", default=Power_Level.visitor)
    app = FastAPI()
    app.add_middleware(BrowserBodyLimitMiddleware)

    @app.middleware("http")
    async def set_level(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        token = level.set(Power_Level[request.headers.get("x-test-level", "visitor")])
        try:
            return await call_next(request)
        finally:
            level.reset(token)

    assets = tmp_path / "frontend"
    assets.mkdir()
    (assets / "index.html").write_text(
        '<html><div id="app"></div><script type="module" src="/frontend.js"></script></html>'
    )
    app.include_router(create_aliases_router(service, frontend_root=assets))
    with (
        patch.object(identity, "Name_Cache", return_value=cache),
        patch.object(service, "_require_http_user", side_effect=viewer),
        patch.object(service, "_user_has_level", side_effect=has_level),
        patch.object(service, "_alias_known_scopes", return_value=("factorio", "minecraft")),
        patch.object(service, "_user_level", side_effect=lambda _user: level.get()),
        patch.object(service._backend, "user_settings_for", return_value=ModWebUserSettings()),
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL),
        TestClient(app) as client,
    ):
        yield client, cache, service


def save_payload(aliases: AliasesFixture, user_id: int | None = 42, /, **changes: object) -> dict[str, object]:
    _, cache, service = aliases
    revision = (
        service._alias_profile(cache, user_id, ModWebUser(42, "Finch", None, None)).revision
        if user_id is not None
        else None
    )
    values: dict[str, object] = {
        "display_name": "Portal Finch",
        "general_aliases": ["New name"],
        "app_aliases": {"factorio": "Factory Finch", "minecraft": ""},
        "steam_id": "76561198000000042",
        "minecraft_uuid": "123e4567e89b12d3a456426614174000",
    }
    values.update(changes)
    return {"values": values, "expected_revision": revision}


@pytest.mark.parametrize("path", ["/aliases", "/mod-web/aliases"])
def test_standalone_pages_keep_login_and_deep_links(aliases: AliasesFixture, path: str) -> None:
    client, _, _ = aliases
    response = client.get(path + "?user=7", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["cache-control"] == "no-store"
    assert "next_path=" in response.headers["location"] and "user%3D7" in response.headers["location"]
    response = client.get(path, headers={"x-test-level": "visitor"})
    assert response.status_code == 200
    assert "socket.io" not in response.text and "_nicegui" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert client.get(path, headers={"x-test-level": "guest"}).status_code == 403


@pytest.mark.parametrize("level", ["visitor", "user", "admin", "sudo", "root"])
def test_target_permissions_are_enforced_on_reads_and_writes(aliases: AliasesFixture, level: str) -> None:
    client, _, _ = aliases
    headers = {"x-test-level": level}
    configuration = client.get("/api/aliases/config", headers=headers)
    can_manage = Power_Level[level] >= Power_Level.sudo
    assert configuration.status_code == 200
    assert configuration.json()["can_manage_users"] == can_manage
    assert {user["user_id"] for user in configuration.json()["users"]} == ({"42", "7"} if can_manage else {"42"})
    expected = 200 if can_manage else 403
    assert client.get("/api/aliases/users/7", headers=headers).status_code == expected
    assert (
        client.put("/api/aliases/users/7", headers=headers, json=save_payload(aliases, 7, steam_id="")).status_code
        == expected
    )


def test_configuration_uses_app_display_names_and_keeps_custom_scopes(aliases: AliasesFixture) -> None:
    client, _, service = aliases
    with patch.object(service, "_alias_known_scopes", return_value=_SCOPES_WITH_CUSTOM):
        response = client.get("/api/aliases/config", headers={"x-test-level": "visitor"})
    assert response.status_code == 200
    expected = {scope.value: scope.display_name for scope in config.AppScopes} | {"custom-app": "custom-app"}
    actual = response.json()["scopes"]
    assert {scope["key"]: scope["label"] for scope in actual} == expected
    assert [scope["label"] for scope in actual] == sorted(expected.values(), key=str.casefold)


def test_save_updates_all_sections_and_replays_existing_authority_mutations(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    before = cache.by_id[42].model_copy(deep=True)
    events: list[tuple[NameMutationKind, dict[str, object]]] = []

    def record_mutation(kind: NameMutationKind, **payload: object) -> None:
        events.append((kind, payload))

    with patch.object(cache, "_queue_remote_mutation", side_effect=record_mutation):
        result = client.put("/api/aliases/users/42", headers={"x-test-level": "visitor"}, json=save_payload(aliases))
    assert result.status_code == 200
    assert result.json()["changed"]
    assert result.json()["sync_state"] == "synced"
    profile = result.json()["profile"]["values"]
    assert profile["general_aliases"] == ["New name"]
    assert profile["display_name"] == "Portal Finch"
    assert profile["minecraft_uuid"] == "123e4567-e89b-12d3-a456-426614174000"
    assert profile["app_aliases"] == {"factorio": "Factory Finch", "minecraft": ""}
    assert cache.resolve_to_id("New name") == 42
    assert cache.resolve_platform_to_id("steam", "76561198000000042") == 42
    replica = object.__new__(type(cache))
    replica.pointer = cache.pointer.parent / "replica.json"
    replica.by_id = {42: before, 7: cache.by_id[7].model_copy(deep=True)}
    replica.by_alias = {}
    replica.by_platform_id = {}
    replica._rebuild_aliases()
    for kind, payload in events:
        replica.apply_mutation_event({"kind": kind.value, **payload})
    assert replica.by_id[42] == cache.by_id[42]
    unchanged = client.put(
        "/api/aliases/users/42",
        headers={"x-test-level": "visitor"},
        json={
            "values": profile,
            "expected_revision": result.json()["profile"]["revision"],
        },
    )
    assert unchanged.status_code == 200
    assert not unchanged.json()["changed"]


def test_existing_alias_collisions_do_not_block_unrelated_edits(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    cache.by_id[7].nicknames.add("Old name")
    cache.by_id[7].games["minecraft"] = ("Miner", None)
    cache._rebuild_aliases()
    headers = {"x-test-level": "visitor"}
    profile = AliasProfile.model_validate(client.get("/api/aliases/users/42", headers=headers).json())
    payload = AliasSaveRequest(
        values=profile.values.model_copy(update={"display_name": "Updated display"}),
        expected_revision=profile.revision,
    )
    response = client.put("/api/aliases/users/42", headers=headers, json=payload.model_dump())
    assert response.status_code == 200
    assert cache.get_display_override(42) == "Updated display"
    assert cache.by_id[42].nicknames == {"Old name"}
    assert cache.get_game_alias(42, "minecraft") == "Miner"


def test_stale_profile_cannot_overwrite_newer_edits(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    payload = save_payload(aliases)
    cache.set_display_override(42, "Saved in another tab")
    before = cache.pointer.read_bytes()
    response = client.put("/api/aliases/users/42", headers={"x-test-level": "visitor"}, json=payload)
    assert response.status_code == 409
    assert cache.pointer.read_bytes() == before
    assert cache.get_display_override(42) == "Saved in another tab"


def test_general_alias_replacement_writes_and_rebuilds_once(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    headers = {"x-test-level": "visitor"}
    profile = AliasProfile.model_validate(client.get("/api/aliases/users/42", headers=headers).json())
    names = [f"Nickname {index}" for index in range(100)]
    payload = AliasSaveRequest(
        values=profile.values.model_copy(update={"general_aliases": names}),
        expected_revision=profile.revision,
    )
    with (
        patch.object(cache, "_dump", wraps=cache._dump) as dump,
        patch.object(cache, "_rebuild_aliases", wraps=cache._rebuild_aliases) as rebuild,
    ):
        response = client.put("/api/aliases/users/42", headers=headers, json=payload.model_dump())
    assert response.status_code == 200
    dump.assert_called_once_with()
    rebuild.assert_called_once_with()
    assert cache.by_id[42].nicknames == set(names)
    assert cache.resolve_to_id(names[-1]) == 42


@pytest.mark.parametrize("keep_minecraft_uuid", [True, False])
def test_clearing_app_aliases_preserves_unedited_account_links(
    aliases: AliasesFixture, keep_minecraft_uuid: bool
) -> None:
    client, cache, _ = aliases
    uuid = "123e4567-e89b-12d3-a456-426614174000"
    cache.by_id[42].games = {"factorio": ("Factory Finch", "factory-account"), "minecraft": ("Miner", uuid)}
    response = client.put(
        "/api/aliases/users/42",
        headers={"x-test-level": "visitor"},
        json=save_payload(
            aliases,
            app_aliases={"factorio": "", "minecraft": ""},
            minecraft_uuid=uuid if keep_minecraft_uuid else "",
        ),
    )
    assert response.status_code == 200
    assert cache.get_game_alias(42, "factorio") is None
    assert cache.get_game_uuid(42, "factorio") == "factory-account"
    assert cache.get_game_alias(42, "minecraft") is None
    assert cache.get_game_uuid(42, "minecraft") == (uuid if keep_minecraft_uuid else None)


def test_noop_save_does_not_create_a_phantom_self_profile(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    del cache.by_id[42]
    cache._rebuild_aliases()
    headers = {"x-test-level": "visitor"}
    profile = AliasProfile.model_validate(client.get("/api/aliases/users/42", headers=headers).json())
    payload = AliasSaveRequest(values=profile.values, expected_revision=profile.revision)
    response = client.put("/api/aliases/users/42", headers=headers, json=payload.model_dump())
    assert response.status_code == 200 and not response.json()["changed"]
    assert 42 not in cache.by_id


@pytest.mark.parametrize(
    "changes",
    [
        {"steam_id": "invalid"},
        {"steam_id": "７６５６１１９８０００００００４２"},
        {"steam_id": "²"},
        {"minecraft_uuid": "invalid"},
        {"display_name": "two\nlines"},
        {"general_aliases": ["Taken"]},
        {"steam_id": "76561198000000007"},
        {"general_aliases": [" "]},
        {"app_aliases": {"unknown": "Alias"}},
    ],
)
def test_invalid_form_does_not_persist_any_fields(aliases: AliasesFixture, changes: dict[str, object]) -> None:
    client, cache, _ = aliases
    before = cache.pointer.read_bytes()
    state = cache.by_id[42].model_copy(deep=True)
    response = client.put(
        "/api/aliases/users/42", headers={"x-test-level": "visitor"}, json=save_payload(aliases, **changes)
    )
    assert response.status_code == 422
    assert cache.by_id[42] == state
    assert cache.pointer.read_bytes() == before


@pytest.mark.parametrize("steam_id", ["", "76561198000000042"])
def test_invalid_cached_steam_id_can_be_cleared_or_replaced(aliases: AliasesFixture, steam_id: str) -> None:
    client, cache, _ = aliases
    cache.by_id[42].platform_ids["steam"] = "７６５６１１９８０００００００４２"
    cache._rebuild_aliases()
    response = client.put(
        "/api/aliases/users/42",
        headers={"x-test-level": "visitor"},
        json=save_payload(aliases, steam_id=steam_id),
    )
    assert response.status_code == 200
    assert cache.by_id[42].platform_ids.get("steam") == (steam_id or None)


def test_manual_user_creation_uses_the_same_save_and_permissions(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases
    payload = {**save_payload(aliases, None, steam_id=""), "create_manual": True, "manual_display_name": "Manual Finch"}
    assert client.get("/api/aliases/users/123", headers={"x-test-level": "sudo"}).status_code == 404
    assert 123 not in cache.by_id
    assert client.put("/api/aliases/users/123", headers={"x-test-level": "visitor"}, json=payload).status_code == 403
    response = client.put("/api/aliases/users/123", headers={"x-test-level": "sudo"}, json=payload)
    assert response.status_code == 200
    assert cache.by_id[123].is_manual and cache.by_id[123].global_name == "Manual Finch"
    assert cache.by_id[123].nicknames == {"New name"}
    before = cache.pointer.read_bytes()
    assert client.put("/api/aliases/users/123", headers={"x-test-level": "sudo"}, json=payload).status_code == 409
    assert cache.pointer.read_bytes() == before


def test_sync_failure_is_explicit_and_noop_save_retries(aliases: AliasesFixture, tmp_path: Path) -> None:
    client, cache, service = aliases
    pending_path = tmp_path / "pending.jsonl"
    pending_path.touch()
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(cache, "_queue_remote_mutation"),
        patch("authority_service.authority_pending_names_path", return_value=pending_path),
        patch.object(
            service,
            "_sync_name_cache_with_authority_if_remote_async",
            new=AsyncMock(side_effect=RuntimeError("offline")),
        ),
    ):
        response = client.put("/api/aliases/users/42", headers={"x-test-level": "visitor"}, json=save_payload(aliases))
    assert response.status_code == 200 and response.json()["sync_state"] == "pending"
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch("authority_service.authority_pending_names_path", return_value=pending_path),
        patch.object(service, "_sync_name_cache_with_authority_if_remote_async", new=AsyncMock()) as retry,
    ):
        profile = AliasProfile.model_validate(response.json()["profile"])
        response = client.put(
            "/api/aliases/users/42",
            headers={"x-test-level": "visitor"},
            json={
                "values": profile.values.model_dump(),
                "expected_revision": profile.revision,
            },
        )
    assert response.status_code == 200 and response.json()["sync_state"] == "synced"
    retry.assert_awaited_once()


def test_sync_succeeds_when_another_worker_already_delivered_the_queue(aliases: AliasesFixture, tmp_path: Path) -> None:
    client, cache, _ = aliases
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(cache, "_queue_remote_mutation"),
        patch("authority_service.authority_pending_names_path", return_value=tmp_path / "absent.jsonl"),
        patch.object(cache, "flush_pending_mutations", return_value=0),
        patch.object(cache, "refresh_from_authority", return_value=True) as refresh,
    ):
        response = client.put("/api/aliases/users/42", headers={"x-test-level": "visitor"}, json=save_payload(aliases))
    assert response.status_code == 200 and response.json()["sync_state"] == "synced"
    refresh.assert_called_once_with()


@pytest.mark.parametrize("user_id", ["1", "123456789012345678", str((1 << 63) - 1)])
def test_valid_uncached_user_ids_are_accepted(aliases: AliasesFixture, user_id: str) -> None:
    client, _, _ = aliases
    assert client.get(f"/api/aliases/users/{user_id}", headers={"x-test-level": "sudo"}).status_code == 404


@pytest.mark.parametrize("user_id", ["0", "-1", str(1 << 63), "not-a-user", "１２３"])
def test_invalid_user_ids_are_rejected(aliases: AliasesFixture, user_id: str) -> None:
    client, _, _ = aliases
    assert client.get(f"/api/aliases/users/{user_id}", headers={"x-test-level": "sudo"}).status_code == 422


def test_write_requires_same_origin_and_login(aliases: AliasesFixture) -> None:
    client, _, _ = aliases
    path = "/api/aliases/users/42"
    assert client.put(path, json=save_payload(aliases)).status_code == 401
    assert (
        client.put(
            path, json=save_payload(aliases), headers={"x-test-level": "visitor", "origin": "https://hostile.invalid"}
        ).status_code
        == 403
    )


def test_body_limit_rejects_chunked_requests_before_parsing(aliases: AliasesFixture) -> None:
    client, cache, _ = aliases

    def chunks() -> Iterator[bytes]:
        yield b'{"values":{"display_name":"'
        yield b"x" * MAX_BROWSER_JSON_BYTES
        yield b'"}}'

    before = cache.pointer.read_bytes()
    response = client.put(
        "/api/aliases/users/42",
        headers={"x-test-level": "visitor", "content-type": "application/json"},
        content=chunks(),
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"
    assert cache.pointer.read_bytes() == before


def test_cancelled_save_finishes_before_releasing_the_cache_lock(aliases: AliasesFixture) -> None:
    _, cache, service = aliases
    request = Request({"type": "http", "headers": [(b"x-test-level", b"visitor")]})

    async def exercise() -> None:
        entered = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def block_until_released[**P, R](operation: Callable[P, R]) -> Callable[P, R]:
            def blocked(*args: P.args, **kwargs: P.kwargs) -> R:
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(timeout=5):
                    raise TimeoutError("Save was not released by the test.")
                return operation(*args, **kwargs)

            return blocked

        with patch.object(cache, "save_alias_profile", side_effect=block_until_released(cache.save_alias_profile)):
            saving = asyncio.create_task(
                service.save_alias_profile(
                    request,
                    42,
                    AliasSaveRequest.model_validate(save_payload(aliases)),
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=5)
            saving.cancel()
            reading = asyncio.create_task(service.alias_profile(request, 42))
            configuration = asyncio.create_task(service.alias_configuration(request))
            try:
                await asyncio.sleep(0.02)
                assert not saving.done() and not reading.done() and not configuration.done()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await saving
            assert (await reading).values.display_name == "Portal Finch"
            await configuration

    asyncio.run(exercise())


@pytest.mark.skipif(not os.environ.get("YUKIBOT_ALIASES_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize("width", [320, 360, 481, 600, 768, 1440])
def test_browser_editor_preserves_drafts_and_saves_consistently(aliases: AliasesFixture, width: int) -> None:
    import shutil
    import socket
    import time

    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from playwright.sync_api import expect, sync_playwright

    client, cache, service = aliases
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    assets = cache.pointer.parent / "frontend"
    shutil.copy2(dist / "index.html", assets / "index.html")
    assert isinstance(client.app, FastAPI)
    client.app.mount("/mod-web/frontend/assets", StaticFiles(directory=dist / "assets"))
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="error"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Browser test server did not start.")
        time.sleep(0.01)
    try:
        with (
            patch.object(service, "_alias_known_scopes", return_value=_SCOPES_WITH_CUSTOM),
            patch.object(config, "MOD_WEB_BUILD_SHA", "abcdef1"),
            sync_playwright() as playwright,
        ):
            browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
            page = browser.new_page(
                viewport={"width": width, "height": 1000}, extra_http_headers={"x-test-level": "sudo"}
            )
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            writes: list[str] = []
            page.on("request", lambda request: writes.append(request.url) if request.method == "PUT" else None)
            page.goto(f"http://127.0.0.1:{port}/mod-web/aliases")
            expect(page.locator(".site-header").get_by_role("heading", name="Identity & Aliases", level=1, exact=True)).to_be_visible()
            account = page.locator(".account-identity")
            expect(account).to_have_accessible_description("Finch")
            if width == 768:
                for viewport, size in ((601, "150%"), (601, "200%"), (768, "200%")):
                    page.set_viewport_size({"width": viewport, "height": 1000})
                    page.evaluate("size => document.documentElement.style.fontSize = size", size)
                    assert account.evaluate("""account => {
                        const bounds = account.getBoundingClientRect();
                        const title = document.querySelector('.header-location').getBoundingClientRect();
                        return bounds.top >= title.bottom || bounds.left >= title.right;
                    }"""), f"Account overlaps the page title at {viewport}px, {size} text"
                page.evaluate("document.documentElement.style.removeProperty('font-size')")
            expect(page.get_by_role("link", name="Yukibot", exact=True)).to_have_attribute("href", "/mod-web")
            assert page.locator(".aliases-page").evaluate("element => getComputedStyle(element).display") == "grid"
            assert page.locator(".alias-save-bar").evaluate("element => getComputedStyle(element).position") == "sticky"
            columns = page.locator(".alias-layout").evaluate(
                "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
            )
            assert columns == (1 if width <= 760 else 2)
            for section in page.locator(".alias-section").all():
                panel_box = section.bounding_box()
                fields_box = section.locator(":scope > .field-grid").bounding_box()
                assert panel_box is not None and fields_box is not None
                assert abs(fields_box["x"] - panel_box["x"] - 1) < 1
                assert abs(fields_box["width"] - panel_box["width"] + 2) < 1
            assert page.locator(".alias-apps .field-cell").last.evaluate(
                "element => Math.abs(element.getBoundingClientRect().width - "
                "element.parentElement.getBoundingClientRect().width) < 1"
            ), "The final field in an odd app list should fill the row"
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(directory) / f"aliases-initial-{width}.png"), full_page=True)
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("")
            expect(page.get_by_role("textbox", name="Steam ID", exact=True)).to_have_accessible_description("Steam64")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            expect(page.get_by_role("contentinfo", name="Deployment")).to_have_count(0)
            for field in page.get_by_role("textbox").all():
                field.focus()
                expect(field).to_be_in_viewport()
                assert field.evaluate(
                    "element => element.getBoundingClientRect().bottom <= "
                    "document.querySelector('.alias-save-bar').getBoundingClientRect().top"
                ), f"Focused field {field.get_attribute('id')} is obscured by the save bar"
            expect(page.get_by_role("button", name="Clear Display name", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Clear Minecraft", exact=True).click()
            expect(page.get_by_role("textbox", name="Minecraft", exact=True)).to_have_value("")
            expect(page.get_by_role("textbox", name="Minecraft", exact=True)).to_be_focused()
            assert cache.get_game_alias(42, "minecraft") == "Miner"
            page.get_by_role("button", name="Discard changes").click()
            expect(page.get_by_role("textbox", name="Minecraft", exact=True)).to_have_value("Miner")
            page.get_by_role("textbox", name="Display name", exact=True).fill("New display")
            page.get_by_role("textbox", name="General aliases", exact=True).fill("Draft alias")
            page.get_by_role("textbox", name="General aliases", exact=True).dispatch_event(
                "keydown", {"key": "Enter", "isComposing": True}
            )
            expect(page.get_by_role("textbox", name="General aliases", exact=True)).to_have_value("Draft alias")
            expect(page.get_by_label("Remove Draft alias")).to_have_count(0)
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(directory) / f"aliases-add-enabled-{width}.png"))
            page.get_by_role("button", name="Add", exact=True).click()
            page.get_by_label("Remove Old name", exact=True).click()
            assert writes == [] and cache.by_id[42].nicknames == {"Old name"}
            page.route("**/api/aliases/users/7", lambda route: route.fulfill(status=503), times=1)
            page.get_by_label("Editing user").select_option("7")
            toast = page.get_by_role('region', name='Notifications', exact=True).get_by_role('article')
            expect(toast).to_contain_text("HTTP 503")
            expect(page.get_by_label("Editing user")).to_have_value("42")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("New display")
            page.get_by_label("Editing user").select_option("7")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("")
            page.get_by_label("Editing user").select_option("42")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("New display")
            expect(page.get_by_label("Remove Draft alias")).to_be_visible()
            cache.set_display_override(7, "Changed elsewhere")
            page.get_by_label("Editing user").select_option("7")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Changed elsewhere")
            page.get_by_label("Editing user").select_option("42")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("New display")
            page.get_by_role("button", name="Discard changes").click()
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("")
            expect(page.get_by_label("Remove Old name")).to_be_visible()
            assert writes == []
            page.get_by_role("textbox", name="Display name", exact=True).fill("Saved display")
            page.get_by_role("textbox", name="General aliases", exact=True).fill("Saved alias")
            save_bar = page.locator(".alias-save-bar")
            bar_height = save_bar.evaluate("element => element.offsetHeight")
            page.get_by_label("Steam ID", exact=True).fill("invalid")
            page.get_by_role("button", name="Save changes", exact=True).click()
            problem = error_toast(page)
            expect(problem).to_contain_text("steam_id must be numeric")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_enabled()
            expect(problem).to_be_in_viewport()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(directory) / f"aliases-validation-{width}.png"))
            assert cache.get_display_override(42) is None
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            long_error = "Validation problem. " * 200
            page.route("**/api/aliases/users/42", lambda route: route.fulfill(status=422, json={"detail": long_error}), times=1)
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(problem.locator(".message")).to_contain_text("Validation problem.")
            expect(problem).to_be_in_viewport()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_in_viewport()
            assert save_bar.evaluate("element => element.offsetHeight") == bar_height
            problem.get_by_text("Details", exact=True).click()
            expect(problem.locator("pre")).to_have_text(long_error)
            problem.get_by_text("Details", exact=True).click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_label("Steam ID", exact=True).fill("76561198000000042")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_text("All changes saved", exact=True)).to_be_visible()
            assert cache.get_display_override(42) == "Saved display"
            expect(account).to_have_accessible_description("Discord · Finch Alias · Saved display")
            assert cache.by_id[42].nicknames == {"Old name", "Saved alias"}
            with (
                patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
                patch.object(cache, "_queue_remote_mutation"),
                patch.object(
                    service,
                    "_sync_name_cache_with_authority_if_remote_async",
                    new=AsyncMock(side_effect=RuntimeError("offline")),
                ) as sync,
            ):
                page.get_by_role("textbox", name="Display name", exact=True).fill("Pending display")
                page.get_by_role("button", name="Save changes", exact=True).click()
                expect(toast.get_by_role("button", name="Retry", exact=True)).to_be_enabled()
                page.get_by_role("textbox", name="Display name", exact=True).fill("Temporary edit")
                expect(toast).to_have_count(0)
                page.get_by_role("button", name="Discard changes", exact=True).click()
                expect(toast.get_by_role("button", name="Retry", exact=True)).to_be_enabled()
                page.route("**/api/aliases/users/7", lambda route: route.fulfill(status=503), times=1)
                page.get_by_label("Editing user").select_option("7")
                expect(toast.filter(has_text="HTTP 503")).to_be_visible()
                expect(toast.filter(has_text="pending")).to_be_visible()
                expect(page.get_by_label("Editing user")).to_have_value("42")
                sync.side_effect = None
                page.get_by_label("Editing user").select_option("7")
                expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Changed elsewhere")
                page.get_by_label("Editing user").select_option("42")
                expect(toast).to_have_count(1)
                expect(toast.get_by_role("button", name="Retry", exact=True)).to_be_enabled()
                toast.get_by_role("button", name="Retry", exact=True).click()
                expect(page.get_by_text("All changes saved", exact=True)).to_be_visible()
                assert sync.await_count == 2
            page.get_by_role("textbox", name="Display name", exact=True).fill("Stale draft")
            cache.set_display_override(42, "Newer saved display")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(problem).to_contain_text("changed since you loaded it")
            expect(problem).to_be_in_viewport()
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Stale draft")
            assert cache.get_display_override(42) == "Newer saved display"
            page.get_by_label("Editing user").select_option("7")
            page.get_by_label("Editing user").select_option("42")
            conflict = toast.filter(has_text="This draft conflicts with a newer saved profile.")
            expect(conflict).to_be_in_viewport()
            assert save_bar.evaluate("element => element.offsetHeight") == bar_height
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(directory) / f"aliases-conflict-{width}.png"))
            page.get_by_role("button", name="Reload profile").click()
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Newer saved display")
            expect(account).to_have_accessible_description("Discord · Finch Alias · Newer saved display")
            page.get_by_role("textbox", name="Display name", exact=True).fill("Saved display")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_text("All changes saved", exact=True)).to_be_visible()
            page.get_by_text("Add user", exact=True).click()
            expect(page.get_by_label("Discord user ID", exact=True)).to_be_focused()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(directory) / f"aliases-add-user-{width}.png"))
            page.keyboard.press("Escape")
            expect(page.get_by_label("Discord user ID", exact=True)).not_to_be_visible()
            expect(page.get_by_text("Add user", exact=True)).to_be_focused()
            page.get_by_text("Add user", exact=True).click()
            page.get_by_role("heading", name="Identity & Aliases").click()
            expect(page.get_by_label("Discord user ID", exact=True)).not_to_be_visible()
            page.get_by_text("Add user", exact=True).click()
            page.get_by_label("Discord user ID", exact=True).fill(str(1 << 63))
            page.get_by_role("button", name="Open draft").click()
            expect(problem).to_contain_text("valid positive snowflake")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            page.get_by_label("Discord user ID", exact=True).fill("123")
            page.get_by_label("Account display name (optional)", exact=True).fill("Manual Finch")
            page.get_by_role("button", name="Open draft").click()
            expect(page.get_by_label("Editing user")).to_have_value("123")
            assert 123 not in cache.by_id
            page.get_by_role("textbox", name="Display name", exact=True).fill("Keep this manual draft")
            page.get_by_text("Add user", exact=True).click()
            page.get_by_label("Discord user ID", exact=True).fill("123")
            page.get_by_role("button", name="Open draft").click()
            expect(problem).to_contain_text("already listed")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Keep this manual draft")
            page.get_by_text("Add user", exact=True).click()
            page.get_by_role("button", name="Discard changes").click()
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            assert 123 not in cache.by_id
            # A queued toggle must not steal focus from a field that was already selected.
            manual_name = page.get_by_label("Account display name (optional)", exact=True)
            manual_name.evaluate("""async input => {
                const panel = input.closest('details');
                const toggled = new Promise(resolve => panel.addEventListener('toggle', resolve, { once: true }));
                panel.open = true;
                input.focus();
                await toggled;
            }""")
            expect(manual_name).to_be_focused()
            page.keyboard.press("Escape")
            page.get_by_text("Add user", exact=True).click()
            page.get_by_label("Discord user ID", exact=True).fill("123")
            manual_name.fill("Manual Finch")
            page.get_by_role("button", name="Open draft").click()
            expect(page.get_by_label("Editing user")).to_have_value("123")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_text("All changes saved", exact=True)).to_be_visible()
            assert cache.by_id[123].is_manual
            expect(account).to_have_accessible_description("Discord · Finch Alias · Saved display")
            assert urlsplit(page.url).query == "user=123"
            page.reload()
            expect(page.get_by_label("Editing user")).to_have_value("123")
            page.get_by_label("Editing user").select_option("42")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(directory) / f"aliases-{width}.png"), full_page=True)
            page.reload()
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            page.set_extra_http_headers({"x-test-level": "visitor"})
            page.goto(f"http://127.0.0.1:{port}/aliases?user=7")
            expect(page.get_by_role("textbox", name="Display name", exact=True)).to_have_value("Saved display")
            expect(page.get_by_label("Editing user")).to_have_count(0)
            expect(page.get_by_text("Add user", exact=True)).to_have_count(0)
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(directory) / f"aliases-visitor-{width}.png"), full_page=True)
            assert not errors
            page.get_by_role('textbox', name='Display name', exact=True).fill('Preserved across sign-in')
            page.get_by_role('textbox', name='General aliases', exact=True).fill('Kept alias')
            page.route('**/api/aliases/users/42', lambda route: route.fulfill(status=401, json={'detail': 'Session expired.'}) if route.request.method == 'PUT' else route.continue_())
            page.route('**/auth/signin?*', lambda route: route.fulfill(content_type='text/html', body='<h1>Sign in</h1>'))
            page.get_by_role('button', name='Save changes', exact=True).click()
            page.wait_for_url('**/auth/signin?*')
            assert parse_qs(urlsplit(page.url).query)['next_path'] == ['/aliases']
            assert cache.get_display_override(42) == 'Saved display'
            page.unroute('**/api/aliases/users/42')
            page.goto(f'http://127.0.0.1:{port}/aliases')
            expect(page.get_by_role('textbox', name='Display name', exact=True)).to_have_value('Preserved across sign-in')
            expect(page.get_by_role('button', name='Remove Kept alias', exact=True)).to_be_visible()
            if width == 320:
                page.get_by_role('button', name='Discard changes', exact=True).click()
                page.set_extra_http_headers({'x-test-level': 'sudo'})
                return_path = f'http://127.0.0.1:{port}/aliases?user=7'
                page.goto(return_path)
                page.get_by_text('Add user', exact=True).click()
                page.get_by_label('Discord user ID', exact=True).fill('777')
                page.get_by_role('button', name='Open draft', exact=True).click()
                page.get_by_role('textbox', name='Display name', exact=True).fill('Preserved manual draft')
                page.route('**/api/aliases/users/777', lambda route: route.fulfill(status=401, json={'detail': 'Session expired.'}) if route.request.method == 'PUT' else route.continue_())
                page.get_by_role('button', name='Save changes', exact=True).click()
                page.wait_for_url('**/auth/signin?*')
                assert parse_qs(urlsplit(page.url).query)['next_path'] == ['/aliases?user=7']
                page.unroute('**/api/aliases/users/777')
                page.goto(return_path)
                expect(page.get_by_label('Editing user')).to_have_value('777')
                expect(page.get_by_role('textbox', name='Display name', exact=True)).to_have_value('Preserved manual draft')
            assert not errors
            page.close()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
