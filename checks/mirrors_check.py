"""Mirrors browser API permissions, lifecycle and bounded upload regressions."""

from __future__ import annotations

import asyncio
import io
import os
import threading
import zipfile
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from _security import Power_Level
from mirror_models import (
    GitMirrorSource,
    MirrorArchiveLimits,
    MirrorError,
    MirrorProject,
    MirrorSyncState,
)
from mirror_service import MirrorService
from mod_web_auth import ModWebUser
from web_api.browser import (
    BrowserBodyLimitMiddleware,
    BrowserIdentity,
    MAX_BROWSER_JSON_BYTES,
)
from web_api.mirrors_models import MirrorUploadFields
from web_api.mirrors_routes import create_mirrors_router
from web_api.transfer_routes import create_transfer_router
from web_dash.service import ModWebService
from starlette.types import Message, Scope

REVISION = "a" * 40
SOURCE = {
    "host": "github",
    "repository": "example/project",
    "tracking_mode": "branch",
    "ref": "main",
}
PAYLOAD = {
    "project_id": "example",
    "display_name": "Example",
    "publish_root": "",
    "source": SOURCE,
}
USER = {"x-test-level": "user"}
ADMIN = {"x-test-level": "admin"}


def archive_bytes(files: dict[str, str] | None = None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in (
            files if files is not None else {"startup.lua": "print('hello')"}
        ).items():
            archive.writestr(name, content)
    return output.getvalue()


type MirrorsFixture = tuple[TestClient, ModWebService, MirrorService]


@pytest.fixture
def mirrors(tmp_path: Path) -> Iterator[MirrorsFixture]:
    service = ModWebService()
    store = MirrorService(
        tmp_path / "mirrors", archive_limits=MirrorArchiveLimits(archive_bytes=2048)
    )
    level = ContextVar("mirror_test_level", default=Power_Level.user)

    def viewer(request: Request, *, required_level: Power_Level) -> ModWebUser:
        raw = request.headers.get("x-test-level")
        if raw is None:
            raise HTTPException(401, "Sign in required.")
        current = Power_Level[raw]
        if current < required_level:
            raise HTTPException(403, "Insufficient permissions.")
        level.set(current)
        return ModWebUser(
            int(request.headers.get("x-test-user", "42")), "Finch", None, None
        )

    assets = tmp_path / "frontend"
    assets.mkdir()
    (assets / "index.html").write_text('<html><div id="app"></div></html>')
    application = FastAPI()
    application.add_middleware(BrowserBodyLimitMiddleware)
    application.include_router(create_transfer_router(service._backend.transfers, service.authorize_utility))
    application.include_router(create_mirrors_router(service, frontend_root=assets))
    with (
        patch.object(service, "_mirrors", store),
        patch.object(service, "_require_http_user", side_effect=viewer),
        patch.object(
            service,
            "_user_has_level",
            side_effect=lambda user, required: level.get() >= required,
        ),
        patch.object(
            service,
            "browser_identity_for",
            side_effect=lambda user: BrowserIdentity(
                user_id=str(user.discord_id),
                display_name=user.display_name,
                is_admin=level.get() >= Power_Level.admin,
            ),
        ),
        patch.object(
            store._git_client,
            "fetch_json",
            side_effect=lambda url: (
                {"name": "Example", "default_branch": "main"}
                if url.endswith("/repos/example/project")
                else {"sha": REVISION}
            ),
        ),
        patch.object(
            store._git_client,
            "fetch_json_list",
            side_effect=lambda url: (
                ({"name": "develop"}, {"name": "main"})
                if "/branches?" in url
                else ({"sha": REVISION, "commit": {"message": "Initial"}},)
            ),
        ),
        patch.object(
            store._git_client,
            "download_bytes",
            return_value=archive_bytes({"project/startup.lua": "print('hello')"}),
        ),
        TestClient(application) as client,
    ):
        yield client, service, store


def create(mirrors: MirrorsFixture) -> None:
    client, _, _ = mirrors
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200, response.text
    assert response.json()["error"] is None


def stored_project(store: MirrorService, project_id: str = "example") -> MirrorProject:
    project = store.get_project(project_id)
    assert project is not None
    return project


def test_page_is_standalone_and_access_is_checked(mirrors: MirrorsFixture) -> None:
    client, service, _ = mirrors
    signed_out = client.get("/mod-web/mirrors?example=1", follow_redirects=False)
    assert signed_out.status_code == 303
    assert (
        "next_path=%2Fmod-web%2Fmirrors%3Fexample%3D1" in signed_out.headers["location"]
    )
    assert (
        client.get("/mod-web/mirrors", headers={"x-test-level": "visitor"}).status_code
        == 403
    )
    response = client.get("/mod-web/mirrors", headers=USER)
    assert response.status_code == 200 and 'id="app"' in response.text
    assert "nicegui" not in response.text and "socket.io" not in response.text
    assert response.headers["cache-control"] == "no-store"
    with patch.object(service, "_mirrors", None):
        assert client.get("/api/mirrors/config", headers=USER).status_code == 404


def test_owner_visibility_and_admin_access(mirrors: MirrorsFixture) -> None:
    client, _, _ = mirrors
    create(mirrors)
    owner = client.get("/api/mirrors/config", headers=USER).json()
    assert owner["archive_max_bytes"] == 2048
    assert owner["projects"][0]["owner_user_id"] == "42"
    other = {**USER, "x-test-user": "7"}
    assert client.get("/api/mirrors/config", headers=other).json()["projects"] == []
    for method, path, payload in (
        ("POST", "/actions", {"action": "sync"}),
        ("POST", "/actions", {"action": "pin"}),
        ("POST", "/actions", {"action": "disable"}),
        ("POST", "/actions", {"action": "enable"}),
        ("PUT", "/branch", {"branch": "develop"}),
        ("GET", "/branches", None),
        ("GET", "/setup", None),
    ):
        response = client.request(
            method, f"/api/mirrors/projects/example{path}", json=payload, headers=other
        )
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"
    assert (
        len(
            client.get(
                "/api/mirrors/config", headers={**ADMIN, "x-test-user": "7"}
            ).json()["projects"]
        )
        == 1
    )
    assert (
        client.post(
            "/api/mirrors/projects/example/actions",
            json={"action": "pin"},
            headers={**ADMIN, "x-test-user": "7"},
        ).status_code
        == 200
    )


def test_inspection_references_and_branch_picker_use_provider_default(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    inspected = client.post(
        "/api/mirrors/inspect",
        json={"repository_url": "https://github.com/example/project"},
        headers=USER,
    )
    assert inspected.status_code == 200
    assert inspected.json()["inspection"]["default_branch"] == "main"
    assert [option["ref"] for option in inspected.json()["options"]] == [
        "develop",
        "main",
    ]
    commits = client.post(
        "/api/mirrors/references",
        json={
            "host": "github",
            "repository": "example/project",
            "tracking_mode": "pinned_commit",
        },
        headers=USER,
    )
    assert commits.status_code == 200 and commits.json()[0]["ref"] == REVISION
    create(mirrors)
    client.post(
        "/api/mirrors/projects/example/actions", json={"action": "pin"}, headers=USER
    )
    branches = client.get("/api/mirrors/projects/example/branches", headers=USER).json()
    assert branches["inspection"]["source"]["ref"] == "main"
    tracked = client.put(
        "/api/mirrors/projects/example/branch", json={"branch": "develop"}, headers=USER
    )
    assert tracked.status_code == 200
    assert tracked.json()["project"]["source"]["ref"] == "develop"
    assert tracked.json()["project"]["next_check_at"] is not None
    with patch.object(
        store._git_client,
        "resolve_revision",
        side_effect=MirrorError("Branch no longer exists."),
    ):
        rejected = client.put(
            "/api/mirrors/projects/example/branch",
            json={"branch": "deleted"},
            headers=USER,
        )
    assert rejected.status_code == 422
    source = stored_project(store).source
    assert isinstance(source, GitMirrorSource) and source.ref == "develop"


def test_failed_first_sync_returns_saved_project_and_retry(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    with patch.object(
        store._git_client,
        "download_archive",
        side_effect=MirrorError("Provider unavailable."),
    ):
        failed = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert failed.status_code == 200
    assert failed.json()["project"]["sync_state"] == "failed"
    assert failed.json()["error"] == "Provider unavailable."
    assert (
        client.post("/api/mirrors/git", json=PAYLOAD, headers=USER).status_code == 409
    )
    retried = client.post(
        "/api/mirrors/projects/example/actions", json={"action": "sync"}, headers=USER
    )
    assert retried.status_code == 200
    assert (
        retried.json()["error"] is None
        and retried.json()["project"]["snapshot_available"]
    )
    with patch.object(
        store._git_client,
        "download_archive",
        side_effect=MirrorError("Provider unavailable."),
    ):
        failed_again = client.post(
            "/api/mirrors/projects/example/actions",
            json={"action": "sync"},
            headers=USER,
        )
    assert failed_again.json()["project"]["snapshot_available"]


def test_setup_and_disabled_actions(mirrors: MirrorsFixture) -> None:
    client, _, _ = mirrors
    create(mirrors)
    setup = client.get("/api/mirrors/projects/example/setup", headers=USER).json()
    assert setup["has_startup"]
    assert setup["automatic_command"].endswith("--enable-startup")
    assert "--enable-startup" not in setup["manual_command"]
    assert "/example/startup.lua" in setup["startup_snippet"]
    assert (
        client.post(
            "/api/mirrors/projects/example/actions",
            json={"action": "disable"},
            headers=USER,
        ).json()["project"]["snapshot_available"]
        is False
    )
    for action in ("sync", "pin", "disable"):
        assert (
            client.post(
                "/api/mirrors/projects/example/actions",
                json={"action": action},
                headers=USER,
            ).status_code
            == 409
        )
    assert (
        client.get("/api/mirrors/projects/example/setup", headers=USER).status_code
        == 404
    )


@pytest.mark.parametrize("source_kind", ["branch", "pinned_commit", "upload"])
@pytest.mark.parametrize("headers", [USER, {**ADMIN, "x-test-user": "7"}])
def test_enable_restores_saved_snapshot_and_tracking(
    mirrors: MirrorsFixture,
    source_kind: Literal["branch", "pinned_commit", "upload"],
    headers: dict[str, str],
) -> None:
    client, _, store = mirrors
    if source_kind == "upload":
        response = client.post(
            "/api/mirrors/upload",
            params={
                "project_id": "example",
                "display_name": "Example",
                "filename": "release.zip",
            },
            content=archive_bytes(),
            headers={**USER, "content-type": "application/zip"},
        )
    else:
        response = client.post(
            "/api/mirrors/git",
            json={
                **PAYLOAD,
                "source": {
                    **SOURCE,
                    "tracking_mode": source_kind,
                    "ref": "main" if source_kind == "branch" else REVISION,
                },
            },
            headers=USER,
        )
    assert response.status_code == 200 and response.json()["error"] is None
    previous = store.get_project("example")
    assert previous is not None
    path = "/api/mirrors/projects/example/actions"
    assert (
        client.post(path, json={"action": "disable"}, headers=USER).status_code == 200
    )
    assert store.manifest_path("example") is None
    assert store.file_path(project_id="example", relative_path="startup.lua") is None
    assert (
        client.post(
            path, json={"action": "enable"}, headers={**USER, "x-test-user": "7"}
        ).status_code
        == 403
    )
    with store._refresh_lock("example"):
        assert (
            client.post(path, json={"action": "enable"}, headers=headers).status_code
            == 409
        )
    now = datetime(2026, 12, 17, tzinfo=UTC)
    with (
        patch("mirror_service._utc_now_datetime", return_value=now),
        patch.object(
            store._git_client,
            "resolve_revision",
            side_effect=AssertionError("Unexpected Git lookup"),
        ),
        patch.object(
            store._git_client,
            "download_archive",
            side_effect=AssertionError("Unexpected download"),
        ),
    ):
        enabled = client.post(path, json={"action": "enable"}, headers=headers)
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["error"] is None
        assert enabled.json()["project"]["snapshot_available"]
        assert (enabled.json()["project"]["next_check_at"] is not None) == (
            source_kind == "branch"
        )
    current = store.get_project("example")
    assert current is not None and current.sync_state is MirrorSyncState.PUBLISHED
    assert current.source == previous.source
    assert current.publish_root == previous.publish_root
    assert current.published_revision == previous.published_revision
    assert current.published_at == previous.published_at
    assert (current.next_check_at is not None) == (source_kind == "branch")
    assert current.is_auto_sync_eligible == (source_kind == "branch")
    assert current.last_checked_at is None
    if current.next_check_at is not None:
        assert (
            now
            < datetime.fromisoformat(current.next_check_at)
            <= now + timedelta(days=1)
        )
    assert store.manifest_path("example") is not None
    assert (
        store.file_path(project_id="example", relative_path="startup.lua") is not None
    )
    assert (
        client.get("/api/mirrors/projects/example/setup", headers=USER).status_code
        == 200
    )
    assert MirrorService(store._storage_root).get_project("example") == current
    assert (
        client.post(path, json={"action": "enable"}, headers=headers).status_code == 409
    )


def test_enable_without_a_snapshot_allows_publication_retry(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    with patch.object(
        store._git_client,
        "download_archive",
        side_effect=MirrorError("Provider unavailable."),
    ):
        response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200 and response.json()["error"] is not None
    path = "/api/mirrors/projects/example/actions"
    assert (
        client.post(path, json={"action": "disable"}, headers=USER).status_code == 200
    )
    enabled = client.post(path, json={"action": "enable"}, headers=USER)
    assert enabled.status_code == 200
    assert enabled.json()["project"]["sync_state"] == "unpublished"
    assert not enabled.json()["project"]["snapshot_available"]
    assert store.manifest_path("example") is None
    synced = client.post(path, json={"action": "sync"}, headers=USER)
    assert synced.status_code == 200 and synced.json()["error"] is None
    assert synced.json()["project"]["snapshot_available"]


def test_overlapping_mutations_fail_without_waiting(mirrors: MirrorsFixture) -> None:
    client, _, store = mirrors
    create(mirrors)
    with store._refresh_lock("example"):
        for action in ("sync", "pin", "disable", "enable"):
            response = client.post(
                "/api/mirrors/projects/example/actions",
                json={"action": action},
                headers=USER,
            )
            assert response.status_code == 409
    assert stored_project(store).sync_state is MirrorSyncState.PUBLISHED


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-test-level": "visitor"}, {**USER, "origin": "https://evil.example"}],
)
def test_mutations_require_access_and_same_origin(
    mirrors: MirrorsFixture, headers: dict[str, str]
) -> None:
    client, _, _ = mirrors
    assert client.post(
        "/api/mirrors/git", json=PAYLOAD, headers=headers
    ).status_code in {401, 403}
    assert client.post(
        "/api/mirrors/projects/example/actions",
        json={"action": "enable"},
        headers=headers,
    ).status_code in {401, 403}

    assert client.post(
        "/api/mirrors/upload",
        params={
            "project_id": "example",
            "display_name": "Example",
            "filename": "example.zip",
        },
        content=archive_bytes(),
        headers={**headers, "content-type": "application/zip"},
    ).status_code in {401, 403}


@pytest.mark.parametrize(
    "headers", [[], [(b"x-test-level", b"user"), (b"origin", b"https://evil.example")]]
)
def test_upload_rejects_unauthorised_requests_before_receiving_bytes(
    mirrors: MirrorsFixture,
    headers: list[tuple[bytes, bytes]],
) -> None:
    client, _, _ = mirrors
    assert isinstance(client.app, FastAPI)
    app = client.app

    async def run() -> None:
        scope: Scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/mirrors/upload",
            "headers": headers,
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
        }
        responses: list[Message] = []

        async def receive() -> Message:
            raise AssertionError("Unauthorised upload body was consumed.")

        async def send(message: Message) -> None:
            responses.append(message)

        await app(scope, receive, send)
        assert responses[0]["status"] in {401, 403}

    asyncio.run(run())


def test_invalid_domain_values_are_validation_errors(mirrors: MirrorsFixture) -> None:
    client, _, _ = mirrors
    for changes in (
        {"project_id": "../bad"},
        {"display_name": " "},
        {"publish_root": "../bad"},
        {"source": {**SOURCE, "ref": "../bad"}},
        {"source": {**SOURCE, "host": "evil"}},
        {"extra": True},
    ):
        response = client.post(
            "/api/mirrors/git", json={**PAYLOAD, **changes}, headers=USER
        )
        assert response.status_code == 422, response.text
        assert response.headers["cache-control"] == "no-store"
    assert (
        client.post(
            "/api/mirrors/projects/missing/actions",
            json={"action": "sync"},
            headers=USER,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/mirrors/inspect",
            json={"repository_url": "http://127.0.0.1/private"},
            headers=USER,
        ).status_code
        == 422
    )


def test_json_is_bounded_before_validation(mirrors: MirrorsFixture) -> None:
    client, _, _ = mirrors
    response = client.post(
        "/api/mirrors/inspect",
        content=iter([b" " * MAX_BROWSER_JSON_BYTES, b"x"]),
        headers={**USER, "content-type": "application/json"},
    )
    assert response.status_code == 413


def test_zip_upload_preserves_name_and_publishes_selected_root(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    response = client.post(
        "/api/mirrors/upload",
        params={
            "project_id": "zip",
            "display_name": "ZIP mirror",
            "filename": "release.zip",
            "publish_root": "release",
        },
        content=archive_bytes(
            {"release/startup.lua": "hello", "readme.txt": "ignored"}
        ),
        headers={**USER, "content-type": "application/zip"},
    )
    assert response.status_code == 200, response.text
    project = response.json()["project"]
    assert project["source"]["original_filename"] == "release.zip"
    startup = store.file_path(project_id="zip", relative_path="startup.lua")
    assert startup is not None and startup.read_text() == "hello"
    assert store.file_path(project_id="zip", relative_path="readme.txt") is None


def test_failed_zip_publication_preserves_the_project_and_reports_transfer_failure(
    mirrors: MirrorsFixture,
) -> None:
    client, service, store = mirrors
    with patch.object(store, "refresh_project", side_effect=MirrorError("Could not publish.")):
        response = client.post(
            "/api/mirrors/upload",
            params={"project_id": "zip", "display_name": "ZIP mirror", "filename": "release.zip"},
            content=archive_bytes(),
            headers={**USER, "content-type": "application/zip"},
        )
    assert response.status_code == 200 and response.json()["error"] == "Could not publish."
    assert store.get_project("zip") is not None
    item, = service._backend.transfers.snapshot(42).items
    assert item.phase == "failed" and item.retry_path is None
    assert item.failure and "Publication failed" in item.failure


@pytest.mark.parametrize("chunked", [False, True])
def test_zip_upload_limits_are_enforced_during_receive(
    mirrors: MirrorsFixture, chunked: bool
) -> None:
    client, _, store = mirrors
    body = b"x" * (store.archive_limits.archive_bytes + 1)
    response = client.post(
        "/api/mirrors/upload",
        params={
            "project_id": "zip",
            "display_name": "ZIP mirror",
            "filename": "release.zip",
        },
        content=iter([body[:1024], body[1024:]]) if chunked else body,
        headers={**USER, "content-type": "application/zip"},
    )
    assert response.status_code == 413
    assert store.get_project("zip") is None


def test_invalid_upload_metadata_does_not_leave_source_files(
    mirrors: MirrorsFixture, tmp_path: Path
) -> None:
    client, _, store = mirrors
    fields = {"project_id": "zip", "display_name": " ", "filename": "release.zip"}
    assert (
        client.post(
            "/api/mirrors/upload",
            params=fields,
            content=archive_bytes(),
            headers={**USER, "content-type": "application/zip"},
        ).status_code
        == 422
    )
    path = tmp_path / "source.zip"
    path.write_bytes(archive_bytes())
    with pytest.raises(MirrorError):
        store.create_upload_project(
            project_id="invalid", display_name=" ", owner_user_id=42, archive_path=path
        )
    assert not (store._uploads_root / "invalid.zip").exists()
    assert store.get_project("invalid") is None


def test_failed_catalogue_write_does_not_reserve_a_git_id(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    with patch.object(
        store, "_save_projects_locked", side_effect=OSError("Storage unavailable.")
    ):
        with pytest.raises(OSError, match="Storage unavailable"):
            client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert store.get_project("example") is None
    create(mirrors)


def test_cancelled_publication_retains_temp_file_until_worker_finishes(
    mirrors: MirrorsFixture,
) -> None:
    _, service, store = mirrors
    started = threading.Event()
    release = threading.Event()
    saved_path: list[Path] = []
    original = store.create_upload_project

    def publish(
        *,
        project_id: str,
        display_name: str,
        owner_user_id: int,
        archive_path: Path,
        publish_root: str = "",
        original_filename: str | None = None,
    ) -> MirrorProject:
        saved_path.append(archive_path)
        started.set()
        assert release.wait(5)
        assert archive_path.is_file()
        return original(
            project_id=project_id,
            display_name=display_name,
            owner_user_id=owner_user_id,
            archive_path=archive_path,
            publish_root=publish_root,
            original_filename=original_filename,
        )

    async def run() -> None:
        body = archive_bytes()
        delivered = False

        async def receive() -> Message:
            nonlocal delivered
            assert not delivered
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/mirrors/upload",
                "headers": [
                    (b"x-test-level", b"user"),
                    (b"content-type", b"application/zip"),
                ],
            },
            receive=receive,
        )
        task = asyncio.create_task(
            service.upload_mirror(
                request,
                MirrorUploadFields(
                    project_id="zip", display_name="ZIP", filename="release.zip"
                ),
            )
        )
        try:
            for _ in range(1000):
                if started.is_set():
                    break
                await asyncio.sleep(0.001)
            assert started.is_set()
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done() and saved_path[0].is_file()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not saved_path[0].exists()
        assert stored_project(store, "zip").sync_state is MirrorSyncState.PUBLISHED

    with patch.object(store, "create_upload_project", side_effect=publish):
        asyncio.run(run())


@pytest.mark.parametrize("action", ["sync", "pin", "disable", "enable"])
def test_failed_existing_project_write_preserves_committed_state(
    mirrors: MirrorsFixture,
    action: str,
) -> None:
    client, _, store = mirrors
    create(mirrors)
    if action == "enable":
        store.disable_project(
            project_id="example", actor_user_id=42, can_manage_all=False
        )
    previous = store.get_project("example")
    assert previous is not None
    with patch.object(
        store, "_save_projects_locked", side_effect=OSError("Storage unavailable.")
    ):
        with pytest.raises(OSError, match="Storage unavailable"):
            client.post(
                "/api/mirrors/projects/example/actions",
                json={"action": action},
                headers=USER,
            )
    assert store.get_project("example") == previous
    assert (
        store.manifest_path("example") is not None
    ) == previous.is_snapshot_available
    assert MirrorService(store._storage_root).get_project("example") == previous


@pytest.mark.parametrize("persistent", [False, True])
def test_failed_publication_commit_keeps_previous_snapshot_and_allows_retry(
    mirrors: MirrorsFixture,
    persistent: bool,
) -> None:
    _, _, store = mirrors
    create(mirrors)
    previous = store.get_project("example")
    assert previous is not None
    save = store._save_projects_locked
    writes = 0

    def fail_commit() -> None:
        nonlocal writes
        writes += 1
        if writes == 2 or (persistent and writes > 2):
            raise OSError("Storage unavailable.")
        save()

    with (
        patch.object(store, "_save_projects_locked", side_effect=fail_commit),
        patch.object(store._git_client, "resolve_revision", return_value="b" * 40),
    ):
        with pytest.raises((MirrorError, OSError)):
            store.refresh_project(
                project_id="example", actor_user_id=42, can_manage_all=False
            )
    current = store.get_project("example")
    assert current is not None and current.sync_state is not MirrorSyncState.PUBLISHING
    assert current.published_revision == previous.published_revision
    assert store.manifest_path("example") is not None
    assert (
        store.refresh_project(
            project_id="example", actor_user_id=42, can_manage_all=False
        ).sync_state
        is MirrorSyncState.PUBLISHED
    )


@pytest.mark.parametrize(
    "name",
    [
        "C:/escaped.lua",
        "C:escaped.lua",
        "CON.lua",
        "folder/file:stream",
        "folder/trailing.",
        "/root.lua",
        "../escape.lua",
        "folder/../escape.lua",
    ],
)
def test_mirror_archives_reject_nonportable_and_escaping_paths(
    mirrors: MirrorsFixture, tmp_path: Path, name: str
) -> None:
    _, _, store = mirrors
    archive = tmp_path / "source.zip"
    archive.write_bytes(archive_bytes({name: "unsafe"}))
    project = store.create_upload_project(
        project_id="unsafe",
        display_name="Unsafe",
        owner_user_id=42,
        archive_path=archive,
    )
    with pytest.raises(MirrorError):
        store.refresh_project(
            project_id=project.project_id, actor_user_id=42, can_manage_all=False
        )
    assert store.manifest_path(project.project_id) is None


def test_percent_encoded_file_names_are_served_literally(
    mirrors: MirrorsFixture, tmp_path: Path
) -> None:
    _, _, store = mirrors
    names = {
        "release%20notes.lua": "space escape",
        "folder%2fpart/main.lua": "slash escape",
        "%2e%2e/startup.lua": "literal dots",
    }
    archive = tmp_path / "source.zip"
    archive.write_bytes(archive_bytes(names))
    store.create_upload_project(
        project_id="literal",
        display_name="Literal",
        owner_user_id=42,
        archive_path=archive,
    )
    store.refresh_project(project_id="literal", actor_user_id=42, can_manage_all=False)
    for name, content in names.items():
        path = store.file_path(project_id="literal", relative_path=name)
        assert path is not None, name
        assert path.read_text() == content


def test_failed_publication_does_not_prune_the_committed_snapshot(
    mirrors: MirrorsFixture,
) -> None:
    _, _, store = mirrors
    create(mirrors)
    root = store._snapshots._snapshot_revisions_root("example")

    def sync(revision: str) -> MirrorProject:
        with patch.object(store._git_client, "resolve_revision", return_value=revision):
            return store.refresh_project(
                project_id="example", actor_user_id=42, can_manage_all=False
            )

    for revision in ("b" * 40, "c" * 40, "d" * 40):
        sync(revision)
    for index, letter in enumerate("abcd", start=1):
        os.utime(root / (letter * 40), (index, index))
    sync(REVISION)
    saved = store._save_projects_locked

    def fail_new_revision() -> None:
        project = store.get_project("example")
        assert project is not None
        if project.published_revision == "e" * 40:
            raise OSError("Could not commit publication.")
        saved()

    with patch.object(store, "_save_projects_locked", side_effect=fail_new_revision):
        with pytest.raises(MirrorError, match="Could not commit publication"):
            sync("e" * 40)
    assert (
        store.file_path(
            project_id="example", relative_path="startup.lua", revision=REVISION
        )
        is not None
    )
    assert not (root / ("e" * 40)).exists()
    sync("f" * 40)
    assert (
        len(tuple(root.iterdir())) == store.archive_limits.retained_snapshot_revisions
    )
    assert (root / REVISION).is_dir()


def test_snapshot_cleanup_failure_keeps_successful_publication(
    mirrors: MirrorsFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, store = mirrors
    with patch.object(
        store._snapshots, "prune_revisions", side_effect=OSError("Cleanup unavailable.")
    ):
        response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200 and response.json()["error"] is None
    assert stored_project(store).sync_state is MirrorSyncState.PUBLISHED
    assert store.manifest_path("example") is not None
    assert "Could not prune retained mirror snapshots" in caplog.text


@pytest.mark.parametrize(
    "names",
    [
        {"Lib/one.lua": "one", "lib/two.lua": "two"},
        {"folder": "file", "folder/startup.lua": "file conflict"},
        {"/".join(["deep"] * 65) + "/startup.lua": "too deep"},
    ],
)
def test_mirror_archive_layout_rejects_conflicts_and_excessive_depth(
    mirrors: MirrorsFixture,
    tmp_path: Path,
    names: dict[str, str],
) -> None:
    _, _, store = mirrors
    path = tmp_path / "source.zip"
    path.write_bytes(archive_bytes(names))
    store.create_upload_project(
        project_id="layout", display_name="Layout", owner_user_id=42, archive_path=path
    )
    with pytest.raises(MirrorError):
        store.refresh_project(
            project_id="layout", actor_user_id=42, can_manage_all=False
        )
    assert store.manifest_path("layout") is None


def test_failed_schedule_write_rolls_back_all_project_changes(
    mirrors: MirrorsFixture,
) -> None:
    client, _, store = mirrors
    for project_id in ("first", "second"):
        response = client.post(
            "/api/mirrors/git", json={**PAYLOAD, "project_id": project_id}, headers=USER
        )
        assert response.status_code == 200
        store.pin_current_revision(
            project_id=project_id, actor_user_id=42, can_manage_all=False
        )
        store.track_branch(
            project_id=project_id, actor_user_id=42, can_manage_all=False, branch="main"
        )
        project = store.get_project(project_id)
        assert project is not None
        store._replace_project(replace(project, next_check_at=None))
    previous = store.list_projects(actor_user_id=42, can_manage_all=False)
    with patch.object(
        store, "_save_projects_locked", side_effect=OSError("Storage unavailable.")
    ):
        with pytest.raises(OSError, match="Storage unavailable"):
            store.sync_next_due_git_project()
    assert store.list_projects(actor_user_id=42, can_manage_all=False) == previous
    store.sync_next_due_git_project()
    assert all(
        project.next_check_at is not None
        for project in store.list_projects(actor_user_id=42, can_manage_all=False)
    )
