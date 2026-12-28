"""Saved Factorio credential discovery, authorisation and server-side copying."""

import asyncio
import json
import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import config
from _security import Power_Level
from apps._install_types import AppInstallInput, FactorioCredentialKind
from apps.factorio.installation import (
    FactorioInstallCredentials,
    read_factorio_install_credentials,
)
from checks.installer_helpers import STATUS, InstallerFixture, InstallerRouteAuth
from checks.installer_helpers import installer as installer
from node_api.app_install_models import (
    NodeAppInstallPreflight,
    NodeAppInstallRequest,
    NodeFactorioCredentialSources,
)
from node_api.app_installer import NodeAppInstallerService
from node_api.app_installer_routes import register_app_installer_routes

TOKEN = AppInstallInput.FACTORIO_TOKEN
PASSWORD = AppInstallInput.FACTORIO_PASSWORD
SOURCE = {"node_name": "erin", "app_name": "factorio_alpha", "kind": TOKEN.value}
PAYLOAD = {
    "scope": "factorio",
    "instance_key": "beta",
    "friendly_name": "Factory",
    "subfolder": "factorio-beta",
    "branch_id": "stable",
    "public_listing": True,
    "factorio_credential_source": SOURCE,
}
METADATA = {
    "node": "erin",
    "sources": [
        {
            "app_name": "factorio_alpha",
            "label": "Factory Alpha",
            "username": "factory",
            "credential_kinds": [TOKEN.value, PASSWORD.value],
        }
    ],
}
HEADERS = {"x-test-level": "sudo"}


def _awaited_kwargs(mock: AsyncMock) -> Mapping[str, object]:
    call = mock.await_args
    assert call is not None, "Expected an awaited call."
    return call.kwargs


def _install_request(mock: AsyncMock) -> NodeAppInstallRequest:
    request = _awaited_kwargs(mock)["request"]
    assert isinstance(request, NodeAppInstallRequest)
    return request


def _settings(directory: Path, **values: object) -> Path:
    path = directory / "data" / "server-settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "username": " factory ",
                "token": " secret-token ",
                "password": " secret password ",
                **values,
            }
        )
    )
    return path


def test_saved_credentials_preserve_passwords_and_do_not_require_public_visibility(
    tmp_path: Path,
) -> None:
    path = _settings(tmp_path, visibility={"public": False})
    token, password = read_factorio_install_credentials(path)
    assert token.username == password.username == "factory"
    assert token.kind == TOKEN and token.secret == "secret-token"
    assert password.kind == PASSWORD and password.secret == " secret password "
    assert token.secret not in repr(token) and password.secret not in repr(password)
    path.write_text(json.dumps({"username": "factory", "password": "   "}))
    assert read_factorio_install_credentials(path)[0].secret == "   "


@pytest.mark.parametrize("values", [{"username": ""}, {"token": "", "password": ""}])
def test_saved_credentials_require_username_and_a_secret(
    tmp_path: Path, values: dict[str, object]
) -> None:
    assert read_factorio_install_credentials(_settings(tmp_path, **values)) == ()


@pytest.mark.parametrize("field", ["username", "token", "password"])
def test_invalid_saved_credential_fields_fail_without_echoing_values(
    tmp_path: Path, field: str
) -> None:
    with pytest.raises(ValueError, match="must be text") as error:
        read_factorio_install_credentials(
            _settings(tmp_path, **{field: ["secret-value"]})
        )
    assert "secret-value" not in str(error.value)


