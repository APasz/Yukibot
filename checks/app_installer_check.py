from __future__ import annotations

import asyncio
import logging
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException
from httpx2 import ASGITransport, AsyncClient, Response

import config
from _manager import (
    AppInstallInput,
    AppInstanceCreateRequest,
    AppInstanceCreationPlan,
    AppInstanceInstallDefaults,
    AppSteamInstallRecipe,
    ManagedApp,
)
from _security import Power_Level
from apps._config import AppInstallProfile, SteamUpdateBranch, SteamUpdateConfig, SteamUpdateLogin
from apps._install_types import CredentialScope, InstallCredentialKind, InstallableLoader, MinecraftLoaderCatalog
from apps.factorio.installation import FactorioInstallCredentials
from apps.sevendays.installation import UNDEAD_LEGACY_RELEASE
from checks.installer_helpers import InstallerRouteAuth
from node_api.app_install_models import InstallAvailability, NodeCredentialSources
from node_api.app_installer import (
    NodeAppInstallBranch,
    NodeAppInstallCatalog,
    NodeAppInstallerService,
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppInstallField,
    NodeAppInstallPreflight,
    NodeAppInstallProfile,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallScopeOption,
    NodeAppInstallState,
    NodeAppInstallStatus,
)
from node_api.app_installer_routes import register_app_installer_routes
from node_api.node_routes import register_node_management_routes
from node_auth import NodeApiScope


class _InstallerManager:
    def __init__(self, *, root: Path) -> None:
        self.apps: dict[str, ManagedApp] = {}
        self.recipe = AppSteamInstallRecipe(
            scope="demo",
            label="Demo App",
            default_port=25565,
            steam_update=SteamUpdateConfig(
                app_id=123,
                branches=(SteamUpdateBranch(branch_id="public", label="Stable"),),
                selected_branch="public",
            ),
            inputs=(AppInstallInput.ADMIN_PASSWORD,),
        )
        self.plan = AppInstanceCreationPlan(
            scope="demo",
            instance_key="alpha",
            friendly_name="Demo Alpha",
            subfolder=Path("demo-alpha"),
            directory=root / "demo-alpha",
            join_port=self.recipe.default_port,
            server_log_file=None,
            admin_password="secret",
            steam_branch="public",
            scope_path=root / "apps" / "demo",
            instances_path=root / "apps" / "demo" / "instances.json",
        )
        self.install_defaults = AppInstanceInstallDefaults(
            instance_key="alpha",
            subfolder="demo-alpha",
        )
        self.create_requests: list[AppInstanceCreateRequest] = []
        self.on_create_instance: Callable[[AppInstanceCreateRequest], None] | None = None
        self.loaded_instances: list[tuple[str, str]] = []
        self.discarded_instances: list[tuple[str, str]] = []

    def get(self, name: str) -> ManagedApp:
        return self.apps[name]

    def list_install_recipes(self) -> tuple[AppSteamInstallRecipe, ...]:
        return (self.recipe,)

    def suggest_instance_install_defaults(self, *, scope: str) -> AppInstanceInstallDefaults:
        if scope == "demo":
            return self.install_defaults
        return AppInstanceInstallDefaults(instance_key="alpha", subfolder=f"{scope}-alpha")

    def prepare_instance_creation(self, request: AppInstanceCreateRequest) -> AppInstanceCreationPlan:
        assert request.scope == self.plan.scope
        assert request.instance_key == self.plan.instance_key
        assert request.steam_branch == self.plan.steam_branch
        assert request.initial_version is None
        assert request.clear_template_version
        return self.plan

    def create_instance(self, request: AppInstanceCreateRequest) -> str:
        self.create_requests.append(request)
        if self.on_create_instance is not None:
            self.on_create_instance(request)
        return f"{request.scope}_{request.instance_key}"

    async def load_instance(self, *, scope: str, instance_key: str) -> None:
        self.loaded_instances.append((scope, instance_key))

    def discard_unloaded_instance(self, *, scope: str, instance_key: str) -> None:
        self.discarded_instances.append((scope, instance_key))


class _DenyAppInstallScopePolicy:
    def allows(self, scope: str) -> bool:
        del scope
        return False


_DENY_APP_INSTALL_SCOPE_POLICY = _DenyAppInstallScopePolicy()


