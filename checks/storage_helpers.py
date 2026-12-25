"""Local game storage with real node routes and a controllable actor."""

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import _file
import config
from _manager import App_Manager
from _security import Access_Control, Power_Level
from apps._app import App
from apps._names import NameGroup
from apps.factorio import Factorio
from apps.minecraft import Minecraft_Config
from apps.satisfactory import Satisfactory
from apps.satisfactory.blueprints import BlueprintStorage
from apps.sevendays import SevenDays
from checks.workspace_shell_check import USER
from node_api.blueprint_routes import register_blueprint_routes
from node_api.config_routes import register_config_routes
from node_api.generation_routes import register_generation_routes
from node_api.request_auth import NodeRequestContext
from node_api.sandbox_routes import register_sandbox_routes
from node_api.save_routes import register_save_routes
from node_api.service import NodeApiService, traffic_log
from node_api.storage_routes import register_storage_routes
from node_api.upload import NodeApiRequestBodyLimitMiddleware


def name_group(
    group_id: str, label: str, names: tuple[str, ...] = (), *, revision: str = "a" * 64,
    supports_commas: bool = True, allow_empty: bool = True, restart_required: bool = False,
) -> NameGroup:
    return NameGroup(
        group_id=group_id, label=label, names=names, revision=revision, source_path="Config/names.txt",
        supports_commas=supports_commas, allow_empty=allow_empty, restart_required=restart_required,
    )


@contextmanager
def during_staging(change: Callable[[], object]) -> Generator[None]:
    """Change a source after it has been read but before publication."""
    def change_on_disk(*_: object) -> object:
        change()
        return DEFAULT

    with patch.object(_file, "_stage_file_bytes", wraps=_file._stage_file_bytes, side_effect=change_on_disk):
        yield


@contextmanager
def concurrent_edit(path: Path, content: bytes) -> Generator[None]:
    with during_staging(lambda: path.write_bytes(content)):
        yield
    assert path.read_bytes() == content
    assert not list(path.parent.glob(".yukibot-*.tmp"))


def game[T: App](game_type: type[T], path: Path) -> T:
    app = object.__new__(game_type)
    app.directory = path
    app.name = "example"
    app.friendly = "Example"
    app.settings = None
    app.check_running = Mock(return_value=False)
    return app


def legacy_blueprint_owners(root: Path, instance: str, files: dict[str, int]) -> Path:
    path = root / "logs" / instance / "satisfactory-blueprints.json"
    path.parent.mkdir(exist_ok=True, parents=True)
    records = {name: {"uploaded_by_user_id": actor} for name, actor in files.items()}
    path.write_text(json.dumps({"version": 1, "files": records}))
    return path


def blueprint_game(path: Path) -> Satisfactory:
    app = game(Satisfactory, path)
    logs = path / "logs"
    logs.mkdir(exist_ok=True)
    app.blueprints = BlueprintStorage(path / "blueprints", logs=logs)
    app.blueprints.prepare()
    return app


def manager_for(app: App) -> App_Manager:
    manager = object.__new__(App_Manager)
    manager.apps = {app.name: app}
    return manager


@contextmanager
def workspace(app: App, *, max_bytes: int = 2048) -> Generator[tuple[TestClient, App_Manager, Mock, Mock]]:
    manager = manager_for(app)
    acl = Mock(spec=Access_Control, _guests_enabled=True, level_of=Mock(return_value=Power_Level.sudo))
    acl.can = Access_Control.can.__get__(acl)
    acl.perm_check = Access_Control.perm_check.__get__(acl)
    node = NodeApiService()
    node.set_manager(manager)
    node.set_acl(acl)
    api = FastAPI()
    api.add_middleware(NodeApiRequestBodyLimitMiddleware, api_prefix="/api/node", max_bytes=max_bytes, save_max_bytes=4096)
    register_save_routes(
        api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, saves=node.saves,
        storage=node.storage, downloads=node._downloads, api_prefix="/api/node",
    )
    register_config_routes(
        api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, configs=node.configs,
        downloads=node._downloads, api_prefix="/api/node",
    )
    register_blueprint_routes(
        api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, blueprints=node.blueprints,
        api_prefix="/api/node",
    )
    if isinstance(app, SevenDays):
        register_sandbox_routes(
            api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, operations=node._app_operations,
            api_prefix="/api/node",
        )
    register_generation_routes(
        api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, api_prefix="/api/node",
        manager=lambda: manager, invalidate=lambda name: node._invalidate_state_caches(app_name=name),
    )
    if isinstance(app, Factorio):
        register_storage_routes(
            api, auth=node.request_auth, resolve_app=manager.apps.__getitem__, storage=node.storage,
            factorio=node._factorio, api_prefix="/api/node",
            traffic_log=traffic_log, downloads=node._downloads,
        )
    context = NodeRequestContext(grant=Mock(subject="user"), actor_user_id=USER.discord_id)
    with (
        patch.object(node.request_auth, "require_access", return_value=context) as access,
        patch("apps.satisfactory.node_api.audit_log"),
        patch("node_api.save_routes.audit_log"),
        patch("node_api.configs.audit_log"),
        patch("node_api.storage_routes.audit_log"),
        patch("node_api.generation_routes.audit_log"),
        patch.object(config, "DIR_TMP", app.directory / ".tmp") as staging,
        patch.object(config, "DIR_ZIPS", app.directory / ".archives") as downloads,
        TestClient(api) as client,
    ):
        downloads.mkdir()
        staging.mkdir()
        try:
            yield client, manager, acl, access
        finally:
            node.saves.close()
            node._downloads.close()


def minecraft_config(path: Path) -> Minecraft_Config:
    return Minecraft_Config(name="minecraft_alpha", instance_key="alpha", directory=path, apps_dir=path, scope="minecraft")