def test_node_discovery_is_secret_free_and_copy_rereads_settings(
    tmp_path: Path,
) -> None:
    path = _settings(tmp_path)
    source = SimpleNamespace(
        name="factorio_alpha",
        scope="factorio",
        friendly="Alpha",
        directory=tmp_path,
        config_file_read_level_for_root=Mock(return_value=Power_Level.root),
    )
    broken = SimpleNamespace(
        name="factorio_broken",
        scope="factorio",
        friendly="Broken",
        directory=tmp_path / "missing",
        config_file_read_level_for_root=Mock(return_value=Power_Level.root),
    )
    manager = Mock(
        apps={
            source.name: source,
            broken.name: broken,
            "other": SimpleNamespace(scope="gmod"),
        }
    )
    manager.get.return_value = source
    acl = Mock(perm_check=AsyncMock(), can=Mock(return_value=True))
    service = NodeAppInstallerService(
        node_name=lambda: "erin",
        invalidate_state_caches=Mock(),
        require_manager=lambda: manager,
        require_acl=lambda: acl,
    )
    result = asyncio.run(service.factorio_credential_sources(actor_user_id=42))
    metadata = result.model_dump_json()
    assert "secret-token" not in metadata and "secret password" not in metadata
    assert result.sources[0].username == "factory"
    assert result.sources[0].credential_kinds == (TOKEN, PASSWORD)
    assert result.sources[1].unavailable_reason
    first = asyncio.run(
        service.factorio_credentials(actor_user_id=42, app_name=source.name, kind=TOKEN)
    )
    _settings(tmp_path, token="changed-token")
    second = asyncio.run(
        service.factorio_credentials(actor_user_id=42, app_name=source.name, kind=TOKEN)
    )
    assert first.secret == "secret-token" and second.secret == "changed-token"
    path.unlink()
    with pytest.raises(ValueError, match="could not be read"):
        asyncio.run(
            service.factorio_credentials(
                actor_user_id=42, app_name=source.name, kind=TOKEN
            )
        )
    _settings(tmp_path, token="")
    with pytest.raises(ValueError, match="no longer available"):
        asyncio.run(
            service.factorio_credentials(
                actor_user_id=42, app_name=source.name, kind=TOKEN
            )
        )
    source.scope = "gmod"
    with pytest.raises(ValueError, match="must be a Factorio"):
        asyncio.run(
            service.factorio_credentials(
                actor_user_id=42, app_name=source.name, kind=PASSWORD
            )
        )
    acl.perm_check.assert_awaited_with(42, Power_Level.sudo)


@pytest.mark.parametrize("copy", [False, True])
def test_node_requires_sudo_before_reading_credentials(copy: bool) -> None:
    manager = Mock()
    acl = Mock(perm_check=AsyncMock(side_effect=PermissionError("Denied")))
    service = NodeAppInstallerService(
        node_name=lambda: "erin",
        invalidate_state_caches=Mock(),
        require_manager=manager,
        require_acl=lambda: acl,
    )
    with pytest.raises(PermissionError):
        asyncio.run(
            service.factorio_credentials(
                actor_user_id=42, app_name="factorio_alpha", kind=TOKEN
            )
            if copy
            else service.factorio_credential_sources(actor_user_id=42)
        )
    manager.assert_not_called()


@pytest.mark.parametrize("level,code", [(None, 401), ("admin", 403), ("sudo", 200)])
def test_browser_discovery_requires_sudo_and_returns_metadata_only(
    installer: InstallerFixture, level: str | None, code: int
) -> None:
    client, service = installer
    with patch.object(
        service, "_remote_json_async", new=AsyncMock(return_value=METADATA)
    ) as remote:
        response = client.get(
            "/api/app-installer/factorio-credential-sources",
            headers={"x-test-level": level} if level else {},
        )
    assert (
        response.status_code == code and response.headers["cache-control"] == "no-store"
    )
    if code == 200:
        assert response.json()[0]["sources"][0]["username"] == "factory"
        assert "secret" not in response.text
        assert _awaited_kwargs(remote)["app_name"] is None
    else:
        remote.assert_not_awaited()


