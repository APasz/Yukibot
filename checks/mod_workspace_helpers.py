"""Mod workspaces, SCS exports and Minecraft launcher metadata."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI, HTTPException
from modmux.models import Provider

from _security import Power_Level
from apps import _launcher_metadata as launcher
from apps._app import App
from apps._config import App_Config
from apps._launcher_models import (
    BulkLauncherMetadataDiscovery,
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    LauncherMetadataCandidate,
    LauncherMetadataMatchReason,
    ModPageCandidate,
    ModPageMatchConfidence,
    ModPageMatchReason,
    ModPlatformMetadata,
    ModrinthModMetadata,
)
from apps._mod import Mod_Manager
from apps._mod_catalog import ModCatalog
from apps._mod_models import ModPageLink, ModType
from apps._scs_truck_simulator import (
    ETS2_PROFILE,
    ScsServerPackageModSource,
    scs_server_config_path,
    scs_server_package_paths,
)
from checks.node_api_helpers import _build_app, _TestMod
from checks.workspace_helpers import USER
from node_api.app_routes import register_app_routes
from node_api.client_pack import NodeClientPackService
from node_api.mod_routes import register_mod_routes
from node_api.mod_service import NodeModService
from node_api.mod_workspace import NodeModWorkspace

MODS = "/api/node/apps/minecraft_alpha/mods"


def local_workspace(tmp_path: Path, *, actor: Callable[[], int] = lambda: 42) -> tuple[FastAPI, Mod_Manager, Mock]:
    folder = tmp_path / "mods"
    folder.mkdir()
    for name in ("alpha.jar", "beta.jar", "gamma.jar"):
        (folder / name).write_bytes(b"original")
    cfg = App_Config(
        name="minecraft_alpha",
        instance_key="alpha",
        friendly_name="Alpha",
        directory=tmp_path,
        apps_dir=tmp_path,
        scope="minecraft",
        mods_dir=folder,
        join_host="127.0.0.1",
    )
    manager = Mod_Manager(cfg, mod_cls=_TestMod, db_path=tmp_path / "mods.jsonl")
    app = _build_app(manager, cfg=cfg)
    manager.bind_app(app)
    api, acl = _node_workspace(app, actor=actor)
    return api, manager, acl


def _node_workspace(app: App, *, actor: Callable[[], int] = lambda: 42) -> tuple[FastAPI, Mock]:
    acl = Mock(perm_check=AsyncMock())
    acl.level_of.return_value = Power_Level.sudo
    runtime = AsyncMock(return_value=None)
    service = NodeModService(
        node_name=lambda: "test",
        require_acl=lambda: acl,
        build_runtime_summary=runtime,
        invalidate_client_pack_content=Mock(),
        invalidate_mod_inventory=lambda name: service.invalidate_inventory(name),
    )
    packs = NodeClientPackService(
        node_name=lambda: "test",
        require_acl=lambda: acl,
        http_exception=HTTPException,
        invalidate_app_state=Mock(),
        invalidate_mod_inventory=service.invalidate_inventory,
    )
    app.set_instance_config_change_handler(lambda _: None)

    async def check_level(_context: object, level: Power_Level) -> None:
        if acl.level_of(actor()) < level:
            raise HTTPException(403, "Insufficient permissions.")

    auth = Mock(require_actor_level=check_level)
    auth.require_access.return_value.grant = None
    auth.require_access.return_value.web_user = USER
    auth.require_actor.return_value.require_actor_user_id.side_effect = actor
    api = FastAPI()
    register_app_routes(
        api,
        auth=auth,
        resolve_app=lambda _: app,
        mod_service=service,
        build_cached_runtime_summary=runtime,
        build_process_summary=Mock(),
        mutations=Mock(),
        realtime=Mock(),
        api_prefix="/api/node",
        http_exception=HTTPException,
        traffic_log=Mock(),
    )
    register_mod_routes(
        api,
        auth=auth,
        resolve_app=lambda _: app,
        workspace=NodeModWorkspace(service, packs),
        api_prefix="/api/node",
        traffic_log=Mock(),
    )
    return api, acl


def export_workspace(directory: Path) -> FastAPI:
    app = _build_app(None)
    app.cfg.apps_dir = directory
    app.scope = ETS2_PROFILE.scope
    app.mod_catalog = ModCatalog((ScsServerPackageModSource(directory, profile=ETS2_PROFILE),))
    return _node_workspace(app)[0]


def install_export(tmp_path: Path) -> Path:
    config_path = scs_server_config_path(tmp_path, profile=ETS2_PROFILE)
    config_path.parent.mkdir(parents=True)
    config_path.write_text("server_config : Server {\n mods_optioning: true\n}\n", encoding="utf-8")
    packages, _ = scs_server_package_paths(tmp_path, profile=ETS2_PROFILE)
    original = (Path(__file__).parent / "fixtures/scs/server_packages.sii").read_bytes()
    packages.write_bytes(original)
    return packages


PROJECT = "https://modrinth.com/mod/alpha"
FILE = f"{PROJECT}/version/release"


def modrinth(project: str) -> ModrinthModMetadata:
    return ModrinthModMetadata(
        project_id=project,
        version_id="release",
        page_url=f"https://modrinth.com/mod/{project}/version/release",
        download_url=f"https://cdn.modrinth.com/private/{project}.jar",
        sha1="1" * 40,
    )


async def matches(*, scope: str, targets: tuple[launcher.LauncherMetadataTarget, ...]) -> BulkLauncherMetadataDiscovery:
    assert scope == "minecraft"
    return BulkLauncherMetadataDiscovery(
        entries=tuple(
            BulkLauncherMetadataEntry(
                mod_name=target.mod_name,
                friendly_name=target.friendly_name,
                status=BulkLauncherMetadataStatus.EXACT,
                mod_pages=(ModPageLink(name="Modrinth", url=f"https://modrinth.com/mod/{target.local_path.stem}"),),
                platforms=ModPlatformMetadata(modrinth=modrinth(target.local_path.stem)),
                suggested_mod_type=ModType.CLIENT,
                matched_providers=(Provider.MODRINTH,),
            )
            if target.mod_name != "gamma.jar"
            else BulkLauncherMetadataEntry(
                mod_name=target.mod_name,
                friendly_name=target.friendly_name,
                status=BulkLauncherMetadataStatus.UNMATCHED,
            )
            for target in targets
        )
    )


def project(confidence: ModPageMatchConfidence) -> ModPageCandidate:
    return ModPageCandidate(
        provider=Provider.MODRINTH,
        page=ModPageLink(name="Modrinth", url=PROJECT),
        title="Alpha",
        project_id="alpha",
        confidence=confidence,
        match_reasons=(ModPageMatchReason.NAME,),
    )


def file_candidate(reason: LauncherMetadataMatchReason) -> LauncherMetadataCandidate:
    return LauncherMetadataCandidate(
        provider=Provider.MODRINTH,
        project_page_url=PROJECT,
        file_page_url=FILE,
        version="1",
        filename="alpha.jar",
        match_reasons=(reason,),
    )
