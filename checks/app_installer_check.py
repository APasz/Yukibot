from __future__ import annotations

import asyncio
import logging
import unittest
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient, Response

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
from apps._install_types import FactorioCredentialKind
from apps.factorio.installation import FactorioInstallCredentials
from apps.sevendays.installation import UNDEAD_LEGACY_RELEASE
from node_api.app_installer import (
    NodeAppInstallCatalog,
    NodeAppInstallBranch,
    NodeAppInstallField,
    NodeAppInstallPreflight,
    NodeAppInstallProfile,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallScopeOption,
    NodeAppInstallerService,
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppInstallState,
    NodeAppInstallStatus,
)
from node_api.app_install_models import NodeFactorioCredentialSources
from node_api.app_installer_routes import register_app_installer_routes
from node_api.node_routes import register_node_management_routes
from node_api.operations import (
    NodeOperationKind,
    NodeOperationProgress,
    NodeOperationService,
    NodeOperationState,
)
from node_api.request_auth import NodeRequestContext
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

    async def factorio_credential_sources(self, *, actor_user_id: int) -> NodeFactorioCredentialSources:
        return NodeFactorioCredentialSources(node=self.node_name, sources=())

    async def factorio_credentials(
        self, *, actor_user_id: int, app_name: str, kind: FactorioCredentialKind,
    ) -> FactorioInstallCredentials:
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