def test_discovery_keeps_other_nodes_available_when_one_is_offline(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    erin = service._installer_node("erin")
    nova = replace(erin, node_name="nova", label="Nova")

    async def remote(**kwargs: object) -> Mapping[str, object]:
        if kwargs["node"] == nova:
            raise ConnectionError("Offline")
        return METADATA

    with (
        patch.object(service, "_node_links", return_value=(erin, nova)),
        patch.object(service, "_remote_json_async", side_effect=remote),
    ):
        response = client.get(
            "/api/app-installer/factorio-credential-sources", headers=HEADERS
        )
    assert response.status_code == 200
    first, second = response.json()
    assert first["sources"] and not first["unavailable_reason"]
    assert second["unavailable_reason"] and second["sources"] == []


def test_preflight_checks_metadata_without_exporting_secrets(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    preflight = AsyncMock(
        return_value=NodeAppInstallPreflight(
            node="erin", scope="factorio", message="Ready"
        )
    )
    with (
        patch.object(
            service, "_remote_json_async", new=AsyncMock(return_value=METADATA)
        ) as remote,
        patch.object(service, "_preflight_app_install", new=preflight),
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/preflight", headers=HEADERS, json=PAYLOAD
        )
    assert response.status_code == 200
    resolved = _install_request(preflight)
    assert resolved.inputs == {
        AppInstallInput.FACTORIO_USERNAME: "factory",
        TOKEN: "preflight-secret",
    }
    assert "factorio_credential_source" not in resolved.model_dump()
    remote.assert_awaited_once()
    path = _awaited_kwargs(remote)["path"]
    assert isinstance(path, str) and path.endswith("credential-sources")


@pytest.mark.parametrize(
    "kind,secret", [(TOKEN, "copied-token"), (PASSWORD, " copied password ")]
)
@pytest.mark.parametrize("local", [False, True])
def test_install_copies_current_credentials_without_sending_them_to_browser(
    installer: InstallerFixture, kind: FactorioCredentialKind, secret: str, local: bool
) -> None:
    client, service = installer
    node = replace(service._installer_node("erin"), is_current=local)
    start = AsyncMock(return_value=replace(STATUS, scope="factorio"))
    inputs = {AppInstallInput.FACTORIO_USERNAME: "factory", kind: secret}
    source_api = Mock(
        factorio_credentials=AsyncMock(
            return_value=FactorioInstallCredentials("factory", kind, secret)
        )
    )
    with (
        patch.object(service, "_node_links", return_value=(node,)),
        patch.object(
            type(service),
            "_node_api",
            new_callable=PropertyMock,
            return_value=SimpleNamespace(app_installer=source_api),
        ),
        patch.object(
            service, "_remote_json_async", new=AsyncMock(return_value=inputs)
        ) as remote,
        patch.object(service, "_start_app_install", new=start),
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/jobs",
            headers=HEADERS,
            json={
                **PAYLOAD,
                "factorio_credential_source": {**SOURCE, "kind": kind.value},
            },
        )
    assert response.status_code == 200 and secret.strip() not in response.text
    resolved = _install_request(start)
    assert resolved.inputs == inputs and secret not in repr(resolved)
    assert "factorio_credential_source" not in resolved.model_dump()
    if local:
        remote.assert_not_awaited()
        source_api.factorio_credentials.assert_awaited_once_with(
            actor_user_id=42, app_name="factorio_alpha", kind=kind
        )
    else:
        kwargs = _awaited_kwargs(remote)
        assert kwargs["app_name"] == "factorio_alpha"
        assert kwargs["method"] == "POST"


def test_copy_across_nodes_and_redact_destination_errors(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    erin = service._installer_node("erin")
    nova = replace(erin, node_name="nova", label="Nova")
    secret = " copied password "
    with (
        patch.object(service, "_node_links", return_value=(erin, nova)),
        patch.object(
            service,
            "_remote_json_async",
            new=AsyncMock(
                return_value={"factorio_username": "factory", PASSWORD.value: secret}
            ),
        ) as remote,
        patch.object(
            service,
            "_start_app_install",
            new=AsyncMock(
                side_effect=ValueError(f"Rejected {secret} and {secret.strip()}")
            ),
        ) as start,
    ):
        response = client.post(
            "/api/app-installer/nodes/nova/jobs",
            headers=HEADERS,
            json={
                **PAYLOAD,
                "factorio_credential_source": {**SOURCE, "kind": PASSWORD.value},
            },
        )
    assert response.status_code == 400 and "copied password" not in response.text
    assert "[REDACTED]" in response.text
    assert _awaited_kwargs(remote)["node"] == erin
    assert _awaited_kwargs(start)["node"] == nova


@pytest.mark.parametrize(
    "inputs",
    [
        {"factorio_username": "factory"},
        {"factorio_username": "factory", PASSWORD.value: "wrong-secret"},
        {"factorio_username": "factory", TOKEN.value: ["invalid-secret"]},
    ],
)
def test_invalid_source_payload_does_not_leak_secrets_or_start_install(
    installer: InstallerFixture, inputs: dict[str, object]
) -> None:
    client, service = installer
    with (
        patch.object(service, "_remote_json_async", new=AsyncMock(return_value=inputs)),
        patch.object(service, "_start_app_install", new=AsyncMock()) as start,
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/jobs", headers=HEADERS, json=PAYLOAD
        )
    assert response.status_code == 400 and "secret" not in response.text
    start.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"public_listing": False},
        {"scope": "gmod"},
        {"inputs": {TOKEN.value: "manual-secret"}},
        {"factorio_credential_source": {**SOURCE, "kind": "admin_password"}},
    ],
)
def test_ambiguous_or_invalid_browser_requests_are_rejected(
    installer: InstallerFixture, changes: dict[str, object]
) -> None:
    client, _ = installer
    response = client.post(
        "/api/app-installer/nodes/erin/jobs",
        headers=HEADERS,
        json={**PAYLOAD, **changes},
    )
    assert response.status_code == 422 and "manual-secret" not in response.text


