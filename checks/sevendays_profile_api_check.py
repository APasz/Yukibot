from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from _security import Power_Level
from apps.sevendays import SevenDays
from apps.sevendays.platform_config import NativePlatform
from apps.sevendays.profiles import (
    ProfileIdentity, ProfileInventory, ProfileMigrationExecution, ProfileMigrationPreview,
    ProfileMigrationRequest, ProfileMigrationResult, ProfileSelection,
)
from node_api.app_operations import NodeAppOperationsService
from node_api.profile_routes import register_profile_routes
from node_api.storage_service import NodeStorageService
from node_auth import NodeApiScope


def profile_api(tmp_path: Path):
    app = object.__new__(SevenDays)
    app.name, app.friendly, app.directory = "sevendays_test", "Test", tmp_path
    app.settings = None
    app.player_profiles = AsyncMock(return_value=ProfileInventory(
        saves=(), profiles=(), current_backend=NativePlatform.EOS, eos_available=True,
    ))
    app.preview_player_profile_migration = AsyncMock(return_value=ProfileMigrationPreview(
        revision="a" * 64, profile_count=1, save_count=1, changed_file_count=5, conflicts=(), backend_changed=True,
    ))
    app.migrate_player_profiles = AsyncMock(return_value=ProfileMigrationResult(
        message="Migrated.", backup_path="/backups/profile", profile_count=1, save_count=1, backend_changed=True,
    ))
    acl = Mock(perm_check=AsyncMock())
    invalidate = Mock()
    operations = NodeAppOperationsService(
        node_name=lambda: "local", require_acl=lambda: acl,
        http_exception=lambda status, detail: HTTPException(status, detail),
        runtime_http_exception=Mock(), runtime_loop=lambda: None,
        traffic_log=logging.getLogger(__name__), invalidate_app_state=invalidate,
    )
    auth = Mock(node_name="local")
    auth.require_actor.return_value.require_actor_user_id.return_value = 42
    api = FastAPI()
    register_profile_routes(api, auth=auth, resolve_app=lambda _name: app, operations=operations, api_prefix="/api")
    return TestClient(api), app, acl, auth, invalidate


def migration_request() -> ProfileMigrationRequest:
    return ProfileMigrationRequest(target_backend=NativePlatform.STEAM, profiles=(ProfileSelection(
        save_id="World/Save",
        source=ProfileIdentity(backend=NativePlatform.EOS, user_id="00020000000000000000000000000001"),
        target=ProfileIdentity(backend=NativePlatform.STEAM, user_id="76561198000000001"),
    ),))


def test_routes_require_save_and_config_scopes_and_higher_actor_permission(tmp_path: Path) -> None:
    client, app, acl, auth, invalidate = profile_api(tmp_path)
    request = migration_request()
    base = "/api/apps/sevendays_test/sevendays/profiles"
    with client:
        assert client.get(base).status_code == 200
        response = client.post(base + "/preview", json=request.model_dump(mode="json"))
        assert response.status_code == 200
        assert response.json()["revision"] == "a" * 64
        execution = ProfileMigrationExecution(migration=request, revision="a" * 64)
        with patch("node_api.profile_routes.audit_log") as audit:
            response = client.post(base + "/migrate", json=execution.model_dump(mode="json"))
        assert response.status_code == 200
        assert app.migrate_player_profiles.await_args.args == (execution,)
        audit.assert_called_once()
    assert acl.perm_check.await_count == 3
    acl.perm_check.assert_awaited_with(42, Power_Level.root)
    for call in auth.require_access.call_args_list:
        assert call.kwargs["scopes"] == (NodeApiScope.SAVES_WRITE, NodeApiScope.CONFIGS_WRITE)
    invalidate.assert_called_once_with(app.name)


@pytest.mark.parametrize("operation", ["inventory", "preview", "migrate"])
def test_actor_permissions_are_checked_before_any_profile_access(tmp_path: Path, operation: str) -> None:
    client, app, acl, _auth, _invalidate = profile_api(tmp_path)
    acl.perm_check.side_effect = HTTPException(403, "Insufficient access")
    base = "/api/apps/sevendays_test/sevendays/profiles"
    with client:
        if operation == "inventory":
            response = client.get(base)
        else:
            body = migration_request()
            if operation == "migrate":
                body = ProfileMigrationExecution(migration=body, revision="a" * 64)
            response = client.post(base + "/" + operation, json=body.model_dump(mode="json"))
    assert response.status_code == 403
    app.player_profiles.assert_not_awaited()
    app.preview_player_profile_migration.assert_not_awaited()
    app.migrate_player_profiles.assert_not_awaited()


def test_malformed_or_unreviewed_requests_never_reach_execution(tmp_path: Path) -> None:
    client, app, _acl, _auth, _invalidate = profile_api(tmp_path)
    base = "/api/apps/sevendays_test/sevendays/profiles"
    with client:
        assert client.post(base + "/migrate", json={"migration": migration_request().model_dump(mode="json")}).status_code == 422
        payload = migration_request().model_dump(mode="json")
        payload["switch_backend"] = "false"
        assert client.post(base + "/preview", json=payload).status_code == 422
    app.preview_player_profile_migration.assert_not_awaited()
    app.migrate_player_profiles.assert_not_awaited()


def test_config_writes_during_migration_report_the_maintenance_conflict(tmp_path: Path) -> None:
    _client, app, _acl, _auth, invalidate = profile_api(tmp_path)
    app._profile_migration_active = True
    storage = NodeStorageService(
        node_name=lambda: "local", current_acl=lambda: None,
        invalidate_client_pack_content=invalidate,
        http_exception=lambda status, detail: HTTPException(status, detail),
        runtime_http_exception=lambda *, app, action, error: HTTPException(409, str(error)),
        traffic_log=logging.getLogger(__name__),
    )
    with pytest.raises(HTTPException) as raised:
        storage.write_config_file(app=app, config_id="platform/platform.cfg", content="updated")
    assert raised.value.status_code == 409
    assert raised.value.detail == "Player profile migration is in progress."
    invalidate.assert_not_called()
