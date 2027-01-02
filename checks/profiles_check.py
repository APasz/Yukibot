"""Profile migration, account linking, admin permissions and lifecycle."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI

import authority_service
import profile_service
from _authority import write_json_object
from _security import Access_Control, Power_Level
from checks.aliases_helpers import AliasesFixture
from checks.aliases_helpers import aliases as aliases
from checks.browser_layout import chromium_session
from checks.browser_server import request_viewer, serve_frontend
from profile_models import (
    AccessSnapshot,
    DirectoryEntry,
    DirectoryQuery,
    GameAccount,
    HistoryQuery,
    LinkQuery,
    Observation,
    ProfileAction,
    ProfileChange,
)
from profile_store import ProfileStore
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    DateFormat,
    ModWebChatSettings,
    ModWebUserSettings,
    UserSettingsConflictError,
    parse_user_settings_payload,
    serialize_user_settings_payload,
)
from web_api.users_routes import create_users_router

ROOT = 42
SUDO = 7
ADMIN = 8
PLAYER = 11
STEAM = GameAccount(provider="steam", identifier="76561198000000001")
GAME = Observation(source="game", account=STEAM, name="Heron")
REQUEST = LinkQuery(discord_id=PLAYER, account=STEAM)
MC = "12345678-1234-1234-1234-123456789012"


def migrate(tmp_path: Path) -> ProfileStore:
    store = ProfileStore(tmp_path / ".yukibot/users.db")
    store.initialise(
        roles=tmp_path / "users.json", names=tmp_path / "discord_names.json", settings=tmp_path / "settings.json"
    )
    return store


@pytest.fixture
def profiles(tmp_path: Path) -> ProfileStore:
    write_json_object(
        tmp_path / "users.json", {"roots": [ROOT], "sudoers": [SUDO], "admins": [ADMIN], "users": [PLAYER]}
    )
    write_json_object(
        tmp_path / "discord_names.json",
        {
            str(PLAYER): {
                "account": "Robin",
                "games": {"minecraft": ["Builder", MC], "other": ["Somebody", "saved-id"]},
            },
            "99": {"account": "Sparrow"},
        },
    )
    write_json_object(tmp_path / "settings.json", serialize_user_settings_payload({55: DEFAULT_USER_SETTINGS}))
    return migrate(tmp_path)


def find(store: ProfileStore, uid: int | None = PLAYER) -> DirectoryEntry:
    return next(
        row
        for row in store.directory(DirectoryQuery(actor=ROOT)).users
        if row.discord_id == (str(uid) if uid else None)
    )


def apply(
    store: ProfileStore, user: DirectoryEntry, action: ProfileAction, actor: int = ROOT, **values: object
) -> None:
    change = ProfileChange.model_validate(
        dict(profile_id=user.profile_id, revision=user.revision, action=action, **values)
    )
    store.directory(DirectoryQuery(actor=actor, change=change))


def test_union_and_restart(profiles: ProfileStore, tmp_path: Path) -> None:
    directory = profiles.directory(DirectoryQuery(actor=ROOT))
    assert len(directory.users) == 6 and all(user.first_seen is None for user in directory.users)
    assert find(profiles, 99).label == "Sparrow"
    assert find(profiles, 55).level == Power_Level.guest
    apply(profiles, find(profiles), ProfileAction.LEVEL, ADMIN, level=Power_Level.visitor)
    assert find(migrate(tmp_path)).level == Power_Level.visitor
    assert (tmp_path / ".yukibot/before-users-db/users.json").read_bytes() == (tmp_path / "users.json").read_bytes()


def test_migration_uses_the_same_normalised_names_as_the_editor(tmp_path: Path) -> None:
    from checks.identity_helpers import make_name_cache
    from profile_models import AliasValues

    original = {str(PLAYER): {"display_overrides": {"value": "  Finch  "}, "guild_names": {"1": ""}}}
    write_json_object(tmp_path / "discord_names.json", original)
    db = migrate(tmp_path)
    entry = db.names()[PLAYER]
    assert entry.display_overrides.value == "Finch" and not entry.guild_names
    cache = make_name_cache(tmp_path / "unused.json")
    with patch.object(authority_service, "profile_store", db):
        cache.reload_profiles()
    assert AliasValues.from_names(cache.by_id[PLAYER], []).revision() == AliasValues.from_names(entry, []).revision()


def test_rollback_failed_import(tmp_path: Path) -> None:
    item = {"platform_ids": {"steam": STEAM.identifier}}
    write_json_object(tmp_path / "discord_names.json", {"1": item, "2": item})
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        migrate(tmp_path)
    write_json_object(tmp_path / "discord_names.json", {"1": item})
    assert len(migrate(tmp_path).names()) == 1


def test_review_requires_sudo_and_preserves_permissions(profiles: ProfileStore) -> None:
    with ThreadPoolExecutor(4) as workers:
        list(workers.map(profiles.observe, [GAME] * 8))
    assert len(profiles.directory(DirectoryQuery(actor=ROOT)).users) == 7
    for _ in range(2):
        assert profiles.request_link(REQUEST)
    user = find(profiles)
    (request,) = user.requests
    assert user.last_game is None and not profiles.names()[PLAYER].platform_ids
    with pytest.raises(PermissionError):
        apply(profiles, user, ProfileAction.APPROVE, ADMIN, request_id=request.request_id)
    apply(profiles, user, ProfileAction.APPROVE, SUDO, request_id=request.request_id)
    updated = find(profiles)
    assert updated.level == Power_Level.user and updated.last_game and not updated.requests
    assert profiles.names()[PLAYER].platform_ids["steam"] == STEAM.identifier
    assert not profiles.request_link(REQUEST)
    assert not profiles.accepts_event(PLAYER, 0)
    assert not any(u.discord_id is None for u in profiles.directory(DirectoryQuery(actor=ROOT)).users)
    assert profiles.history(HistoryQuery(actor=ADMIN, profile_id=user.profile_id))[0].actor == str(SUDO)


def test_player_rename_requires_a_fresh_link_review(profiles: ProfileStore) -> None:
    profiles.observe(GAME)
    profiles.request_link(REQUEST)
    original = find(profiles)
    (request,) = original.requests
    profiles.observe(GAME)
    assert find(profiles).revision == original.revision
    profiles.observe(GAME.model_copy(update={"name": "Swift"}))
    with pytest.raises(ValueError, match="Profile changed"):
        apply(profiles, original, ProfileAction.APPROVE, SUDO, request_id=request.request_id)
    current = find(profiles)
    assert current.requests[0].player == "Swift"
    apply(profiles, current, ProfileAction.APPROVE, SUDO, request_id=request.request_id)
    assert find(profiles).last_game


def test_rejection_and_stale_request(profiles: ProfileStore) -> None:
    profiles.observe(GAME)
    profiles.request_link(REQUEST)
    user = find(profiles)
    (request,) = user.requests
    apply(profiles, user, ProfileAction.REJECT, SUDO, request_id=request.request_id)
    with pytest.raises(ValueError):
        apply(profiles, user, ProfileAction.APPROVE, SUDO, request_id=request.request_id)
    assert not find(profiles).requests and find(profiles, None).label == "Heron"


def test_permissions_and_history(profiles: ProfileStore) -> None:
    with pytest.raises(PermissionError):
        profiles.directory(DirectoryQuery(actor=PLAYER))
    with pytest.raises(PermissionError):
        profiles.history(HistoryQuery(actor=PLAYER, profile_id=1))
    for actor, target, action in (
        (SUDO, SUDO, ProfileAction.DISABLE),
        (ADMIN, PLAYER, ProfileAction.RESET),
        (SUDO, PLAYER, ProfileAction.DELETE),
        (ROOT, ROOT, ProfileAction.BLOCK),
    ):
        with pytest.raises(PermissionError):
            apply(profiles, find(profiles, target), action, actor)
    with pytest.raises(PermissionError):
        apply(profiles, find(profiles), ProfileAction.LEVEL, ADMIN, level=Power_Level.admin)
    user = find(profiles)
    apply(profiles, user, ProfileAction.NOTE, ADMIN, note="Private")
    with pytest.raises(ValueError):
        apply(profiles, user, ProfileAction.DISABLE)
    assert "Private" not in str(profiles.history(HistoryQuery(actor=ROOT, profile_id=user.profile_id)))


def test_block_erases_profile_and_retains_selected_ids(profiles: ProfileStore) -> None:
    profiles.observe(Observation(source="login", discord_id=PLAYER))
    profiles.save_preferences(PLAYER, DEFAULT_USER_SETTINGS, None)
    apply(profiles, find(profiles), ProfileAction.NOTE, note="Private")
    apply(profiles, find(profiles), ProfileAction.BLOCK)
    blocked = find(profiles)
    assert {item.identifier for item in blocked.accounts} == {str(PLAYER), MC, "saved-id"}
    assert not blocked.aliases and not blocked.note and blocked.last_login is None
    assert PLAYER not in profiles.names()
    assert not profiles.accepts_event(PLAYER, 0)
    profiles.observe(Observation(source="game", account=GameAccount(provider="minecraft", identifier=MC)))
    assert find(profiles).last_game is None
    assert PLAYER in profiles.permissions()["denied"]
    apply(profiles, blocked, ProfileAction.UNBLOCK)
    profiles.observe(Observation(source="discord", discord_id=PLAYER, generation=2))
    assert find(profiles).level == Power_Level.guest
    assert not profiles.accepts_event(PLAYER, 0)


def test_block_can_exclude_a_mistaken_link(profiles: ProfileStore) -> None:
    user = find(profiles)
    apply(profiles, user, ProfileAction.BLOCK, exclude=[i for i in user.accounts if i.provider == "minecraft"])
    profiles.observe(Observation(source="game", account=GameAccount(provider="minecraft", identifier=MC), name="Robin"))
    assert find(profiles, None).label == "Robin"


def test_disabled_users_and_deleted_users(profiles: ProfileStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(authority_service, "access", AccessSnapshot())
    acl = Access_Control()
    assert acl.can(PLAYER, Power_Level.user)
    apply(profiles, find(profiles), ProfileAction.DISABLE, SUDO)
    assert acl.reload() and not acl.can(PLAYER, Power_Level.guest)
    apply(profiles, find(profiles), ProfileAction.ENABLE, SUDO)
    assert acl.reload() and acl.can(PLAYER, Power_Level.user)
    apply(profiles, find(profiles), ProfileAction.DELETE)
    assert PLAYER not in profiles.names()
    profiles.observe(Observation(source="login", discord_id=PLAYER, generation=2))
    assert find(profiles).level == Power_Level.guest


def test_settings_readers_see_authority_writes_and_resets(
    profiles: ProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _authority_server import AuthorityServer
    from user_settings_store import ModWebUserSettingsStore

    monkeypatch.setattr(authority_service, "profile_store", profiles)
    first = ModWebUserSettingsStore()
    second = ModWebUserSettingsStore()
    assert first.get(user_id=PLAYER) == DEFAULT_USER_SETTINGS
    defaults = AuthorityServer._mutate_user_settings(
        {"user_id": PLAYER, "settings": DEFAULT_USER_SETTINGS.model_dump(mode="json")}, check_revision=False
    )
    assert parse_user_settings_payload(defaults)[PLAYER] == DEFAULT_USER_SETTINGS
    assert PLAYER not in parse_user_settings_payload(profiles.preferences())
    settings = ModWebUserSettings(pinned_drink_units=("AU",))
    saved = AuthorityServer._mutate_user_settings(
        {"user_id": PLAYER, "settings": settings.model_dump(mode="json")}, check_revision=False
    )
    assert saved == profiles.preferences()
    assert first.get(user_id=PLAYER) == settings
    with patch.object(profiles, "transaction", side_effect=AssertionError("Expected a cached read")):
        assert second.get(user_id=PLAYER) == settings
    apply(profiles, find(profiles), ProfileAction.RESET)
    assert first.get(user_id=PLAYER) == DEFAULT_USER_SETTINGS
    assert second.set(user_id=PLAYER, settings=settings)
    assert first.get(user_id=PLAYER) == settings
    apply(profiles, find(profiles), ProfileAction.BLOCK)
    assert first.get(user_id=PLAYER) == DEFAULT_USER_SETTINGS
    assert second.get(user_id=PLAYER, refresh=True) == DEFAULT_USER_SETTINGS


def test_settings_conflicts_and_reset(profiles: ProfileStore) -> None:
    settings = ModWebUserSettings(
        pinned_drink_units=("AU",),
        web_chat=ModWebChatSettings(use_24_hour_time=False, date_format=DateFormat.MONTH_DAY_YEAR),
    )
    assert profiles.save_preferences(PLAYER, settings, None)
    with pytest.raises(UserSettingsConflictError):
        profiles.save_preferences(PLAYER, DEFAULT_USER_SETTINGS, "stale")
    apply(profiles, find(profiles), ProfileAction.RESET, section="web_chat")
    assert profiles.user_preferences(PLAYER) == ModWebUserSettings(pinned_drink_units=("AU",))
    apply(profiles, find(profiles), ProfileAction.RESET, section="pinned_drink_units")
    assert not profiles.save_preferences(PLAYER, DEFAULT_USER_SETTINGS, None)


@pytest.fixture
def users_server(aliases: AliasesFixture, profiles: ProfileStore, tmp_path: Path) -> Iterator[str]:
    client, cache, service = aliases
    assert isinstance(client.app, FastAPI)
    assets = tmp_path / "frontend"
    client.app.include_router(create_users_router(service, frontend_root=assets))
    with (
        patch.object(authority_service, "profile_store", profiles),
        patch.object(authority_service, "check_link", profile_service.check_link),
        patch.object(authority_service, "access", AccessSnapshot()),
        patch.object(service._backend, "_acl", Access_Control()),
        patch.object(profile_service, "Name_Cache", return_value=cache),
        patch.object(service, "_require_http_user", side_effect=partial(request_viewer, use_user_header=True)),
        serve_frontend(client, assets) as base,
    ):
        yield base


@pytest.mark.skipif(not os.environ.get("YUKIBOT_ALIASES_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize("use_24_hour", [True, False])
def test_users_activity_uses_viewer_formats(
    users_server: str, aliases: AliasesFixture, profiles: ProfileStore, use_24_hour: bool,
) -> None:
    from playwright.sync_api import expect

    profiles.observe(Observation(source="login", discord_id=PLAYER))
    seen = find(profiles).last_seen
    assert seen is not None
    instant = datetime.fromtimestamp(seen, UTC)
    time = instant.strftime("%H:%M") if use_24_hour else instant.strftime("%I:%M %p").lstrip("0")
    expected = f"{instant:%Y-%m-%d}, {time}"
    preferences = ModWebUserSettings(
        web_chat=ModWebChatSettings(use_24_hour_time=use_24_hour, date_format=DateFormat.YEAR_MONTH_DAY)
    )
    _, _, service = aliases
    with (
        patch.object(service._backend, "user_settings_for", return_value=preferences),
        chromium_session() as browser,
        browser.new_page(extra_http_headers={"x-test-level": "root"}, locale="en-US", timezone_id="UTC") as page,
    ):
        page.goto(users_server + "/users")
        row = page.get_by_role("button", name="Robin")
        expect(row.locator(".seen")).to_contain_text(expected)
        expect(page.get_by_role("button", name="Sparrow").locator(".seen")).to_have_text("—")
        row.click()
        expect(page.locator(".dates span").filter(has_text=expected)).to_have_count(3)


@pytest.mark.skipif(not os.environ.get("YUKIBOT_ALIASES_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize(("width", "actor"), [(320, SUDO), (1280, ROOT)])
def test_add_user_browser(users_server: str, profiles: ProfileStore, width: int, actor: int) -> None:
    from playwright.sync_api import expect

    directory = f"{users_server}/users"
    profile_url = f"{users_server}/profile?user=123"
    apply(profiles, find(profiles, 55), ProfileAction.BLOCK)
    with chromium_session() as browser, browser.new_page(viewport={"width": width, "height": 900}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_extra_http_headers({"x-test-user": str(ADMIN), "x-test-level": "admin"})
        page.goto(directory)
        add = page.get_by_role("button", name="Add user")
        expect(page.get_by_role("button", name="Robin")).to_be_visible()
        expect(add).to_have_count(0)
        search = page.get_by_role("searchbox")
        search.fill("Sparrow")
        page.set_extra_http_headers({"x-test-user": str(actor), "x-test-level": find(profiles, actor).level.name})
        page.reload()
        expect(add).to_be_visible()
        expect(search).to_have_value("")
        search.fill("Robin")
        add.click()
        dialog = page.get_by_role("dialog", name="Add user")
        user_id = dialog.get_by_label("Discord user ID")
        submit = dialog.get_by_role("button", name="Open draft")
        expect(user_id).to_be_focused()
        expect(submit).to_be_disabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if screenshots := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=Path(screenshots) / f"users-add-{width}.png")
        page.keyboard.press("Escape")
        expect(add).to_be_focused()
        add.click()
        user_id.fill(str(1 << 63))
        submit.click()
        expect(dialog.get_by_role("alert")).to_contain_text("valid positive snowflake")
        user_id.fill(str(PLAYER))
        submit.click()
        expect(dialog.get_by_role("alert")).to_contain_text("already listed")
        user_id.fill("55")
        submit.click()
        expect(dialog.get_by_role("alert")).to_contain_text("blocked")
        user_id.fill("123")
        submit.click()
        expect(page).to_have_url(profile_url)
        identity = page.get_by_role("region", name="Profile identity")
        expect(identity.get_by_text("New draft")).to_be_visible()
        expect(identity.locator("code")).to_have_text("123")
        expect(add).to_have_count(0)
        page.get_by_role("button", name="Discard changes").click()
        expect(page).to_have_url(directory)
        expect(search).to_have_value("Robin")
        assert 123 not in profiles.names()

        add.click()
        user_id.fill("123")
        dialog.get_by_label("Account display name (optional)").fill("Manual Finch")
        submit.click()
        expect(page).to_have_url(profile_url)
        expect(identity.get_by_text("Manual Finch", exact=True)).to_be_visible()
        assert 123 not in profiles.names()
        minecraft = page.get_by_role("textbox", name="Minecraft", exact=True)
        minecraft.fill("New builder")
        save = page.get_by_role("button", name="Save changes", exact=True)
        page.route("**/auth/signin?*", lambda route: route.fulfill(content_type="text/html", body="<h1>Sign in</h1>"))
        page.route("**/api/aliases/users/123", lambda route: route.fulfill(status=401, json={}), times=1)
        save.click()
        page.wait_for_url("**/auth/signin?*")
        assert parse_qs(urlsplit(page.url).query)["next_path"] == ["/profile?user=123"]
        page.goto(profile_url)
        expect(identity.get_by_text("New draft")).to_be_visible()
        expect(minecraft).to_have_value("New builder")
        save.click()
        expect(page.get_by_text("All changes saved", exact=True)).to_be_visible()
        assert find(profiles, 123).manual
        page.reload()
        expect(identity.get_by_text("Manual Finch", exact=True)).to_be_visible()
        expect(identity.get_by_text("Guest access")).to_be_visible()
        expect(identity.get_by_text("New draft")).to_have_count(0)
        expect(minecraft).to_have_value("New builder")
        assert not errors


@pytest.mark.skipif(not os.environ.get("YUKIBOT_ALIASES_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize("width", [360, 1280])
def test_users_browser(users_server: str, profiles: ProfileStore, width: int) -> None:
    from playwright.sync_api import expect

    base = users_server
    profiles.observe(GAME)
    profiles.request_link(REQUEST)
    robin = profiles.names()[PLAYER]
    robin.avatar_hash = "test-avatar"
    profiles.save_names([(PLAYER, robin)])
    with chromium_session() as browser:
        page = browser.new_page(viewport={"width": width, "height": 860}, extra_http_headers={"x-test-level": "root"})
        avatar = f"https://cdn.discordapp.com/avatars/{PLAYER}/test-avatar.png?size=128"
        page.context.route(avatar, lambda route: route.fulfill(
            content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
        ))
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base + "/users")
        access = page.get_by_role("combobox", name="Access", exact=True)
        access.focus()
        expect(access).to_have_css("outline-style", "solid")
        expect(access).to_have_css("outline-offset", "-2px")
        expect(page.get_by_role("combobox", name="Profiles", exact=True)).to_have_css("outline-style", "none")
        access.select_option(label="Guest")
        entries = page.locator("button.person")
        expect(entries).to_have_count(3)
        expect(entries.locator(".level")).to_have_text(["Guest"] * 3)
        unresolved = entries.filter(has_text="Unresolved")
        expect(unresolved.locator(".portrait svg")).to_be_visible()
        divider = entries.first.evaluate("node => getComputedStyle(node).borderBottomColor")
        entries.first.hover()
        expect(entries.first).to_have_css("border-bottom-color", divider)
        expect(entries.first).to_have_css("box-shadow", "none")
        page.get_by_role("button", name="Needs review · 1", exact=True).click()
        expect(page.locator("button.person")).to_have_count(1)
        search = page.get_by_role("searchbox")
        search.fill("Heron")
        sort = page.get_by_role("combobox", name="Sort by")
        sort.select_option(label="Last seen")
        access.select_option(label="User")
        page.reload()
        expect(search).to_have_value("Heron")
        expect(sort).to_have_value("Last seen")
        expect(access).to_have_value(str(Power_Level.user.value))
        expect(page.get_by_role("combobox", name="Profiles", exact=True)).to_have_value("Needs review")
        expect(page.get_by_role("button", name="Robin")).to_be_visible()
        search.fill("No matches")
        expect(page.get_by_text("No profiles match these filters.")).to_be_visible()
        page.get_by_role("button", name="Clear filters").click()
        page.reload()
        expect(search).to_have_value("")
        expect(sort).to_have_value("Last seen")
        expect(page.get_by_role("button", name="Heron")).to_be_visible()
        search.fill("Builder")
        page.get_by_role("button", name="Robin", exact=False).click()
        with page.expect_popup() as opened:
            page.get_by_role("link", name="Open Profile").click()
        with opened.value as profile:
            expect(profile).to_have_url(f"{base}/profile?user={PLAYER}")
            identity = profile.get_by_role("region", name="Profile identity")
            expect(identity.get_by_text("Robin", exact=True)).to_be_visible()
            expect(identity.locator("code")).to_have_text(str(PLAYER))
            expect(identity.get_by_text("User access", exact=True)).to_be_visible()
            expect(identity.locator("img")).to_have_attribute("src", avatar)
            expect(identity.get_by_role("combobox")).to_have_count(0)
            expect(profile.get_by_role("textbox", name="Minecraft", exact=True)).to_have_value("Builder")
            profile.set_extra_http_headers({"x-test-user": str(ADMIN), "x-test-level": "admin"})
            profile.reload()
            expect(identity.get_by_text("User access", exact=True)).to_be_visible()
            expect(identity.get_by_text("Read only", exact=True)).to_be_visible()
            expect(profile.get_by_role("textbox", name="Minecraft", exact=True)).to_be_disabled()
            if screenshots := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                profile.screenshot(path=Path(screenshots) / f"profile-readonly-{width}.png")
        preferences = page.get_by_role("combobox", name="Preferences")
        preferences.select_option(label="Date and time")
        expect(preferences).to_have_value("web_chat")
        page.get_by_role("button", name="Reset settings", exact=True).click()
        expect(page.get_by_text("Restore defaults for Date and time.", exact=True)).to_be_visible()
        page.get_by_role("button", name="Cancel", exact=True).click()
        note = page.get_by_role("textbox", name="Admin note")
        note.fill("Unfinished")
        review = page.get_by_role("button", name="Review link")
        expect(review).to_be_disabled()
        expect(page.get_by_role("button", name="Block", exact=True)).to_be_disabled()
        page.keyboard.press("Escape")
        expect(note).to_have_value("Unfinished")
        page.get_by_role("button", name="Discard changes").click()
        note.fill("Check the pending link.")
        page.get_by_role("button", name="Save note", exact=True).click()
        expect(page.get_by_role("button", name="Note saved")).to_be_disabled()
        assert find(profiles).note == "Check the pending link."
        page.route("**/history", lambda route: route.fulfill(status=503), times=1)
        page.get_by_text("History", exact=True).click()
        page.get_by_role("button", name="Retry history").click()
        expect(page.locator("dialog .event").first).to_be_visible()
        expect(page.get_by_role("alert")).to_have_count(0)
        review.click()
        expect(page.get_by_role("heading", name="Approve link?")).to_be_focused()
        page.get_by_role("button", name="Approve link").click()
        expect(page.get_by_text("Profiles merged.", exact=True)).to_be_visible()
        expect(page.get_by_role("dialog").get_by_text(STEAM.identifier)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Block", exact=True).click()
        checkboxes = page.get_by_role("checkbox")
        for box in checkboxes.all():
            box.uncheck()
        expect(page.get_by_role("button", name="Block", exact=True)).to_be_disabled()
        expect(page.get_by_role("alert")).to_contain_text("Select at least one ID")
        for box in checkboxes.all():
            box.check()
        page.get_by_role("checkbox", name="steam").uncheck()
        page.get_by_role("button", name="Block", exact=True).click()
        expect(page.get_by_role("button", name="Unblock")).to_be_visible()
        assert all(item.provider != "steam" for item in find(profiles).accounts)
        page.route("**/api/users", lambda route: route.fulfill(status=403, json={"detail": "Access revoked."}))
        page.get_by_role("button", name="Unblock").click()
        page.get_by_role("button", name="Unblock").click()
        expect(page.get_by_role("alert")).to_contain_text("Access revoked.")
        expect(page.get_by_role("dialog")).to_have_count(0)
        page.get_by_role("searchbox").clear()
        expect(page.locator("button.person")).to_have_count(0)
        assert not errors


def test_profile_editor_includes_new_discord_ids_without_a_restart(
    profiles: ProfileStore, aliases: AliasesFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from profile_models import LevelUpdate

    client, cache, _ = aliases
    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(authority_service, "check_link", profile_service.check_link)
    monkeypatch.setattr(profile_service, "Name_Cache", lambda: cache)
    apply(profiles, find(profiles, 99), ProfileAction.BLOCK)
    cache.reload_profiles()
    profiles.observe(Observation(source="login", discord_id=123))
    headers = {"x-test-level": "root"}
    with (
        patch.object(cache, "reload_profiles", side_effect=AssertionError("Unexpected directory reload")),
        patch.object(cache, "_rebuild_aliases", side_effect=AssertionError("Unexpected index rebuild")),
    ):
        assert "users" not in client.get("/api/aliases/config", headers=headers).json()
        assert client.get("/api/aliases/users/125", headers=headers).status_code == 404
        assert client.get("/api/aliases/users/123", headers=headers).json()["user_id"] == "123"
    profiles.change_levels(
        LevelUpdate(actor=ROOT, targets={124: Power_Level.visitor}, expected={124: Power_Level.guest})
    )
    profile = client.get("/api/aliases/users/124", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["user_id"] == "124"
    assert client.get("/api/aliases/users/99", headers=headers).status_code == 404
    assert client.get("/api/aliases/users/125", headers=headers).status_code == 404
    assert 125 not in profiles.names()


def test_profile_lookup_reconciles_only_the_requested_account(
    profiles: ProfileStore, aliases: AliasesFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, cache, _ = aliases
    monkeypatch.setattr(authority_service, "profile_store", profiles)
    cache.reload_profiles()
    untouched = cache.by_id[99]
    robin = profiles.names()[PLAYER]
    robin.account = "Wren"
    profiles.save_names([(PLAYER, robin)])
    headers = {"x-test-level": "root"}
    path = f"/api/aliases/users/{PLAYER}"
    with patch.object(profiles, "names", side_effect=AssertionError("Unexpected name snapshot")):
        assert client.get(path, headers=headers).json()["label"] == "Wren"
        assert "robin" not in cache.by_alias and cache.by_alias["wren"] == {PLAYER}
        apply(profiles, find(profiles), ProfileAction.BLOCK)
        assert client.get(path, headers=headers).status_code == 404
        assert PLAYER not in cache.by_id and "wren" not in cache.by_alias
        assert cache.by_id[99] is untouched


def test_profile_save_and_review_via_authority(
    profiles: ProfileStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _authority_server import AuthorityServer
    from checks.identity_helpers import make_name_cache
    from profile_models import AliasValues, ProfileConflictError, ProfileEdit

    cache = make_name_cache(tmp_path / "unused.json")
    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(authority_service, "check_link", profile_service.check_link)
    monkeypatch.setattr(profile_service, "Name_Cache", lambda: cache)
    cache.reload_profiles()
    before = AliasValues.from_names(cache.by_id[PLAYER], ["minecraft"])
    edit = ProfileEdit(
        actor=PLAYER,
        discord_id=PLAYER,
        expected_revision=before.revision(),
        values=before.model_copy(update={"display_name": "Blue", "steam_id": STEAM.identifier}),
    )
    profiles.observe(GAME)
    with pytest.raises(PermissionError):
        profile_service.edit_profile(edit.model_copy(update={"actor": ADMIN}))
    assert not find(profiles).requests
    with pytest.raises(ValueError, match="Link request sent"):
        AuthorityServer._profile_operation("edit", edit.model_dump_json().encode())
    assert find(profiles).label == "Robin"
    (request,) = find(profiles).requests
    apply(profiles, find(profiles), ProfileAction.APPROVE, SUDO, request_id=request.request_id)
    with pytest.raises(ProfileConflictError):
        profile_service.edit_profile(edit)
    updated = edit.model_copy(
        update={"expected_revision": AliasValues.from_names(profiles.names()[PLAYER], ["minecraft"]).revision()}
    )
    cache.reload_profiles()
    assert profile_service.edit_profile(updated)
    assert find(profiles).label == "Blue"
    assert profiles.history(HistoryQuery(actor=ADMIN, profile_id=find(profiles).profile_id))[0].actor == str(PLAYER)


def test_authority_directory_is_private_and_requires_an_active_admin(
    profiles: ProfileStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    from aiohttp import ClientSession

    import config
    from _authority_server import AuthorityServer
    from checks.identity_helpers import make_name_cache
    from profile_models import UserDirectory

    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(config, "DATA_AUTHORITY_SERVER_ENABLED", True)
    monkeypatch.setattr(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL)
    monkeypatch.setattr(
        config, "DATA_AUTHORITY_ENDPOINT", config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=80)
    )
    monkeypatch.setattr(
        config, "DATA_AUTHORITY_SERVER_BINDING", config.AuthorityServerBinding(host="127.0.0.1", port=0)
    )
    monkeypatch.setattr(config, "DATA_AUTHORITY_TOKEN", "profiles-test")
    cache = make_name_cache(tmp_path / "unused.json")
    cache.reload_profiles()
    apply(profiles, find(profiles), ProfileAction.NOTE, note="Admin eyes only")

    async def exercise() -> None:
        server = AuthorityServer(cache)
        try:
            assert await server.start() and server._runner
            port = server._runner.addresses[0][1]
            async with ClientSession(base_url=f"http://127.0.0.1:{port}") as http:
                endpoint = "/authority/profiles/directory"
                assert (await http.post(endpoint, json={"actor": ADMIN})).status == 401
                http.headers["Authorization"] = "Bearer profiles-test"
                assert (await http.post(endpoint, json={"actor": PLAYER})).status == 403
                response = await http.post(endpoint, json={"actor": ADMIN})
                assert response.status == 200
                directory = UserDirectory.model_validate((await response.json())["data"])
                assert any(item.note == "Admin eyes only" for item in directory.users)
                for key in ("names", "users", "user-settings"):
                    snapshot = await http.get("/authority/" + key)
                    assert snapshot.status == 200 and "Admin eyes only" not in await snapshot.text()
                profiles.observe(GAME)
                event = dict(kind="set_platform_id", user_id=PLAYER, platform="steam", platform_id=STEAM.identifier)
                with patch.object(authority_service, "check_link", profile_service.check_link):
                    response = await http.post("/authority/names/mutate", json={"event": event})
                    assert response.status == 200 and (await response.json())["pending_review"]
                assert len(find(profiles).requests) == 1
                assert cache.get_platform_id(PLAYER, "steam") is None
                apply(profiles, find(profiles, ADMIN), ProfileAction.DISABLE)
                assert (await http.post(endpoint, json={"actor": ADMIN})).status == 403
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_first_start_imports_version_two_without_rewriting_legacy_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import config
    from user_preferences import ModWebUserPlateAction
    from _authority import read_json_object

    monkeypatch.setattr(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL)
    for attr, name in (
        ("FILE_USERS", "users.json"),
        ("DISCORD_NAMES", "discord_names.json"),
        ("USER_SETTINGS", "user_settings.json"),
    ):
        monkeypatch.setattr(config, attr, tmp_path / name)
    for key in ("profile_store", "check_link", "update_levels", "access"):
        monkeypatch.setattr(authority_service, key, getattr(authority_service, key))
    write_json_object(config.FILE_USERS, {"root": [ROOT], "visitors": [PLAYER]})
    write_json_object(config.DISCORD_NAMES, {str(PLAYER): {"account": "Robin"}})
    original = {
        "version": 2,
        "users": {str(PLAYER): {"user_plate": {"visible_actions": ["aliases"], "icon_only": True}}},
    }
    write_json_object(config.USER_SETTINGS, original)
    profile_service.start()
    db = profile_service.store()
    assert db is not None
    (pin,) = parse_user_settings_payload(db.preferences())[PLAYER].user_plate.pins
    assert pin.icon_only and pin.action == ModWebUserPlateAction.ALIASES
    acl = Access_Control()
    acl.promote(ROOT, PLAYER)
    profile_service.start()
    assert Access_Control().level_of(PLAYER) == Power_Level.user
    assert read_json_object(config.USER_SETTINGS) == original
    assert read_json_object(tmp_path / ".yukibot/before-users-db/user_settings.json") == original


def test_discovery_uses_ids_and_ignores_inactive_profiles(profiles: ProfileStore) -> None:
    profiles.observe(GAME)
    player = find(profiles, None)
    profiles.observe(GAME.model_copy(update={"name": "Robin"}))
    assert find(profiles, None).label == find(profiles).label
    assert find(profiles, None).profile_id == player.profile_id
    assert find(profiles).last_game is None
    apply(profiles, find(profiles, None), ProfileAction.BLOCK)
    profiles.observe(GAME)
    assert find(profiles, None).state == "blocked"
    assert find(profiles, None).last_game is None
    with pytest.raises(ValueError, match="unavailable"):
        profiles.request_link(REQUEST)


@pytest.mark.parametrize("first, second", [("roots", "guests"), ("guests", "roots")])
def test_conflicting_roles_abort_import_in_either_order(tmp_path: Path, first: str, second: str) -> None:
    write_json_object(tmp_path / "users.json", {first: [PLAYER], second: [PLAYER]})
    with pytest.raises(ValueError, match="Invalid permissions"):
        migrate(tmp_path)


def test_permission_snapshot_revokes_live_and_persisted_sessions(
    profiles: ProfileStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from dataclasses import replace

    from fastapi import Request

    from checks.browser_server import PORTAL_AUTH
    from mod_web_auth import (
        _SESSION_COOKIE_NAME,
        ModWebAuthError,
        ModWebAuthService,
        ModWebSessionPersistence,
        ModWebUser,
        PendingOAuthState,
    )

    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(authority_service, "access", AccessSnapshot())
    acl = Access_Control()
    settings = replace(
        PORTAL_AUTH,
        session_cache_directory=tmp_path / "sessions",
        discord_client_id="1",
        discord_client_secret="test",
        bypass_enabled=False,
    )
    auth = ModWebAuthService(settings)
    user = ModWebUser(discord_id=PLAYER, username="robin", global_name=None, avatar_hash=None)

    def login() -> Request:
        session = auth._create_session(user)
        cookie = f"{_SESSION_COOKIE_NAME}={session.session_id}".encode()
        return Request({"type": "http", "path": "/auth/discord/callback", "headers": [(b"cookie", cookie)]})

    active, remembered = login(), login()
    assert auth.current_user(active) == user
    apply(profiles, find(profiles), ProfileAction.DISABLE)
    assert acl.reload() and auth.current_user(active) is None
    pending = PendingOAuthState("state", "/", ModWebSessionPersistence.BROWSER_SESSION, 1)
    with (
        patch.object(auth, "_consume_state", return_value=pending),
        patch.object(auth, "_exchange_code", return_value="test"),
        patch.object(auth, "_fetch_user", return_value=user),
        pytest.raises(ModWebAuthError, match="inactive"),
    ):
        asyncio.run(auth.callback_response(request=active, code="test", state="state"))
    apply(profiles, find(profiles), ProfileAction.ENABLE)
    assert acl.reload()
    restarted = ModWebAuthService(settings)
    assert restarted.current_user(remembered) is None
    fresh = login()
    assert restarted.current_user(fresh) == user
    apply(profiles, find(profiles), ProfileAction.DELETE)
    assert acl.reload()
    assert restarted.current_user(fresh) is None
    with pytest.raises(UserSettingsConflictError):
        profiles.save_preferences(PLAYER, ModWebUserSettings(pinned_drink_units=("AU",)), None)
    assert PLAYER not in profiles.names()


def test_alias_editor_respects_hierarchy_and_disabled_accounts(
    profiles: ProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cmd_alias import _check_alias_target

    monkeypatch.setattr(authority_service, "profile_store", profiles)
    monkeypatch.setattr(authority_service, "access", AccessSnapshot())
    apply(profiles, find(profiles, ADMIN), ProfileAction.LEVEL, level=Power_Level.sudo)
    acl = Access_Control()
    _check_alias_target(acl, SUDO, PLAYER)
    for uid in (ROOT, ADMIN):
        with pytest.raises(PermissionError):
            _check_alias_target(acl, SUDO, uid)
    apply(profiles, find(profiles, ADMIN), ProfileAction.DISABLE)
    assert acl.reload()
    assert not acl.can_manage_target(SUDO, ADMIN)
    with pytest.raises(PermissionError):
        _check_alias_target(acl, SUDO, ADMIN)


def test_rejected_name_changes_leave_both_indexes_intact(
    profiles: ProfileStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _authority import NameMutationKind
    from checks.identity_helpers import make_name_cache

    cache = make_name_cache(tmp_path / "unused.json")
    monkeypatch.setattr(authority_service, "profile_store", profiles)
    cache.reload_profiles()
    with pytest.raises(ValueError):
        cache.apply_mutation_event(
            dict(kind=NameMutationKind.SET_NAMES, user_id=PLAYER, account="Oops", guild_names=[])
        )
    assert cache.by_id[PLAYER].account == "Robin"
    assert cache.resolve_to_id("Robin") == PLAYER
    profiles.observe(GAME)
    with pytest.raises(ValueError, match="already linked"):
        cache.set_platform_id(PLAYER, "steam", STEAM.identifier)
    assert cache.resolve_platform_to_id("steam", STEAM.identifier) is None
    assert cache.by_id[PLAYER] == profiles.names()[PLAYER].model_copy(update={"names": {"Robin"}})


def test_activity_coalesces_repeated_events_and_expires_old_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from collections import OrderedDict

    clock = 10.0
    seen: list[Observation] = []
    monkeypatch.setattr(profile_service, "monotonic", lambda: clock)
    monkeypatch.setattr(profile_service, "observe", seen.append)
    monkeypatch.setattr(profile_service, "_recent", OrderedDict())
    monkeypatch.setattr(authority_service, "check_link", profile_service.check_link)
    monkeypatch.setattr(authority_service, "access", AccessSnapshot(denied=frozenset({99})))

    async def exercise() -> None:
        nonlocal clock
        for _ in range(3):
            profile_service.track_player(STEAM.provider, STEAM.identifier, "Heron")
            profile_service.track(Observation(source="discord", discord_id=PLAYER))
            profile_service.track(Observation(source="discord", discord_id=99))
        profile_service.track(Observation(source="login", discord_id=PLAYER))
        await asyncio.gather(*profile_service._tasks)
        assert sorted(event.source for event in seen) == ["discord", "game", "login"]
        clock += profile_service._OBSERVATION_INTERVAL
        profile_service.track(GAME)
        await asyncio.gather(*profile_service._tasks)
        assert list(profile_service._recent) == [STEAM]
        assert seen.count(GAME) == 2

    asyncio.run(exercise())


def test_profile_revision_is_independent_of_scope_order() -> None:
    from profile_models import AliasValues, UserNames

    names = UserNames(games={"minecraft": ("Builder", MC)})
    first = AliasValues.from_names(names, ["minecraft", "factorio"])
    second = AliasValues.from_names(names, ["factorio", "minecraft"])
    assert first.revision() == second.revision()


def test_admin_payload_rejects_ambiguous_or_oversized_values() -> None:
    for invalid_id in (True, "42", 42.0):
        with pytest.raises(ValueError):
            DirectoryQuery.model_validate({"actor": invalid_id})
        with pytest.raises(ValueError):
            Observation.model_validate({"source": "login", "discord_id": invalid_id})
    change = dict(action="reset", profile_id=1, revision=0)
    for invalid in (dict(profile_id=True), dict(profile_id=2**64), dict(revision=False), dict(note="wrong action")):
        with pytest.raises(ValueError):
            ProfileChange.model_validate(change | invalid)


def test_database_upgrade_preserves_profiles_and_event_cutoffs(profiles: ProfileStore, tmp_path: Path) -> None:
    original = find(profiles)
    apply(profiles, original, ProfileAction.DISABLE)
    with profiles.transaction(write=True) as db:
        db.execute("ALTER TABLE event_barriers DROP COLUMN session_generation")
        db.execute("PRAGMA user_version=1")
    upgraded = migrate(tmp_path)
    assert find(upgraded).profile_id == original.profile_id
    assert not upgraded.accepts_event(PLAYER, 0)
    apply(upgraded, find(upgraded), ProfileAction.ENABLE)
    apply(upgraded, find(upgraded), ProfileAction.DISABLE)
    assert upgraded.permissions()["session_generations"] == {str(PLAYER): 1}


def test_merge_preserves_both_notes_or_fails_before_making_changes(profiles: ProfileStore) -> None:
    from profile_models import ADMIN_NOTE_LIMIT

    profiles.observe(GAME)
    apply(profiles, find(profiles, None), ProfileAction.NOTE, note="Player note")
    apply(profiles, find(profiles), ProfileAction.NOTE, note="X" * ADMIN_NOTE_LIMIT)
    profiles.request_link(REQUEST)
    target = find(profiles)
    (request,) = target.requests
    with pytest.raises(ValueError, match="combined admin notes"):
        apply(profiles, target, ProfileAction.APPROVE, request_id=request.request_id)
    assert find(profiles) == target
    assert find(profiles, None).note == "Player note"
    apply(profiles, target, ProfileAction.NOTE, note="Discord note")
    apply(profiles, find(profiles), ProfileAction.APPROVE, request_id=request.request_id)
    assert find(profiles).note == "Discord note\nPlayer note"


def test_recreated_account_rejects_earlier_writes(profiles: ProfileStore) -> None:
    from profile_models import AliasValues, LevelUpdate, ProfileConflictError, ProfileEdit, UserNames
    from user_preferences import user_settings_revision

    original = find(profiles, 99)
    old_login = Observation(source="login", discord_id=99)
    names = UserNames()
    values = AliasValues.from_names(names, ["minecraft"])
    edit = ProfileEdit(actor=SUDO, discord_id=99, expected_revision=values.revision(), values=values)
    old_revision = user_settings_revision(99, DEFAULT_USER_SETTINGS)
    promoted = LevelUpdate(actor=ADMIN, targets={99: Power_Level.user}, expected={99: Power_Level.guest})
    apply(profiles, original, ProfileAction.DELETE)
    profiles.observe(old_login)
    assert 99 not in profiles.names()
    with pytest.raises(ProfileConflictError):
        profiles.save_names([(99, names)], edit)
    generation = AccessSnapshot.parse(profiles.permissions()).generation(99)
    profiles.observe(old_login.model_copy(update={"generation": generation}))
    assert find(profiles, 99).profile_id != original.profile_id
    assert not profiles.accepts_event(99, 2**63 - 1)
    assert profiles.accepts_event(99, 2**63 - 1, generation)
    with pytest.raises(ProfileConflictError):
        profiles.save_names([(99, names)], edit)
    with pytest.raises(ValueError, match="Permissions changed"):
        profiles.change_levels(promoted)
    with pytest.raises(UserSettingsConflictError):
        profiles.save_preferences(99, ModWebUserSettings(pinned_drink_units=("AU",)), old_revision)
    with pytest.raises(UserSettingsConflictError):
        profiles.save_preferences(99, ModWebUserSettings(pinned_drink_units=("AU",)), None)
    assert not profiles.save_preferences(99, DEFAULT_USER_SETTINGS, None, generation=generation)
    fresh_revision = user_settings_revision(99, DEFAULT_USER_SETTINGS, generation=generation)
    assert profiles.save_preferences(99, ModWebUserSettings(pinned_drink_units=("AU",)), fresh_revision)
    profiles.change_levels(promoted.model_copy(update={"generations": {99: generation}}))
    assert find(profiles, 99).level == Power_Level.user


def test_other_blocked_ids_cannot_be_claimed_until_released(profiles: ProfileStore) -> None:
    original = profiles.names()[PLAYER]
    original.platform_ids["other"] = "platform-2"
    profiles.save_names([(PLAYER, original)])
    apply(profiles, find(profiles), ProfileAction.BLOCK)
    for kind in ("platform", "game"):
        claimant = profiles.names()[99]
        if kind == "platform":
            claimant.platform_ids["other"] = "platform-2"
        else:
            claimant.games["other"] = (None, "saved-id")
        with pytest.raises(ValueError, match="unavailable"):
            profiles.save_names([(99, claimant)])
        assert not profiles.names()[99].platform_ids and not profiles.names()[99].games
    apply(profiles, find(profiles), ProfileAction.UNBLOCK)
    profiles.save_names([(99, original)])
    assert profiles.names()[99].platform_ids["other"] == "platform-2"


def test_remote_acl_uses_only_valid_snapshots(
    profiles: ProfileStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from requests import HTTPError

    import config
    from _authority import AuthorityResource

    client = Mock()
    monkeypatch.setattr(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE)
    monkeypatch.setattr(config, "DATA_AUTHORITY_CACHE_DIR", tmp_path / "remote")
    monkeypatch.setattr(authority_service, "access", AccessSnapshot())
    monkeypatch.setattr(authority_service, "check_link", profile_service.check_link)
    monkeypatch.setattr(authority_service, "authority_client", lambda: client)
    client.get_json.side_effect = TimeoutError("offline")
    acl = Access_Control()
    assert not acl.can(PLAYER, Power_Level.guest)
    client.get_json.side_effect = None
    client.get_json.return_value = {"data": profiles.permissions()}
    assert acl.reload() and acl.can(PLAYER, Power_Level.user)
    path = authority_service.authority_cache_path(AuthorityResource.USERS)
    old = path.read_bytes()
    apply(profiles, find(profiles), ProfileAction.BLOCK)
    client.get_json.return_value = {"data": profiles.permissions()}
    assert acl.reload() and not acl.can(PLAYER, Power_Level.guest)
    current = path.read_bytes()
    client.get_json.return_value = {"data": {"root": [PLAYER]}}
    assert not acl.reload()
    assert not acl.can(PLAYER, Power_Level.guest)
    assert path.read_bytes() == current
    client.get_json.side_effect = TimeoutError("offline")
    assert not Access_Control().can(PLAYER, Power_Level.guest)
    path.write_bytes(old)

    client.get_json.side_effect = HTTPError("Forbidden")
    assert not Access_Control().can(PLAYER, Power_Level.guest)
    client.get_json.side_effect = TimeoutError("offline")
    assert not acl.reload()
    assert not acl.can(PLAYER, Power_Level.guest)


def test_real_acl_ignores_development_levels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import config

    monkeypatch.setattr(config, "INDEV", False)
    path = tmp_path / "users.json"
    write_json_object(path, {})
    acl = Access_Control(path)
    uid = Access_Control.dev_bypass_user_id(Power_Level.root)
    assert acl.level_of(uid) == Power_Level.guest
    assert not acl.can(uid, Power_Level.admin)


@pytest.mark.parametrize("level", [False, True, "10", 5.0])
def test_invalid_permission_types_are_rejected(level: object) -> None:
    with pytest.raises(ValueError, match="permission level"):
        ProfileChange.model_validate(dict(action="level", level=level, profile_id=1, revision=0))