def test_removed_source_is_reported_by_preflight(installer: InstallerFixture) -> None:
    client, service = installer
    with (
        patch.object(
            service,
            "_remote_json_async",
            new=AsyncMock(return_value={"node": "erin", "sources": []}),
        ),
        patch.object(service, "_preflight_app_install", new=AsyncMock()) as preflight,
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/preflight", headers=HEADERS, json=PAYLOAD
        )
    assert response.status_code == 400 and "no longer available" in response.text
    preflight.assert_not_awaited()


def test_node_export_requires_source_app_scope_and_actor_and_is_not_cached() -> None:
    app = FastAPI()
    auth = InstallerRouteAuth()
    credentials = FactorioInstallCredentials("factory", PASSWORD, " password ")
    service = Mock(
        factorio_credentials=AsyncMock(return_value=credentials),
        factorio_credential_sources=AsyncMock(
            return_value=NodeFactorioCredentialSources.model_validate(METADATA)
        ),
    )
    register_app_installer_routes(
        app,
        auth=auth,
        installer=service,
        api_prefix="/api",
        http_exception=lambda code, detail: HTTPException(code, detail),
        traffic_log=logging.getLogger(__name__),
    )
    with TestClient(app) as client:
        response = client.post(
            f"/api/app-installer/factorio/credentials/factorio_alpha?kind={PASSWORD.value}"
        )
        metadata = client.get("/api/app-installer/factorio/credential-sources")
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    assert response.json() == {
        "factorio_username": "factory",
        PASSWORD.value: " password ",
    }
    assert metadata.status_code == 200 and " password " not in metadata.text
    service.factorio_credentials.assert_awaited_once_with(
        actor_user_id=42, app_name="factorio_alpha", kind=PASSWORD
    )
    assert auth.access_requests[0][0] == "factorio_alpha"


@pytest.mark.parametrize("preflight", [False, True])
def test_source_validation_errors_never_echo_remote_secrets(
    installer: InstallerFixture, preflight: bool
) -> None:
    from web_dash.node_transport import NodeHttpError

    client, service = installer
    if preflight:
        reply = {**METADATA, "secret": "remote-secret"}
        remote = AsyncMock(return_value=reply)
    else:
        remote = AsyncMock(
            side_effect=NodeHttpError(
                url="https://erin.example",
                status_code=409,
                detail="Rejected remote-secret",
            )
        )
    with (
        patch.object(service, "_remote_json_async", new=remote),
        patch.object(service, "_start_app_install", new=AsyncMock()) as start,
    ):
        endpoint = "preflight" if preflight else "jobs"
        response = client.post(
            f"/api/app-installer/nodes/erin/{endpoint}", headers=HEADERS, json=PAYLOAD
        )
    assert response.status_code in (400, 409) and "remote-secret" not in response.text
    start.assert_not_awaited()


@pytest.mark.parametrize(
    "sources",
    [
        [
            {
                "app_name": "factorio_alpha",
                "label": "Alpha",
                "credential_kinds": [TOKEN.value],
            }
        ],
        [
            {
                "app_name": "factorio_alpha",
                "label": "Alpha",
                "username": "factory",
                "credential_kinds": [TOKEN.value, TOKEN.value],
            }
        ],
        METADATA["sources"] * 2,
    ],
)
def test_inconsistent_source_metadata_fails_explicitly(sources: list[object]) -> None:
    with pytest.raises(ValueError):
        NodeFactorioCredentialSources.model_validate(
            {"node": "erin", "sources": sources}
        )