class _RouteAuth:
    node_name = "node-a"

    def __init__(self) -> None:
        self.access_requests: list[tuple[str | None, tuple[NodeApiScope, ...]]] = []

    def require_access(
        self,
        request: Request,
        access_token: str | None,
        *,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext:
        del request, access_token
        self.access_requests.append((app_name, scopes))
        return NodeRequestContext(grant=None)

    def require_actor(self, context: NodeRequestContext) -> NodeRequestContext:
        return replace(context, actor_user_id=42)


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


class AppInstallerCheck(unittest.TestCase):
    def test_overhaul_progress_retains_cancellation_and_writes_each_log_once(self) -> None:
        operations = NodeOperationService()
        service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock(), operations=operations)
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL, node_name="node-a", subject="sevendays", requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        operations.begin(operation_id=operation.operation_id, progress=NodeOperationProgress(summary="Installing."))
        before_revision = operations.get(operation.operation_id).detail_revision
        service._record_preparation_progress(operation.operation_id, "Downloading Undead Legacy.")
        running = operations.get(operation.operation_id)
        legacy = NodeAppInstallStatus.from_operation(running)
        self.assertIs(legacy.profile, AppInstallProfile.STANDARD)
        payload = legacy.to_mapping()
        del payload["profile"]
        self.assertEqual(NodeAppInstallStatus.from_mapping(payload), legacy)
        self.assertEqual(running.summary, "Downloading Undead Legacy.")
        self.assertEqual(running.log_lines, ("Downloading Undead Legacy.",))
        self.assertEqual(running.detail_revision, before_revision + 1)
        cancelled = operations.request_cancellation(operation_id=operation.operation_id)
        service._record_preparation_progress(operation.operation_id, "Reusing a cached Undead Legacy archive.")
        after = operations.get(operation.operation_id)
        self.assertEqual(after.state, NodeOperationState.CANCEL_REQUESTED)
        self.assertEqual((after.summary, after.detail, after.phase), (cancelled.summary, cancelled.detail, cancelled.phase))
        self.assertEqual(after.log_lines[-1], "Reusing a cached Undead Legacy archive.")

    def test_install_progress_is_readable_in_status_and_persisted_logs(self) -> None:
        with TemporaryDirectory() as temporary, ExitStack() as stack:
            database_path = Path(temporary) / "operations.sqlite3"
            operations = NodeOperationService(database_path=database_path)
            stack.callback(operations.close)
            service = NodeAppInstallerService(
                node_name=lambda: "node-a", invalidate_state_caches=Mock(), operations=operations
            )
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="Demo app",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )
            operations.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(summary="Installing.", phase="installing"),
            )
            steam_update = SteamUpdateConfig(app_id=123)
            service._record_output(
                operation_id=operation.operation_id,
                source="stdout",
                line="\x1b[0mUpdate state (0x61) downloading, progress: 16.83 (2847540397 / 16916605506)",
                steam_update=steam_update,
                secret_values=("admin-secret",),
            )
            status = service.install_status(job_id=operation.operation_id)
            self.assertEqual(status.summary, "Downloading game files — 16.8% (2.65 GiB of 15.75 GiB)")
            self.assertEqual(status.detail, status.summary)
            self.assertEqual(status.progress_percent, 16.83)
            self.assertEqual(status.log_lines[-1], f"stdout: {status.summary}")
            operations.request_cancellation(operation_id=operation.operation_id)
            service._record_output(
                operation_id=operation.operation_id,
                source="stderr",
                line="\x1b[31mWarning: retrying admin-\x1b[0msecret\x07",
                steam_update=steam_update,
                secret_values=("admin-secret",),
            )
            self.assertEqual(operations.get(operation.operation_id).state, NodeOperationState.CANCEL_REQUESTED)
            with closing(NodeOperationService(database_path=database_path)) as reopened:
                persisted = reopened.get(operation.operation_id)
            self.assertEqual(persisted.log_lines[-1], "stderr: Warning: retrying ******")
            self.assertEqual(persisted.log_lines[-2], f"stdout: {status.summary}")

    def test_download_cache_cleanup_runs_immediately_then_hourly(self) -> None:
        async def run() -> None:
            service = NodeAppInstallerService(node_name=lambda: "node-a", invalidate_state_caches=Mock())
            cleanup = AsyncMock()
            with (
                patch("node_api.app_installer.time", new=Mock(monotonic=Mock(side_effect=(0.0, 1.0, 3600.0)))),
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
                started = asyncio.Event()
                cached: Path | None = None

                async def steamcmd(*, command: list[str], cwd: Path, on_output: object = None) -> bool:
                    del on_output
                    self.assertIn(UNDEAD_LEGACY_RELEASE.steam_branch, command)
                    (cwd / "game.bin").write_bytes(b"game")
                    return True

                async def overhaul(directory: Path, *, cache_directory: Path, archive_source: Path | None, report: Callable[[str], None]) -> None:
                    nonlocal cached
                    self.assertEqual(manager.create_requests, [])
                    self.assertIsNone(archive_source)
                    self.assertTrue((directory / "game.bin").exists())
                    cache_directory.mkdir(parents=True)
                    cached = cache_directory / "reusable.zip"
                    cached.write_bytes(b"archive")
                    report("Preparing overhaul.")
                    started.set()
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
                    await asyncio.wait_for(started.wait(), timeout=2)
                    if expected is NodeAppInstallState.CANCELLED:
                        await service.cancel_install(job_id=queued.job_id, actor_user_id=42, acl=acl)
                    for _ in range(200):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running and not tuple(root.glob(".*.install-*")):
                            break
                        await asyncio.sleep(0.01)
                    else:
                        self.fail("Overhaul installation did not finish cleanup.")
                self.assertEqual(status.state, expected)
                self.assertEqual(status.scope, "sevendays")
                self.assertIs(status.profile, AppInstallProfile.UNDEAD_LEGACY)
                self.assertEqual(NodeAppInstallStatus.from_mapping(status.to_mapping()), status)
                self.assertIsNotNone(cached)
                assert cached is not None
                self.assertTrue(cached.exists())
                self.assertEqual(manager.plan.directory.exists(), expected is NodeAppInstallState.READY)
                self.assertEqual(len(manager.create_requests), int(expected is NodeAppInstallState.READY))
                self.assertEqual(manager.loaded_instances, [("sevendays", "alpha")] if expected is NodeAppInstallState.READY else [])
        for expected in (NodeAppInstallState.READY, NodeAppInstallState.FAILED, NodeAppInstallState.CANCELLED):
            with self.subTest(expected=expected):
                asyncio.run(run(expected))

    def test_completed_install_operations_have_bounded_history(self) -> None:
        next_timestamp = 1

        def _now() -> int:
            nonlocal next_timestamp
            current_timestamp = next_timestamp
            next_timestamp += 1
            return current_timestamp

        operations = NodeOperationService(completed_history_limit=2, now_unix_ms=_now)
        operation_ids: list[str] = []
        for index in range(3):
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=(f"install-{index}",),
            )
            operation_ids.append(operation.operation_id)
            operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.FAILED,
                summary="Install failed.",
            )

        self.assertEqual(
            tuple(record.operation_id for record in operations.list_records(kind=NodeOperationKind.APP_INSTALL)),
            tuple(reversed(operation_ids[1:])),
        )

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
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                self.assertEqual(
                    service._operations.list_records(kind=NodeOperationKind.APP_INSTALL),
                    (),
                )
                acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)

        asyncio.run(_run())

    def test_install_stages_files_then_registers_and_loads_instance(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                    for _ in range(20):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Install task did not finish.")

                status = service.install_status(job_id=queued.job_id)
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
                acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_missing_recipe_input_fails_before_starting_a_job(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock()
                acl.perm_check = AsyncMock()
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

    def test_task_tracking_failure_does_not_start_an_install(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock()
                acl.perm_check = AsyncMock()
                operations = NodeOperationService()
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=Mock(),
                    operations=operations,
                )
                request = NodeAppInstallRequest(
                    scope="demo",
                    instance_key="alpha",
                    friendly_name="Demo Alpha",
                    subfolder="demo-alpha",
                    branch_id="public",
                    inputs={AppInstallInput.ADMIN_PASSWORD: "secret"},
                )
                steamcmd_started = False

                async def _fake_steamcmd(
                    *, command: list[str], cwd: Path, on_output: object = None
                ) -> bool:
                    nonlocal steamcmd_started
                    del command, cwd, on_output
                    steamcmd_started = True
                    return True

                with (
                    patch.object(
                        operations,
                        "track_task",
                        side_effect=RuntimeError("tracking failed"),
                    ),
                    patch(
                        "node_api.app_installer.run_steamcmd_command",
                        new=_fake_steamcmd,
                    ),
                    self.assertRaisesRegex(RuntimeError, "tracking failed"),
                ):
                    await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )

                await asyncio.sleep(0)
                records = operations.list_records(kind=NodeOperationKind.APP_INSTALL)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].state, NodeOperationState.FAILED)
                self.assertFalse(steamcmd_started)
                self.assertEqual(manager.create_requests, [])
                self.assertFalse(manager.plan.directory.exists())

        asyncio.run(_run())

    def test_failed_install_redacts_steam_and_recipe_secrets(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir, ExitStack() as stack:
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
                acl = Mock()
                acl.perm_check = AsyncMock()
                database_path = Path(temp_dir) / "operations.sqlite3"
                operations = NodeOperationService(database_path=database_path)
                stack.callback(operations.close)
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=Mock(),
                    operations=operations,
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
                        on_output("stdout", "steam-secret beta-secret admin-secret")
                    raise RuntimeError("steam-secret beta-secret admin-secret")

                with patch("node_api.app_installer.run_steamcmd_command", new=_failed_steamcmd):
                    queued = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    for _ in range(20):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Install task did not finish.")

                status = service.install_status(job_id=queued.job_id)
                self.assertEqual(status.state, NodeAppInstallState.FAILED)
                self.assertEqual(status.detail, "****** ****** ******")
                with closing(NodeOperationService(database_path=database_path)) as reopened:
                    persisted = reopened.get(queued.job_id)
                persisted_text = "\n".join(
                    (persisted.detail or "", *persisted.log_lines)
                )
                for secret in ("steam-secret", "beta-secret", "admin-secret"):
                    self.assertNotIn(secret, persisted_text)

        asyncio.run(_run())

    def test_cleanup_failure_releases_the_install_reservation(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                manager = _InstallerManager(root=Path(temp_dir))
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                    for _ in range(20):
                        if not service.install_status(job_id=first.job_id).running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Install task did not finish.")

                    second = await service.start_install(
                        manager=manager,
                        acl=acl,
                        actor_user_id=42,
                        request=request,
                    )
                    for _ in range(20):
                        if not service.install_status(job_id=second.job_id).running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Second install task did not finish.")

        asyncio.run(_run())

    def test_cancelled_install_after_promotion_invalidates_state_caches(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                    for _ in range(20):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Cancelled install task did not finish.")

                status = service.install_status(job_id=queued.job_id)
                self.assertEqual(status.state, NodeAppInstallState.READY)
                self.assertEqual(status.summary, "Installed. Restart to load it.")
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_hard_cancellation_during_registration_keeps_the_promoted_install(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock()
                acl.perm_check = AsyncMock()
                invalidated = Mock()
                operations = NodeOperationService()
                service = NodeAppInstallerService(
                    node_name=lambda: "node-a",
                    invalidate_state_caches=invalidated,
                    operations=operations,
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
                operation_id: str | None = None

                def _request_hard_cancellation(
                    create_request: AppInstanceCreateRequest,
                ) -> None:
                    del create_request
                    assert operation_id is not None
                    operations.hard_cancel(operation_id=operation_id)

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
                    operation_id = queued.job_id
                    await steamcmd_started.wait()
                    allow_steamcmd_to_finish.set()
                    for _ in range(20):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Cancelled install task did not finish.")

                status = service.install_status(job_id=queued.job_id)
                self.assertEqual(status.state, NodeAppInstallState.READY)
                self.assertEqual(status.summary, "Installed. Restart to load it.")
                self.assertTrue((root / "demo-alpha" / "installed.txt").is_file())
                self.assertEqual(manager.discarded_instances, [])
                invalidated.assert_called_once_with()

        asyncio.run(_run())

    def test_cancel_install_records_a_cancellable_operation(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                manager = _InstallerManager(root=root)
                acl = Mock()
                acl.perm_check = AsyncMock()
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
                staging_cleanup_finished = asyncio.Event()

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
                    try:
                        return function(*args, **kwargs)
                    finally:
                        staging_cleanup_finished.set()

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
                    for _ in range(20):
                        status = service.install_status(job_id=queued.job_id)
                        if not status.running:
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Cancelled install task did not finish.")
                    await asyncio.wait_for(staging_cleanup_finished.wait(), timeout=1)

                status = service.install_status(job_id=queued.job_id)
                self.assertEqual(status.state, NodeAppInstallState.CANCELLED)
                self.assertFalse(
                    (root / f".demo-alpha.install-{queued.job_id}").exists()
                )
                self.assertEqual(acl.perm_check.await_count, 2)

        asyncio.run(_run())

    def test_durable_operation_recovery_is_exposed_as_an_interrupted_install(self) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            first_operations = NodeOperationService(database_path=database_path)
            stack.callback(first_operations.close)
            operation = first_operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            first_operations.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(summary="Installing.", phase="installing"),
            )
            recovered_operations = NodeOperationService(database_path=database_path)
            stack.callback(recovered_operations.close)
            service = NodeAppInstallerService(
                node_name=lambda: "node-a",
                invalidate_state_caches=Mock(),
                operations=recovered_operations,
            )

            status = service.install_status(job_id=operation.operation_id)

        self.assertEqual(status.state, NodeAppInstallState.INTERRUPTED)
        self.assertEqual(status.summary, "Interrupted by a node restart.")

    def test_install_status_uses_the_operation_start_time(self) -> None:
        timestamps = iter((1_000, 2_000))
        operations = NodeOperationService(now_unix_ms=lambda: next(timestamps))
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        operations.begin(
            operation_id=operation.operation_id,
            progress=NodeOperationProgress(summary="Installing."),
        )
        service = NodeAppInstallerService(
            node_name=lambda: "node-a",
            invalidate_state_caches=Mock(),
            operations=operations,
        )

        status = service.install_status(job_id=operation.operation_id)

        self.assertEqual(status.started_at_unix_ms, 2_000)

    def test_concurrent_installs_allow_the_same_default_port(self) -> None:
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
                acl = Mock()
                acl.perm_check = AsyncMock()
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

                with patch("node_api.app_installer.run_steamcmd_command", new=_blocked_steamcmd):
                    queued = await service.start_install(
                        manager=first_manager,
                        acl=acl,
                        actor_user_id=42,
                        request=first_request,
                    )
                    second_queued = await service.start_install(
                        manager=second_manager,
                        acl=acl,
                        actor_user_id=42,
                        request=second_request,
                    )
                    await both_steamcmd_started.wait()
                    allow_steamcmd_finish.set()
                    for _ in range(20):
                        statuses = (
                            service.install_status(job_id=queued.job_id),
                            service.install_status(job_id=second_queued.job_id),
                        )
                        if not any(status.running for status in statuses):
                            break
                        await asyncio.sleep(0)
                    else:
                        self.fail("Install task did not finish.")

                self.assertEqual(len(first_manager.create_requests), 1)
                self.assertEqual(len(second_manager.create_requests), 1)

        asyncio.run(_run())

    def test_routes_use_sudo_app_manage_scope_and_preserve_recipe_inputs(self) -> None:
        app = FastAPI()
        service = _RouteService()
        auth = _RouteAuth()
        register_app_installer_routes(
            app,
            auth=auth,
            installer=service,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(status_code=status_code, detail=detail),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response, Response, Response, Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return (
                    await client.get("/api/app-installer"),
                    await client.get("/api/app-installer/apps/demo"),
                    await client.get("/api/app-installer/apps/unknown"),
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
                recipe_response,
                missing_recipe_response,
                preflight_response,
                start_response,
                status_response,
            ) = asyncio.run(_request_routes())

        self.assertEqual(catalog_response.status_code, 200)
        self.assertEqual(recipe_response.status_code, 200)
        self.assertEqual(recipe_response.json()["scope"], "demo")
        self.assertEqual(missing_recipe_response.status_code, 404)
        self.assertEqual(preflight_response.status_code, 200)
        self.assertEqual(preflight_response.json()["message"], "Server setup is ready to install.")
        self.assertEqual(start_response.status_code, 200)
        self.assertEqual(status_response.status_code, 200)
        self.assertEqual(auth.access_requests, [(None, (NodeApiScope.APP_MANAGE,))] * 6)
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
        auth = _RouteAuth()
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
        auth = _RouteAuth()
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
        auth = _RouteAuth()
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
        auth = _RouteAuth()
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
        auth = _RouteAuth()
        register_node_management_routes(
            app,
            auth=cast(Any, auth),
            management=cast(Any, service),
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
