"""Installer browser API permissions, secret handling and Portal orchestration."""

import asyncio

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from _security import Power_Level
from apps._install_types import AppInstallInput
from mod_web_auth import ModWebUser
from node_api.app_install_models import (
    NodeAppInstallBranch,
    NodeAppInstallCatalog,
    NodeAppInstallField,
    NodeAppInstallInputKind,
    NodeAppInstallPreflight,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallState,
    NodeAppInstallStatus,
)
from node_api.operation_service import NodeOperationView
from node_api.operations import (
    NodeOperationKind,
    NodeOperationRecord,
    NodeOperationState,
)
from web_api.app_installer_routes import create_app_installer_router
from web_api.browser import (
    BrowserBodyLimitMiddleware,
    BrowserIdentity,
    MAX_BROWSER_JSON_BYTES,
)
from web_dash.service import ModWebService
from web_dash.node_transport import NodeHttpError
from web_dash.types import ModWebNodeLink


RECIPE = NodeAppInstallRecipe(
    scope="gmod",
    label="Garry's Mod",
    default_port=27015,
    default_branch_id="public",
    branches=(NodeAppInstallBranch(branch_id="public", label="Stable"),),
    fields=(
        NodeAppInstallField(
            key=AppInstallInput.GAME_SERVER_LOGIN_TOKEN,
            label="GSLT",
            kind=NodeAppInstallInputKind.PASSWORD,
            required=True,
        ),
    ),
)
STATUS = NodeAppInstallStatus(
    job_id="job-1",
    node="erin",
    scope="gmod",
    state=NodeAppInstallState.INSTALLING,
    summary="Downloading",
)
PAYLOAD = {
    "scope": "gmod",
    "instance_key": "alpha",
    "friendly_name": "GMod Alpha",
    "subfolder": "gmod-alpha",
    "branch_id": "public",
    "inputs": {"steam_game_server_login_token": "write-only-secret"},
}


type InstallerFixture = tuple[TestClient, ModWebService]


@pytest.fixture
def installer(tmp_path: Path) -> Iterator[InstallerFixture]:
    service = ModWebService()
    node = ModWebNodeLink(
        node_name="erin",
        label="Erin",
        url="/erin",
        api_base_url="https://erin.example/api/node",
        api_url="/erin/apps",
        is_current=False,
    )
    portal = replace(node, node_name="portal", label="Portal")

    def viewer(request: Request, *, required_level: Power_Level) -> ModWebUser:
        level = request.headers.get("x-test-level")
        if level is None:
            raise HTTPException(401, "Sign in required.")
        if Power_Level[level] < required_level:
            raise HTTPException(403, "Insufficient permissions.")
        return ModWebUser(42, "Finch", None, None)

    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text('<html><div id="app"></div></html>')
    app = FastAPI()
    app.add_middleware(BrowserBodyLimitMiddleware)
    app.include_router(create_app_installer_router(service, frontend_root=assets))
    with (
        patch.object(service, "_require_http_user", side_effect=viewer),
        patch.object(
            service,
            "browser_identity_for",
            return_value=BrowserIdentity(
                user_id="42", display_name="Finch", is_admin=True
            ),
        ),
        patch.object(service, "_node_bot_avatar_uri", return_value="/avatar.svg"),
        patch.object(service, "_node_role_color_hex", return_value=None),
        patch.object(service, "_node_links", return_value=(portal, node)),
        patch.object(
            service,
            "_node_is_portal",
            side_effect=lambda candidate: candidate.node_name == "portal",
        ),
        patch.object(
            service,
            "_app_install_catalog",
            new=AsyncMock(
                return_value=NodeAppInstallCatalog(node="erin", recipes=(RECIPE,))
            ),
        ),
        patch.object(
            service, "_app_install_recipe", new=AsyncMock(return_value=RECIPE)
        ),
        TestClient(app) as client,
    ):
        yield client, service