class _RouteService:
    node_name = "node-a"

    def __init__(self) -> None:
        self.start_requests: list[tuple[NodeAppInstallRequest, int]] = []
        self.preflight_requests: list[tuple[NodeAppInstallRequest, int]] = []
        self.cancel_requests: list[tuple[str, int]] = []
        self.start_error: Exception | None = None

    async def build_catalog(self) -> NodeAppInstallCatalog:
        return NodeAppInstallCatalog(node=self.node_name, recipes=())

    async def build_recipe(self, *, scope: str) -> NodeAppInstallRecipe:
        if scope != "demo":
            raise ValueError("That app is not available for installation.")
        return NodeAppInstallRecipe(
            scope="demo",
            label="Demo App",
            default_port=25565,
            default_branch_id="public",
            branches=(NodeAppInstallBranch(branch_id="public", label="Stable"),),
        )

    async def minecraft_loaders(self, game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
        return MinecraftLoaderCatalog(loader=loader, game_version=game_version, stable=("0.20.1",), prereleases=())

    async def credential_sources(self, *, actor_user_id: int, scope: CredentialScope) -> NodeCredentialSources:
        del actor_user_id
        return NodeCredentialSources(node=self.node_name, sources=())

    async def install_credentials(
        self, *, actor_user_id: int, app_name: str, kind: InstallCredentialKind,
    ) -> FactorioInstallCredentials:
        del actor_user_id, app_name, kind
        raise AssertionError("These installs must not request saved Factorio credentials.")

    async def preflight_install(
        self,
        *,
        request: NodeAppInstallRequest,
        actor_user_id: int,
    ) -> NodeAppInstallPreflight:
        self.preflight_requests.append((request, actor_user_id))
        return NodeAppInstallPreflight(
            node=self.node_name,
            scope=request.scope,
            message="Server setup is ready to install.",
        )

    async def start_install(self, *, request: NodeAppInstallRequest, actor_user_id: int) -> NodeAppInstallStatus:
        if self.start_error is not None:
            raise self.start_error
        self.start_requests.append((request, actor_user_id))
        return NodeAppInstallStatus(
            job_id="job-1",
            node=self.node_name,
            scope=request.scope,
            state=NodeAppInstallState.QUEUED,
            summary="Queued.",
        )

    def availability(self) -> InstallAvailability:
        return InstallAvailability(node=self.node_name, blocked=True, job_id="job-1")

    def install_status(self, *, job_id: str) -> NodeAppInstallStatus:
        if job_id != "job-1":
            raise LookupError
        return NodeAppInstallStatus(
            job_id=job_id,
            node=self.node_name,
            scope="demo",
            state=NodeAppInstallState.READY,
            summary="Installed.",
        )

    async def cancel_install(self, *, job_id: str, actor_user_id: int) -> NodeAppInstallStatus:
        if job_id != "job-1":
            raise LookupError
        self.cancel_requests.append((job_id, actor_user_id))
        return NodeAppInstallStatus(
            job_id=job_id,
            node=self.node_name,
            scope="demo",
            state=NodeAppInstallState.CANCEL_REQUESTED,
            summary="Cancellation requested.",
        )


class _NodeSettingsRouteService(_RouteService):
    def __init__(self) -> None:
        super().__init__()
        self.settings = config.AppInstallerSettings(allowed_scopes=("demo",))
        self.mutation_requests: list[tuple[config.AppInstallerSettings, int]] = []

    def read_app_installer_settings(self) -> NodeAppInstallerSettingsState:
        return NodeAppInstallerSettingsState(
            node=self.node_name,
            settings=self.settings,
            available_apps=(NodeAppInstallScopeOption(scope="demo", label="Demo App"),),
        )

    async def mutate_app_installer_settings(
        self,
        *,
        settings: config.AppInstallerSettings,
        actor_user_id: int,
    ) -> NodeAppInstallerSettingsMutationResult:
        self.settings = settings
        self.mutation_requests.append((settings, actor_user_id))
        return NodeAppInstallerSettingsMutationResult(
            node=self.node_name,
            message="Updated app install settings for node-a.",
            settings=settings,
        )


async def _finished_install(service: NodeAppInstallerService, job_id: str) -> NodeAppInstallStatus:
    async with asyncio.timeout(3):
        while (status := service.install_status(job_id=job_id)).running:
            await asyncio.sleep(0.005)
        return status


class AppInstallerCheck(unittest.TestCase):
    def test_download_cache_cleanup_runs_immediately_then_hourly(self) -> None:
        async def run() -> None:
            service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
            cleanup = AsyncMock()
            with (
                patch("node_api.app_installer.time", monotonic=Mock(side_effect=iter((0.0, 1.0, 3600.0)))),
                patch("node_api.app_installer.run_blocking", new=cleanup),
            ):
                await service.cleanup_download_cache()
                await service.cleanup_download_cache()
                await service.cleanup_download_cache()
            self.assertEqual(cleanup.await_count, 2)
        asyncio.run(run())

    def test_install_profiles_round_trip_and_old_nodes_default_to_standard(self) -> None:
        with TemporaryDirectory() as temporary:
            manager = _InstallerManager(root=Path(temporary))
            manager.recipe = replace(manager.recipe, scope="sevendays")
            catalog = asyncio.run(NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock()).build_catalog(manager=manager))
        recipe = catalog.recipes[0]
        self.assertEqual(NodeAppInstallRecipe.from_mapping(recipe.to_mapping()), recipe)
        self.assertEqual(tuple(profile.profile for profile in recipe.profiles), (AppInstallProfile.STANDARD, AppInstallProfile.UNDEAD_LEGACY))
        overhaul = recipe.profiles[1]
        self.assertEqual(overhaul.steam_branch_id, UNDEAD_LEGACY_RELEASE.steam_branch)
        self.assertEqual(overhaul.overhaul_version, UNDEAD_LEGACY_RELEASE.version)
        legacy_payload = recipe.to_mapping()
        del legacy_payload["profiles"]
        self.assertEqual(NodeAppInstallRecipe.from_mapping(legacy_payload).profiles[0].profile, AppInstallProfile.STANDARD)
        with self.assertRaises(ValueError):
            replace(recipe, profiles=())
        with self.assertRaises(ValueError):
            replace(recipe, scope="demo")
        with self.assertRaises(ValueError):
            NodeAppInstallProfile(profile=AppInstallProfile.UNDEAD_LEGACY, label="Undead Legacy")

    def test_overhaul_requires_its_game_branch_and_cannot_target_another_app(self) -> None:
        async def run() -> None:
            with TemporaryDirectory() as temporary:
                manager = _InstallerManager(root=Path(temporary))
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                request = NodeAppInstallRequest(
                    scope="demo", instance_key="alpha", friendly_name="Alpha", subfolder="demo-alpha",
                    branch_id="public", profile=AppInstallProfile.UNDEAD_LEGACY,
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                with self.assertRaisesRegex(ValueError, "only supported for fresh 7D2D"):
                    await service._validated_install_request(manager=manager, request=request)
                manager.recipe = replace(manager.recipe, scope="sevendays")
                with patch.object(service, "_with_discovered_branches", new=AsyncMock(return_value=manager.recipe)):
                    with self.assertRaisesRegex(ValueError, "requires game"):
                        await service._validated_install_request(manager=manager, request=request.model_copy(update={"scope": "sevendays"}))
                    with self.assertRaisesRegex(ValueError, "requires the Undead Legacy"):
                        await service._validated_install_request(manager=manager, request=request.model_copy(update={"profile": AppInstallProfile.STANDARD, "scope": "sevendays", "archive_source": "/some/archive.zip"}))
                self.assertEqual(manager.create_requests, [])
        asyncio.run(run())

    def test_overhaul_finishes_before_registration_and_failed_or_cancelled_installs_keep_only_cache(self) -> None:
        async def run(expected: NodeAppInstallState) -> None:
            with TemporaryDirectory() as temporary:
                root = Path(temporary)
                manager = _InstallerManager(root=root)
                manager.recipe = replace(manager.recipe, scope="sevendays")
                manager.plan = replace(manager.plan, scope="sevendays", steam_branch=UNDEAD_LEGACY_RELEASE.steam_branch)
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                cache_ready = asyncio.Future[Path]()

                async def steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del on_output
                    self.assertIn(UNDEAD_LEGACY_RELEASE.steam_branch, command)
                    (cwd / "game.bin").write_bytes(b"game")
                    return True

                async def overhaul(directory: Path, *, cache_directory: Path, archive_source: Path | None, report: Callable[[str], None]) -> None:
                    self.assertEqual(manager.create_requests, [])
                    self.assertIsNone(archive_source)
                    self.assertTrue((directory / "game.bin").exists())
                    cache_directory.mkdir(parents=True)
                    cached = cache_directory / "reusable.zip"
                    cached.write_bytes(b"archive")
                    report("Preparing overhaul.")
                    cache_ready.set_result(cached)
                    if expected is NodeAppInstallState.CANCELLED:
                        await asyncio.Event().wait()
                    elif expected is NodeAppInstallState.FAILED:
                        raise ValueError("Invalid overhaul archive")
                    (directory / "overhaul.bin").write_bytes(b"overhaul")

                def before_registration(request: AppInstanceCreateRequest) -> None:
                    del request
                    staged = next(root.glob(".*.install-*"))
                    self.assertTrue((staged / "overhaul.bin").is_file())
                manager.on_create_instance = before_registration
                request = NodeAppInstallRequest(
                    scope="sevendays", instance_key="alpha", friendly_name="UL Alpha", subfolder="demo-alpha",
                    branch_id=UNDEAD_LEGACY_RELEASE.steam_branch, profile=AppInstallProfile.UNDEAD_LEGACY,
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                with (
                    patch.object(config, "DIR_OPT", root / "cache"),
                    patch.object(service, "_with_discovered_branches", new=AsyncMock(side_effect=AssertionError("Pinned installs must not discover Steam branches"))),
                    patch("node_api.app_installer.run_steamcmd_command", new=steamcmd),
                    patch("node_api.app_installer.prepare_undead_legacy_install", new=overhaul),
                ):
                    queued = await service.start_install(manager=manager, acl=acl, actor_user_id=42, request=request)
                    cached = await asyncio.wait_for(cache_ready, timeout=2)
                    if expected is NodeAppInstallState.CANCELLED:
                        await service.cancel_install(job_id=queued.job_id, actor_user_id=42, acl=acl)
                    status = await _finished_install(service, queued.job_id)
                self.assertEqual(status.state, expected)
                self.assertEqual(status.scope, "sevendays")
                self.assertIs(status.profile, AppInstallProfile.UNDEAD_LEGACY)
                self.assertEqual(NodeAppInstallStatus.from_mapping(status.to_mapping()), status)
                self.assertTrue(cached.exists())
                self.assertEqual(manager.plan.directory.exists(), expected is NodeAppInstallState.READY)
                self.assertEqual(len(manager.create_requests), int(expected is NodeAppInstallState.READY))
                self.assertEqual(manager.loaded_instances, [("sevendays", "alpha")] if expected is NodeAppInstallState.READY else [])
        for expected in (NodeAppInstallState.READY, NodeAppInstallState.FAILED, NodeAppInstallState.CANCELLED):
            with self.subTest(expected=expected):
                asyncio.run(run(expected))

    def test_catalog_exposes_recipe_fields_without_steam_credentials(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manager = _InstallerManager(root=Path(temp_dir))
            manager.recipe = AppSteamInstallRecipe(
                scope=manager.recipe.scope,
                label=manager.recipe.label,
                default_port=manager.recipe.default_port,
                steam_update=SteamUpdateConfig(
                    app_id=123,
                    login=SteamUpdateLogin(username="account", password="not-disclosed"),
                    branches=(SteamUpdateBranch(branch_id="public", label="Stable"),),
                    selected_branch="public",
                ),
                inputs=manager.recipe.inputs,
            )
            service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())

            catalog = asyncio.run(service.build_catalog(manager=manager))

        self.assertEqual(catalog.node, "node-a")
        self.assertEqual(catalog.recipes[0].scope, "demo")
        self.assertEqual(catalog.recipes[0].default_instance_key, "alpha")
        self.assertEqual(catalog.recipes[0].default_subfolder, "demo-alpha")
        self.assertEqual(catalog.recipes[0].fields[0].key, AppInstallInput.ADMIN_PASSWORD.value)
        self.assertIn("claiming it in the game client", catalog.recipes[0].fields[0].help_text or "")
        self.assertNotIn("not-disclosed", str(catalog.to_mapping()))

    def test_install_recipe_identity_defaults_round_trip_with_legacy_fallback(self) -> None:
        recipe = NodeAppInstallRecipe(
            scope="gmod",
            label="Garry's Mod",
            default_port=27015,
            default_branch_id="x86-64",
            default_instance_key="beta",
            default_subfolder="gmod-beta",
            branches=(NodeAppInstallBranch(branch_id="x86-64", label="64-bit binaries"),),
        )

        payload = recipe.to_mapping()
        legacy_payload = dict(payload)
        legacy_payload.pop("default_instance_key")
        legacy_payload.pop("default_subfolder")

        self.assertEqual(NodeAppInstallRecipe.from_mapping(payload), recipe)
        legacy_recipe = NodeAppInstallRecipe.from_mapping(legacy_payload)
        self.assertEqual(legacy_recipe.default_instance_key, "alpha")
        self.assertEqual(legacy_recipe.default_subfolder, "gmod-alpha")

    def test_catalog_exposes_the_game_app_id_required_for_gslts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manager = _InstallerManager(root=Path(temp_dir))
            manager.recipe = replace(
                manager.recipe,
                steam_update=SteamUpdateConfig(
                    app_id=4020,
                    branches=(SteamUpdateBranch(branch_id="public", label="Stable"),),
                    selected_branch="public",
                ),
                inputs=(AppInstallInput.GAME_SERVER_LOGIN_TOKEN,),
                game_server_login_token_app_id=4000,
            )
            service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())

            catalog = asyncio.run(service.build_catalog(manager=manager))

        install_field = catalog.recipes[0].fields[0]
        self.assertEqual(install_field.game_server_login_token_app_id, 4000)
        self.assertNotEqual(install_field.game_server_login_token_app_id, manager.recipe.steam_update.app_id)
        self.assertEqual(NodeAppInstallField.from_mapping(install_field.to_mapping()), install_field)

    def test_release_options_fetch_live_branches_without_delaying_the_catalog(self) -> None:
        async def _build_catalog_and_recipe() -> tuple[NodeAppInstallCatalog, NodeAppInstallRecipe, AsyncMock]:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                manager.recipe = replace(
                    manager.recipe,
                    scope="sevendays",
                    steam_update=SteamUpdateConfig(
                        app_id=294420,
                        branches=(
                            SteamUpdateBranch(branch_id="public", label="Preferred"),
                            SteamUpdateBranch(branch_id="private", beta_password="secret"),
                        ),
                        selected_branch="public",
                    ),
                )
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                branch_loader = AsyncMock(
                    return_value=(
                        SteamUpdateBranch(branch_id="public", label="Stable"),
                        SteamUpdateBranch(branch_id="experimental", label="Experimental"),
                    )
                )
                with (
                    patch.object(config, "DIR_LOG", root / "logs"),
                    patch("node_api.app_installer.load_steam_update_branches", new=branch_loader),
                    patch("node_api.app_installer.resolve_steamcmd_command_prefix", return_value=("steamcmd",)),
                ):
                    catalog = await service.build_catalog(manager=manager)
                    recipe = await service.build_recipe(scope="sevendays", manager=manager)
            return catalog, recipe, branch_loader

        catalog, recipe, branch_loader = asyncio.run(_build_catalog_and_recipe())

        self.assertEqual(
            [(branch.branch_id, branch.label) for branch in catalog.recipes[0].branches],
            [("public", "Preferred"), ("private", "private")],
        )

        self.assertEqual(
            [(branch.branch_id, branch.label) for branch in recipe.branches],
            [
                ("public", "Preferred"),
                ("experimental", "Experimental"),
                ("private", "private"),
            ],
        )
        branch_loader.assert_awaited_once()

    def test_node_allowlist_filters_catalog_and_rejects_direct_installs(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=Mock(),
                    scope_policy=lambda: _DENY_APP_INSTALL_SCOPE_POLICY,
                )
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )

                self.assertEqual((await service.build_catalog(manager=manager)).recipes, ())
                with self.assertRaisesRegex(ValueError, "not available for installation"):
                    await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )

        asyncio.run(_run())

    def test_preflight_validates_an_install_without_creating_a_job(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                perm_check = AsyncMock()
                acl = Mock(perm_check=perm_check)
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "preflight-secret"},
                )

                result = await service.preflight_install(
                    manager=manager,
                    acl=acl,
                    actor_user_id=42,
                    request=request,
                )

                self.assertEqual(result.node, "node-a")
                self.assertEqual(result.scope, "demo")
                self.assertEqual(result.message, "Server setup is ready to install.")
                self.assertEqual(manager.create_requests, [])
                self.assertIsNone(service.current_install())
                perm_check.assert_awaited_once_with(42, Power_Level.sudo)

        asyncio.run(_run())

    def test_install_stages_files_then_registers_and_loads_instance(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                perm_check = AsyncMock()
                acl = Mock(perm_check=perm_check)
                invalidated = Mock()
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=invalidated)
                prepared_requests: list[AppInstanceCreateRequest] = []

                async def _prepare_install(
                    staging_directory: Path,
                    create_request: AppInstanceCreateRequest,
                ) -> None:
                    self.assertEqual(manager.create_requests, [])
                    prepared_requests.append(create_request)
                    (staging_directory / "prepared.txt").write_text("ready", encoding="utf-8")

                manager.recipe = replace(manager.recipe, post_steam_install=_prepare_install)
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )

                async def _fake_steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del command
                    if callable(on_output):
                        on_output("stdout", "Success! App 123 fully installed.")
                    (cwd / "installed.txt").write_text("ok", encoding="utf-8")
                    return True

                with patch("node_api.app_installer.run_steamcmd_command", new=_fake_steamcmd):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    status = await _finished_install(service, queued.job_id)

                self.assertEqual(status.state, NodeAppInstallState.READY)
                self.assertEqual(status.app_name, "demo_alpha")
                self.assertTrue((root / "demo-alpha" / "installed.txt").is_file())
                self.assertTrue((root / "demo-alpha" / "prepared.txt").is_file())
                self.assertEqual(manager.loaded_instances, [("demo", "alpha")])
                self.assertEqual(prepared_requests, [manager.create_requests[0]])
                self.assertEqual(manager.create_requests[0].admin_password, "secret")
                self.assertEqual(manager.create_requests[0].steam_branch, "public")
                self.assertIsNone(manager.create_requests[0].initial_version)
                self.assertTrue(manager.create_requests[0].clear_template_version)
                perm_check.assert_awaited_once_with(42, Power_Level.sudo)
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_missing_recipe_input_fails_before_starting_a_job(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                )

                with self.assertRaisesRegex(ValueError, "Admin password is required"):
                    await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )

                self.assertEqual(manager.create_requests, [])

        asyncio.run(_run())

    def test_failed_install_redacts_steam_and_recipe_secrets(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                manager.recipe = replace(
                    manager.recipe,
                    steam_update=SteamUpdateConfig(
                        app_id=123,
                        login=SteamUpdateLogin(username="account", password="steam-secret"),
                        branches=(
                            SteamUpdateBranch(
                                branch_id="public",
                                label="Stable",
                                beta_password="beta-secret",
                            ),
                        ),
                        selected_branch="public",
                    ),
                )
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=Mock(),
                )
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "admin-secret"},
                )

                async def _failed_steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del command, cwd
                    if callable(on_output):
                        for index in range(110):
                            on_output("stdout", f"progress {index}")
                        on_output("stdout", "steam-secret beta-secret admin-secret")
                    raise RuntimeError("steam-secret beta-secret admin-secret")

                with patch("node_api.app_installer.run_steamcmd_command", new=_failed_steamcmd):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    status = await _finished_install(service, queued.job_id)

                self.assertEqual(status.state, NodeAppInstallState.FAILED)
                self.assertEqual(status.detail, "****** ****** ******")
                self.assertEqual(len(status.log_lines), 100)
                self.assertEqual(status.log_lines[-1], "stdout: ****** ****** ******")
                logged = "\n".join(status.log_lines)
                for secret in ("steam-secret", "beta-secret", "admin-secret"):
                    self.assertNotIn(secret, logged)

        asyncio.run(_run())

    def test_cleanup_failure_releases_the_install_reservation(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )

                async def fake_steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del command, cwd, on_output
                    return False

                with (
                    patch("node_api.app_installer.run_steamcmd_command", new=fake_steamcmd),
                    patch(
                        "node_api.app_installer.run_blocking",
                        new=AsyncMock(side_effect=RuntimeError("cleanup failed")),
                    ),
                ):
                    first = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    failed = await _finished_install(service, first.job_id)
                    self.assertEqual(failed.state, NodeAppInstallState.FAILED)
                    self.assertEqual(failed.summary, "Install cleanup failed.")
                    self.assertIn("staging directory", failed.detail or "")
                    self.assertFalse(service.availability().blocked)
                    self.assertEqual(service.availability().job_id, first.job_id)

                    second = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    await _finished_install(service, second.job_id)
                    self.assertEqual(service.availability().job_id, second.job_id)
                    with self.assertRaises(LookupError):
                        service.install_status(job_id=first.job_id)

        asyncio.run(_run())

    def test_cancelled_install_after_promotion_invalidates_state_caches(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock(perm_check=AsyncMock())
                invalidated = Mock()
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=invalidated)
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                loading_started = asyncio.Event()

                async def _loading_instance(*, scope: str, instance_key: str) -> None:
                    manager.loaded_instances.append((scope, instance_key))
                    loading_started.set()
                    await asyncio.Event().wait()

                async def _fake_steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del command, on_output
                    (cwd / "installed.txt").write_text("ok", encoding="utf-8")
                    return True

                manager.load_instance = _loading_instance  # type: ignore[method-assign]
                with patch("node_api.app_installer.run_steamcmd_command", new=_fake_steamcmd):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    await loading_started.wait()
                    service.cancel_pending()
                    status = await _finished_install(service, queued.job_id)

                self.assertEqual(status.state, NodeAppInstallState.READY)
                self.assertEqual(status.summary, "Installed. Restart to load it.")
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_hard_cancellation_during_registration_keeps_the_promoted_install(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock(perm_check=AsyncMock())
                invalidated = Mock()
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=invalidated,
                )
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                steamcmd_started = asyncio.Event()
                allow_steamcmd_to_finish = asyncio.Event()

                def _request_hard_cancellation(
                    create_request: AppInstanceCreateRequest,
                ) -> None:
                    del create_request
                    service.cancel_pending()

                async def _fake_steamcmd(
                    *, command: list[str], cwd: Path, on_output: object = None
                ) -> bool:
                    del command, on_output
                    steamcmd_started.set()
                    await allow_steamcmd_to_finish.wait()
                    (cwd / "installed.txt").write_text("ok", encoding="utf-8")
                    return True

                manager.on_create_instance = _request_hard_cancellation
                with patch("node_api.app_installer.run_steamcmd_command", new=_fake_steamcmd):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    await steamcmd_started.wait()
                    allow_steamcmd_to_finish.set()
                    status = await _finished_install(service, queued.job_id)

                self.assertEqual(status.state, NodeAppInstallState.READY)
                self.assertEqual(status.summary, "Installed. Restart to load it.")
                self.assertTrue((root / "demo-alpha" / "installed.txt").is_file())
                self.assertEqual(manager.discarded_instances, [])
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_cancel_install_cleans_staging_before_releasing_the_node(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                perm_check = AsyncMock()
                acl = Mock(perm_check=perm_check)
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                steamcmd_started = asyncio.Event()
                cleanup_started = asyncio.Event()
                allow_cleanup = asyncio.Event()

                async def _blocked_steamcmd(
                    *, command: list[str], cwd: Path, on_output: object = None
                ) -> bool:
                    del command, cwd, on_output
                    steamcmd_started.set()
                    await asyncio.Event().wait()
                    return False

                async def _remove_staging_directory(
                    function: Callable[..., object],
                    *args: object,
                    **kwargs: object,
                ) -> object:
                    cleanup_started.set()
                    await allow_cleanup.wait()
                    return function(*args, **kwargs)

                with (
                    patch("node_api.app_installer.run_steamcmd_command", new=_blocked_steamcmd),
                    patch(
                        "node_api.app_installer.run_blocking",
                        new=_remove_staging_directory,
                    ),
                ):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    await steamcmd_started.wait()
                    cancelling = await service.cancel_install(
                        job_id=queued.job_id,
                        actor_user_id=42,
                        acl=acl,
                    )
                    self.assertEqual(cancelling.state, NodeAppInstallState.CANCEL_REQUESTED)
                    await asyncio.wait_for(cleanup_started.wait(), timeout=1)
                    assert service._job is not None
                    service._job.task.cancel()
                    await asyncio.sleep(0)
                    self.assertTrue(service.availability().blocked)
                    allow_cleanup.set()
                    status = await _finished_install(service, queued.job_id)

                self.assertEqual(status.state, NodeAppInstallState.CANCELLED)
                self.assertFalse(
                    (root / f".demo-alpha.install-{queued.job_id}").exists()
                )
                self.assertEqual(perm_check.await_count, 2)

        asyncio.run(_run())

    def test_concurrent_installs_are_exclusive_per_node(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                first_manager = _InstallerManager(root=root)
                second_manager = _InstallerManager(root=root)
                second_manager.plan = replace(
                    second_manager.plan,
                    instance_key="beta",
                    friendly_name="Demo Beta",
                    subfolder=Path("demo-beta"),
                    directory=root / "demo-beta",
                )
                acl = Mock(perm_check=AsyncMock())
                service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
                first_request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                second_request = first_request.model_copy(
                    update={
                        "instance_key": "beta",
                        "friendly_name": "Demo Beta",
                        "subfolder": "demo-beta",
                    }
                )
                both_steamcmd_started = asyncio.Event()
                allow_steamcmd_finish = asyncio.Event()
                steamcmd_started_count = 0

                async def _blocked_steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    nonlocal steamcmd_started_count
                    del command, on_output
                    steamcmd_started_count += 1
                    if steamcmd_started_count == 2:
                        both_steamcmd_started.set()
                    await allow_steamcmd_finish.wait()
                    (cwd / "installed.txt").write_text("ok", encoding="utf-8")
                    return True

                validation_started = asyncio.Event()
                finish_validation = asyncio.Event()

                async def delayed_validation(recipe: AppSteamInstallRecipe) -> AppSteamInstallRecipe:
                    validation_started.set()
                    await finish_validation.wait()
                    return recipe

                with patch("node_api.app_installer.run_steamcmd_command", new=_blocked_steamcmd):
                    with patch.object(service, "_with_discovered_branches", side_effect=delayed_validation):
                        competing = asyncio.create_task(service.start_install(
                            manager=second_manager, acl=acl, actor_user_id=42, request=second_request
                        ))
                        await asyncio.wait_for(validation_started.wait(), timeout=3)
                    queued = await service.start_install(
                        manager=first_manager, acl=acl, actor_user_id=42, request=first_request
                    )
                    finish_validation.set()
                    with self.assertRaisesRegex(RuntimeError, "already running on this node"):
                        await competing
                    with self.assertRaisesRegex(RuntimeError, "already running on this node"):
                        await service.start_install(manager=second_manager, acl=acl, actor_user_id=42, request=second_request)
                    self.assertTrue(service.availability().blocked)
                    other = NodeAppInstallerService(node_name=lambda: "node-b", invalidate_state_caches=Mock())
                    self.assertFalse(other.availability().blocked)
                    second_queued = await other.start_install(
                        manager=second_manager,
                        acl=acl,
                        actor_user_id=42,
                        request=second_request,
                    )
                    await asyncio.wait_for(both_steamcmd_started.wait(), timeout=3)
                    allow_steamcmd_finish.set()
                    first, second = await asyncio.gather(
                        _finished_install(service, queued.job_id), _finished_install(other, second_queued.job_id)
                    )
                    self.assertEqual(first.state, NodeAppInstallState.READY)
                    self.assertEqual(second.state, NodeAppInstallState.READY)

                self.assertEqual(len(first_manager.create_requests), 1)
                self.assertEqual(len(second_manager.create_requests), 1)

        asyncio.run(_run())

    def test_routes_use_sudo_app_manage_scope_and_preserve_recipe_inputs(self) -> None:
        app = FastAPI()
        service = _RouteService()
        auth = InstallerRouteAuth()
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, ...]:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return (
                    await client.get("/api/app-installer"),
                    await client.get("/api/app-installer/availability"),
                    await client.get("/api/app-installer/apps/demo"),
                    await client.get("/api/app-installer/apps/unknown"),
                    await client.get("/api/app-installer/minecraft/1.21.1/loaders/fabric"),
                    await client.post(
                        "/api/app-installer/preflight",
                        json={
                            "scope": "demo",
                            "instance_key": "alpha",
                            "friendly_name": "Demo Alpha",
                            "subfolder": "demo-alpha",
                            "steam_branch_id": "public",
                            "inputs": {"admin_password": "preflight-secret"},
                        },
                    ),
                    await client.post(
                        "/api/app-installer/jobs",
                        json={
                            "scope": "demo",
                            "instance_key": "alpha",
                            "friendly_name": "Demo Alpha",
                            "subfolder": "demo-alpha",
                            "steam_branch_id": "public",
                            "inputs": {"admin_password": "secret"},
                        },
                    ),
                    await client.get("/api/app-installer/jobs/job-1"),
                )

        with patch("node_api.app_installer_routes.audit_log") as audit:
            (
                catalog_response,
                availability_response,
                recipe_response,
                missing_recipe_response,
                loader_response,
                preflight_response,
                start_response,
                status_response,
            ) = asyncio.run(_request_routes())

        self.assertEqual(catalog_response.status_code, 200)
        self.assertEqual(availability_response.json(), service.availability().model_dump())
        self.assertEqual(recipe_response.status_code, 200)
        self.assertEqual(recipe_response.json()["scope"], "demo")
        self.assertEqual(missing_recipe_response.status_code, 404)
        self.assertEqual(loader_response.json(), {
            "game_version": "1.21.1", "loader": "fabric", "stable": ["0.20.1"], "prereleases": [],
        })
        self.assertEqual(preflight_response.status_code, 200)
        self.assertEqual(preflight_response.json()["message"], "Server setup is ready to install.")
        self.assertEqual(start_response.status_code, 200)
        self.assertEqual(status_response.status_code, 200)
        self.assertEqual(auth.access_requests, [(None, (NodeApiScope.APP_MANAGE,))] * 8)
        self.assertEqual(service.preflight_requests[0][1], 42)
        self.assertEqual(
            service.preflight_requests[0][0].inputs,
            {AppInstallInput.ADMIN_PASSWORD: "preflight-secret"},
        )
        self.assertEqual(service.start_requests[0][1], 42)
        self.assertEqual(service.start_requests[0][0].inputs, {AppInstallInput.ADMIN_PASSWORD: "secret"})
        audit.assert_called_once_with(
            "app.install_started",
            actor_user_id=42,
            node_name="node-a",
            app_scope="demo",
            instance_key="alpha",
            branch_id="public",
            job_id="job-1",
            required_level=Power_Level.sudo.name,
        )

    def test_preflight_and_start_routes_redact_invalid_secret_recipe_inputs(self) -> None:
        token = "gmod-secret-token"
        app = FastAPI()
        service = _RouteService()
        auth = InstallerRouteAuth()
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response, Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                request_payload = {
                    "scope": "gmod",
                    "instance_key": "alpha",
                    "friendly_name": "GMod Alpha",
                    "subfolder": "gmod-alpha",
                    "steam_branch_id": "public",
                }
                return (
                    await client.post(
                        "/api/app-installer/preflight",
                        json={**request_payload, "inputs": {"unsupported": token}},
                    ),
                    await client.post(
                        "/api/app-installer/preflight",
                        json={**request_payload, "inputs": token},
                    ),
                    await client.post(
                        "/api/app-installer/jobs",
                        json={**request_payload, "inputs": {"unsupported": token}},
                    ),
                    await client.post(
                        "/api/app-installer/jobs",
                        json={**request_payload, "inputs": token},
                    ),
                )

        responses = asyncio.run(_request_routes())

        for response in responses:
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"detail": "App install request is invalid."})
            self.assertNotIn(token, response.text)
        self.assertEqual(service.start_requests, [])
        self.assertEqual(service.preflight_requests, [])
        self.assertEqual(auth.access_requests, [])

    def test_cancel_route_uses_sudo_app_manage_scope(self) -> None:
        app = FastAPI()
        service = _RouteService()
        auth = InstallerRouteAuth()
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_route() -> Response:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post("/api/app-installer/jobs/job-1/cancel", json={})

        with patch("node_api.app_installer_routes.audit_log") as audit:
            response = asyncio.run(_request_route())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], NodeAppInstallState.CANCEL_REQUESTED.value)
        self.assertEqual(service.cancel_requests, [("job-1", 42)])
        self.assertEqual(auth.access_requests, [(None, (NodeApiScope.APP_MANAGE,))])
        audit.assert_called_once_with(
            "app.install_cancel_requested",
            actor_user_id=42,
            node_name="node-a",
            job_id="job-1",
            required_level=Power_Level.sudo.name,
        )

    def test_start_route_returns_bad_request_for_invalid_install_details(self) -> None:
        app = FastAPI()
        service = _RouteService()
        auth = InstallerRouteAuth()
        service.start_error = ValueError("That release channel is not available.")
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_route() -> Response:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    "/api/app-installer/jobs",
                    json={
                        "scope": "demo",
                        "instance_key": "alpha",
                        "friendly_name": "Demo Alpha",
                        "subfolder": "demo-alpha",
                        "steam_branch_id": "public",
                    },
                )

        response = asyncio.run(_request_route())

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "That release channel is not available."})
        self.assertEqual(service.start_requests, [])

    def test_start_route_returns_conflict_for_an_active_install_target(self) -> None:
        app = FastAPI()
        service = _RouteService()
        auth = InstallerRouteAuth()
        service.start_error = RuntimeError("An install is already using that folder.")
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_route() -> Response:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    "/api/app-installer/jobs",
                    json={
                        "scope": "demo",
                        "instance_key": "alpha",
                        "friendly_name": "Demo Alpha",
                        "subfolder": "demo-alpha",
                        "steam_branch_id": "public",
                    },
                )

        response = asyncio.run(_request_route())

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": "An install is already using that folder."})
        self.assertEqual(service.start_requests, [])

    def test_node_settings_routes_use_root_node_manage_scope(self) -> None:
        app = FastAPI()
        service = _NodeSettingsRouteService()
        auth = InstallerRouteAuth()
        register_node_management_routes(
            app,
            auth=Mock(wraps=auth),
            management=Mock(wraps=service),
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return (
                    await client.get("/api/app-installer-settings"),
                    await client.post("/api/app-installer-settings", json={"allowed_scopes": []}),
                )

        read_response, update_response = asyncio.run(_request_routes())

        self.assertEqual(read_response.status_code, 200)
        self.assertEqual(read_response.json()["settings"], {"allowed_scopes": ["demo"]})
        self.assertEqual(update_response.status_code, 200)
        self.assertEqual(update_response.json()["settings"], {"allowed_scopes": []})
        self.assertEqual(auth.access_requests, [(None, (NodeApiScope.NODE_MANAGE,))] * 2)
        self.assertEqual(
            service.mutation_requests,
            [(config.AppInstallerSettings(allowed_scopes=()), 42)],
        )


if __name__ == "__main__":
    unittest.main()