@pytest.mark.parametrize(
    ("actor_level", "read_level"),
    [
        (Power_Level.sudo, Power_Level.root),
        (Power_Level.root, Power_Level.root),
        (Power_Level.sudo, Power_Level.sudo),
    ],
)
@pytest.mark.parametrize("allow_sudo", (True, False))
def test_copy_respects_source_config_read_permissions_and_overrides(
    tmp_path: Path,
    actor_level: Power_Level,
    read_level: Power_Level,
    allow_sudo: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY", allow_sudo)
    _settings(tmp_path)
    source = SimpleNamespace(
        name="factorio_alpha",
        scope="factorio",
        friendly="Alpha",
        directory=tmp_path,
        config_file_read_level_for_root=Mock(return_value=read_level),
    )
    manager = Mock(apps={source.name: source}, get=Mock(return_value=source))

    async def check(_actor: int, required: Power_Level) -> None:
        if actor_level < required:
            raise PermissionError("Source settings read access denied.")

    acl = Mock(
        perm_check=AsyncMock(side_effect=check),
        can=Mock(side_effect=lambda _actor, required: actor_level >= required),
    )
    service = NodeAppInstallerService(
        node_name=lambda: "erin",
        invalidate_state_caches=Mock(),
        require_manager=lambda: manager,
        require_acl=lambda: acl,
    )
    with patch(
        "node_api.app_installer.read_factorio_install_credentials",
        wraps=read_factorio_install_credentials,
    ) as read:
        metadata = asyncio.run(
            service.factorio_credential_sources(actor_user_id=42)
        ).sources[0]
        if not allow_sudo and actor_level < read_level:
            assert metadata.username is None and metadata.credential_kinds == ()
            assert metadata.unavailable_reason is not None
            assert "read access" in metadata.unavailable_reason
            read.assert_not_called()
            with pytest.raises(PermissionError):
                asyncio.run(
                    service.factorio_credentials(
                        actor_user_id=42, app_name=source.name, kind=TOKEN
                    )
                )
            read.assert_not_called()
        else:
            assert metadata.username == "factory" and metadata.credential_kinds == (
                TOKEN,
                PASSWORD,
            )
            copied = asyncio.run(
                service.factorio_credentials(
                    actor_user_id=42, app_name=source.name, kind=TOKEN
                )
            )
            assert copied.secret == "secret-token"
        if allow_sudo:
            source.config_file_read_level_for_root.assert_not_called()
        else:
            source.config_file_read_level_for_root.assert_called_with("server")


@pytest.mark.parametrize("copy", [False, True])
def test_node_credential_permission_denial_returns_forbidden(copy: bool) -> None:
    app = FastAPI()
    service = Mock(
        factorio_credential_sources=AsyncMock(
            side_effect=PermissionError("Sudo access required.")
        ),
        factorio_credentials=AsyncMock(
            side_effect=PermissionError("Source settings access denied.")
        )
    )
    register_app_installer_routes(
        app,
        auth=InstallerRouteAuth(),
        installer=service,
        api_prefix="/api",
        http_exception=lambda code, detail: HTTPException(code, detail),
        traffic_log=logging.getLogger(__name__),
    )
    with TestClient(app) as client:
        response = (
            client.post(
                f"/api/app-installer/factorio/credentials/factorio_alpha?kind={TOKEN.value}"
            )
            if copy
            else client.get("/api/app-installer/factorio/credential-sources")
        )
    assert response.status_code == 403


def test_removed_node_credential_source_returns_not_found() -> None:
    app = FastAPI()
    manager = Mock(get=Mock(side_effect=ValueError("No such app")))
    acl = Mock(perm_check=AsyncMock())
    service = NodeAppInstallerService(
        node_name=lambda: "erin",
        invalidate_state_caches=Mock(),
        require_manager=lambda: manager,
        require_acl=lambda: acl,
    )
    register_app_installer_routes(
        app,
        auth=InstallerRouteAuth(),
        installer=service,
        api_prefix="/api",
        http_exception=lambda code, detail: HTTPException(code, detail),
        traffic_log=logging.getLogger(__name__),
    )
    with TestClient(app) as client:
        response = client.post(
            f"/api/app-installer/factorio/credentials/factorio_removed?kind={TOKEN.value}"
        )
    assert response.status_code == 404
    assert response.json()["detail"] == "The source Factorio instance was not found."


def test_local_source_permission_denial_returns_forbidden(
    installer: InstallerFixture,
) -> None:
    client, service = installer
    node = replace(service._installer_node("erin"), is_current=True)
    source_api = Mock(
        factorio_credentials=AsyncMock(
            side_effect=PermissionError("Source settings access denied.")
        )
    )
    with (
        patch.object(service, "_node_links", return_value=(node,)),
        patch.object(
            type(service),
            "_node_api",
            new_callable=PropertyMock,
            return_value=SimpleNamespace(app_installer=source_api),
        ),
        patch.object(service, "_start_app_install", new=AsyncMock()) as start,
    ):
        response = client.post(
            "/api/app-installer/nodes/erin/jobs", headers=HEADERS, json=PAYLOAD
        )
    assert response.status_code == 403
    start.assert_not_awaited()


@pytest.mark.parametrize("source_allows_sudo", (True, False))
def test_cross_node_copy_uses_the_source_policy_not_the_portal_policy(
    installer: InstallerFixture,
    tmp_path: Path,
    source_allows_sudo: bool,
) -> None:
    from web_dash.node_transport import NodeHttpError

    client, portal = installer
    _settings(tmp_path)
    app = SimpleNamespace(
        name="factorio_alpha",
        scope="factorio",
        friendly="Alpha",
        directory=tmp_path,
        config_file_read_level_for_root=Mock(return_value=Power_Level.root),
    )
    manager = Mock(apps={app.name: app}, get=Mock(return_value=app))

    async def check(_actor: int, required: Power_Level) -> None:
        if required > Power_Level.sudo:
            raise PermissionError("Source settings read access denied.")

    acl = Mock(
        perm_check=AsyncMock(side_effect=check),
        can=Mock(side_effect=lambda _actor, required: required <= Power_Level.sudo),
    )
    source = NodeAppInstallerService(
        node_name=lambda: "erin",
        invalidate_state_caches=Mock(),
        require_manager=lambda: manager,
        require_acl=lambda: acl,
    )
    erin = portal._installer_node("erin")
    nova = replace(erin, node_name="nova", label="Nova")

    async def remote(**kwargs: object) -> dict[str, object]:
        assert kwargs["node"] == erin
        with patch.object(
            config, "FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY", source_allows_sudo
        ):
            if kwargs["path"] == "/app-installer/factorio/credential-sources":
                return (
                    await source.factorio_credential_sources(actor_user_id=42)
                ).model_dump(mode="json")
            try:
                credentials = await source.factorio_credentials(
                    actor_user_id=42, app_name=app.name, kind=TOKEN
                )
            except PermissionError as error:
                raise NodeHttpError(
                    url="https://erin.example", status_code=403, detail=str(error)
                ) from None
            return {key.value: value for key, value in credentials.to_inputs().items()}

    preflight = AsyncMock(
        return_value=NodeAppInstallPreflight(
            node="nova", scope="factorio", message="Ready"
        )
    )
    start = AsyncMock(return_value=replace(STATUS, node="nova", scope="factorio"))
    with (
        patch.object(
            config, "FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY", not source_allows_sudo
        ),
        patch.object(portal, "_node_links", return_value=(erin, nova)),
        patch.object(portal, "_remote_json_async", side_effect=remote),
        patch.object(portal, "_preflight_app_install", new=preflight),
        patch.object(portal, "_start_app_install", new=start),
    ):
        checked = client.post(
            "/api/app-installer/nodes/nova/preflight", headers=HEADERS, json=PAYLOAD
        )
        started = client.post(
            "/api/app-installer/nodes/nova/jobs", headers=HEADERS, json=PAYLOAD
        )
    if source_allows_sudo:
        assert checked.status_code == started.status_code == 200
        assert _install_request(start).inputs[TOKEN] == "secret-token"
        assert "secret-token" not in started.text
        app.config_file_read_level_for_root.assert_not_called()
    else:
        assert checked.status_code == 400 and started.status_code == 403
        preflight.assert_not_awaited()
        start.assert_not_awaited()
        app.config_file_read_level_for_root.assert_called_with("server")