@pytest.mark.parametrize("path", ["/app-installer", "/mod-web/app-installer"])
def test_installer_is_standalone_and_requires_sudo(
    installer: InstallerFixture, path: str
) -> None:
    client, _ = installer
    assert client.get(path, follow_redirects=False).status_code == 303
    assert client.get(path, headers={"x-test-level": "admin"}).status_code == 403
    response = client.get(path, headers={"x-test-level": "sudo"})
    assert response.status_code == 200
    assert 'id="app"' in response.text
    assert "_nicegui" not in response.text and "socket.io" not in response.text
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "level,code", [(None, 401), ("visitor", 403), ("admin", 403), ("sudo", 200)]
)
@pytest.mark.parametrize(
    "path", ["config", "availability", "nodes/erin/catalog", "nodes/erin/apps/gmod"]
)
def test_reads_recheck_permissions(
    installer: InstallerFixture, level: str | None, code: int, path: str
) -> None:
    client, _ = installer
    response = client.get(
        f"/api/app-installer/{path}", headers={"x-test-level": level} if level else {}
    )
    assert response.status_code == code
    assert response.headers["cache-control"] == "no-store"


def test_configuration_excludes_portal_and_private_lease_tokens(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    service._portal_app_install_coordinator.acquire_start(
        owner_token="private-token", node_name="erin"
    )
    response = client.get("/api/app-installer/config", headers={"x-test-level": "sudo"})
    assert response.json()["nodes"] == [
        {
            "node_name": "erin",
            "label": "Erin",
            "avatar_uri": "/avatar.svg",
            "color_hex": None,
        }
    ]
    assert response.json()["availability"]["blocked"]
    assert "private-token" not in response.text
    for node_name in ("portal", "unknown"):
        assert (
            client.get(
                f"/api/app-installer/nodes/{node_name}/catalog",
                headers={"x-test-level": "sudo"},
            ).status_code
            == 404
        )


@pytest.mark.parametrize("suffix", ["preflight", "jobs", "jobs/job-1/cancel"])
def test_writes_reject_cross_origin_and_lower_permissions(
    installer: InstallerFixture, suffix: str
) -> None:
    client, service = installer
    with patch.object(service, "_start_app_install", new=AsyncMock()) as start:
        response = client.post(
            f"/api/app-installer/nodes/erin/{suffix}",
            json=PAYLOAD,
            headers={"x-test-level": "sudo", "Origin": "https://elsewhere.example"},
        )
        assert response.status_code == 403
        for level, code in ((None, 401), ("admin", 403)):
            response = client.post(
                f"/api/app-installer/nodes/erin/{suffix}",
                json=PAYLOAD,
                headers={"x-test-level": level} if level else {},
            )
            assert response.status_code == code
        start.assert_not_awaited()


def test_preflight_never_forwards_secrets(installer: InstallerFixture) -> None:
    client, service = installer
    preflight = AsyncMock(
        return_value=NodeAppInstallPreflight(node="erin", scope="gmod", message="Ready")
    )
    with patch.object(service, "_preflight_app_install", new=preflight):
        response = client.post(
            "/api/app-installer/nodes/erin/preflight",
            json=PAYLOAD,
            headers={"x-test-level": "sudo"},
        )
    assert response.status_code == 200
    assert preflight.await_args.kwargs["request"].inputs == {
        AppInstallInput.GAME_SERVER_LOGIN_TOKEN: "preflight-secret"
    }
    assert "write-only-secret" not in response.text


@pytest.mark.parametrize(
    "changes",
    [
        {"port": True},
        {"port": "write-only-secret"},
        {"inputs": ["write-only-secret"]},
        {"inputs": {"unknown": "write-only-secret"}},
        {"inputs": {"admin_password": {"secret": "write-only-secret"}}},
    ],
)
def test_invalid_payloads_do_not_echo_secrets(
    installer: InstallerFixture, changes: dict[str, object]
) -> None:
    client, _ = installer
    response = client.post(
        "/api/app-installer/nodes/erin/jobs",
        json={**PAYLOAD, **changes},
        headers={"x-test-level": "sudo"},
    )
    assert response.status_code == 422
    assert "write-only-secret" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_start_uses_portal_lease_and_blocks_a_second_request(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    start_node = AsyncMock(return_value=STATUS)
    with (
        patch.object(service, "_recover_portal_app_install_lease", new=AsyncMock()),
        patch.object(service, "_start_node_app_install", new=start_node),
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/jobs",
            json=PAYLOAD,
            headers={"x-test-level": "sudo"},
        )
        assert response.status_code == 200
        assert response.json()["running"]
        assert response.json()["status"]["job_id"] == "job-1"
        assert "write-only-secret" not in response.text
        assert (
            start_node.await_args.kwargs["request"].inputs[
                AppInstallInput.GAME_SERVER_LOGIN_TOKEN
            ]
            == "write-only-secret"
        )
        assert (
            client.post(
                "/api/app-installer/nodes/erin/jobs",
                json=PAYLOAD,
                headers={"x-test-level": "sudo"},
            ).status_code
            == 409
        )
        assert start_node.await_count == 1


@pytest.mark.parametrize(
    "error,code",
    [
        (RuntimeError("Rejected write-only-secret"), 409),
        (HTTPException(400, "Rejected write-only-secret"), 400),
        (
            NodeHttpError(
                url="https://erin.example/api/node",
                status_code=502,
                detail="Rejected write-only-secret",
            ),
            502,
        ),
    ],
)
def test_node_errors_redact_submitted_values(
    installer: InstallerFixture, error: Exception, code: int
) -> None:
    client, service = installer
    with patch.object(
        service,
        "_start_app_install",
        new=AsyncMock(side_effect=error),
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/jobs",
            json=PAYLOAD,
            headers={"x-test-level": "sudo"},
        )
    assert response.status_code == code
    assert "write-only-secret" not in response.text
    assert "[REDACTED]" in response.text


def test_status_and_cancel_use_existing_operation_broker(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    status = replace(STATUS, state=NodeAppInstallState.READY, app_name="gmod-alpha")
    with (
        patch.object(
            service, "_app_install_status", new=AsyncMock(return_value=status)
        ) as read,
        patch.object(
            service, "_cancel_app_install", new=AsyncMock(return_value=status)
        ) as cancel,
    ):
        for level, code in ((None, 401), ("admin", 403)):
            assert (
                client.get(
                    "/api/app-installer/nodes/erin/jobs/job-1",
                    headers={"x-test-level": level} if level else {},
                ).status_code
                == code
            )
        assert read.await_count == 0
        for method, suffix in ((client.get, ""), (client.post, "/cancel")):
            response = method(
                f"/api/app-installer/nodes/erin/jobs/job-1{suffix}",
                headers={"x-test-level": "sudo"},
            )
            assert response.status_code == 200
            assert not response.json()["running"]
            assert response.json()["app_url"] == "/mod-web/nodes/erin/mods/gmod-alpha"
        read.assert_awaited_once()
        cancel.assert_awaited_once()


def test_wrong_node_responses_fail_closed(installer: InstallerFixture) -> None:
    client, service = installer
    with patch.object(
        service,
        "_app_install_catalog",
        new=AsyncMock(return_value=NodeAppInstallCatalog(node="other", recipes=())),
    ):
        assert (
            client.get(
                "/api/app-installer/nodes/erin/catalog",
                headers={"x-test-level": "sudo"},
            ).status_code
            == 409
        )
    with patch.object(
        service,
        "_preflight_app_install",
        new=AsyncMock(
            return_value=NodeAppInstallPreflight(
                node="other", scope="gmod", message="Ready"
            )
        ),
    ):
        assert (
            client.post(
                "/api/app-installer/nodes/erin/preflight",
                json=PAYLOAD,
                headers={"x-test-level": "sudo"},
            ).status_code
            == 400
        )


def test_installer_body_limit(installer: InstallerFixture) -> None:
    client, _ = installer
    response = client.post(
        "/api/app-installer/nodes/erin/jobs",
        content=b" " * (MAX_BROWSER_JSON_BYTES + 1),
        headers={"x-test-level": "sudo", "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_page_authorization_does_not_build_a_configuration(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    with patch.object(
        service,
        "installer_configuration",
        side_effect=AssertionError("Unexpected configuration build"),
    ):
        assert (
            client.get("/app-installer", headers={"x-test-level": "sudo"}).status_code
            == 200
        )


@pytest.mark.parametrize(
    "operation_id,kind,code",
    [
        ("job-1", NodeOperationKind.APP_INSTALL, 200),
        ("other-job", NodeOperationKind.APP_INSTALL, 400),
        ("job-1", NodeOperationKind.MOD_METADATA_APPLY, 400),
    ],
)
def test_operation_identity_is_checked_before_releasing_a_lease(
    installer: InstallerFixture, operation_id: str, kind: NodeOperationKind, code: int
) -> None:
    client, service = installer
    coordinator = service._portal_app_install_coordinator
    coordinator.acquire_start(owner_token="owner", node_name="erin")
    coordinator.associate_operation(
        owner_token="owner", node_name="erin", operation_id="job-1"
    )
    view = NodeOperationView(
        record=NodeOperationRecord(
            operation_id=operation_id,
            kind=kind,
            node_name="erin",
            subject="gmod",
            state=NodeOperationState.SUCCEEDED,
            summary="Installed",
            requested_by_user_id=42,
            created_at_unix_ms=1,
            finished_at_unix_ms=2,
        ),
        kind_label="Install",
        cancellable=False,
    )
    with patch.object(
        service, "_remote_json_async", new=AsyncMock(return_value=view.to_mapping())
    ):
        response = client.get(
            "/api/app-installer/nodes/erin/jobs/job-1", headers={"x-test-level": "sudo"}
        )
    assert response.status_code == code
    assert (coordinator.current() is None) == (code == 200)


def test_recipe_defaults_have_the_canonical_branch_identity() -> None:
    recipe = replace(RECIPE, default_branch_id="PUBLIC")
    assert recipe.default_branch_id == "public"
    assert (
        NodeAppInstallRecipe.from_mapping(
            {**recipe.to_mapping(), "default_branch_id": "PUBLIC"}
        ).default_branch_id
        == "public"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"branches": ()},
        {"default_branch_id": "missing"},
        {
            "branches": (
                RECIPE.branches[0],
                replace(RECIPE.branches[0], branch_id="PUBLIC"),
            )
        },
        {"fields": (RECIPE.fields[0], RECIPE.fields[0])},
    ],
)
def test_recipe_rejects_ambiguous_or_unavailable_choices(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        replace(RECIPE, **changes)


@pytest.mark.parametrize("preflight", (False, True))
def test_remote_install_requests_keep_the_legacy_node_wire_format(installer: InstallerFixture, preflight: bool) -> None:
    _, service = installer
    reply = NodeAppInstallPreflight(node="erin", scope="gmod", message="Ready").to_mapping() if preflight else STATUS.to_mapping()
    remote = AsyncMock(return_value=reply)
    request = NodeAppInstallRequest.model_validate(PAYLOAD)
    user = ModWebUser(42, "Finch", None, None)
    method = service._preflight_app_install if preflight else service._start_node_app_install
    with patch.object(service, "_remote_json_async", new=remote):
        asyncio.run(method(node=service._installer_node("erin"), request=request, user=user))
    payload = remote.await_args.kwargs["json_payload"]
    assert payload["steam_branch_id"] == "public"
    assert "branch_id" not in payload
    assert "public_listing" not in payload
    assert NodeAppInstallRequest.model_validate(payload).branch_id == "public"
