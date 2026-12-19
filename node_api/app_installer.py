"""Node-local, recipe-driven app provisioning."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Protocol, cast

import config
from .app_install_models import (
    NodeAppInstallState as NodeAppInstallState,
    NodeAppInstallInputKind as NodeAppInstallInputKind,
    NodeAppInstallBranch as NodeAppInstallBranch,
    NodeAppInstallField as NodeAppInstallField,
    NodeAppInstallProfile as NodeAppInstallProfile,
    NodeAppInstallRecipe as NodeAppInstallRecipe,
    NodeAppInstallCatalog as NodeAppInstallCatalog,
    NodeAppInstallStatus as NodeAppInstallStatus,
    NodeAppInstallPreflight as NodeAppInstallPreflight,
    NodeAppInstallRequest as NodeAppInstallRequest,
    NodeFactorioCredentialSource,
    NodeFactorioCredentialSources,
    STANDARD_INSTALL_PROFILES,
    _required_text,
    _mapping_sequence,
)
from _manager import (
    ManagedApp,
    AppInstallInput,
    AppInstanceCreateRequest,
    AppInstanceCreationPlan,
    AppInstanceInstallDefaults,
    AppSteamInstallRecipe,
    AppInstallRecipe,
)
from _async_utils import run_blocking
from _security import Access_Control, Power_Level
from apps._config import AppInstallProfile, FactorioUpdateBranch, FactorioUpdateConfig, SteamUpdateConfig
from apps._installation_models import AppFactorioInstallRecipe
from apps._install_types import FactorioCredentialKind
from apps.factorio import factorio_server_settings_path
from apps.factorio.installation import FactorioInstallCredentials, factorio_install_credentials, prepare_factorio_install, read_factorio_install_credentials
from apps.sevendays.installation import (
    UNDEAD_LEGACY_RELEASE,
    cleanup_install_downloads,
    prepare_undead_legacy_install,
    validate_overhaul_archive_source,
    undead_legacy_download_cache_directory,
)
from apps._steam import cached_steam_update_branches, load_steam_update_branches, merge_steam_update_branches, steam_update_preset_for_scope
from apps._updater import (
    build_steamcmd_command,
    format_steamcmd_output,
    redact_steamcmd_output,
    resolve_steamcmd_command_prefix,
    run_steamcmd_command,
)
from .operations import (
    NodeOperationKind,
    NodeOperationProgress,
    NodeOperationRecord,
    NodeOperationResourceConflict,
    NodeOperationService,
    NodeOperationState,
)

log = logging.getLogger(__name__)

_INSTALL_LOG_LINE_MAX_LENGTH = 1_000
_SEVENDAYS_INSTALL_PROFILES: Final = (
    NodeAppInstallProfile(profile=AppInstallProfile.STANDARD, label="Vanilla"),
    NodeAppInstallProfile(
        profile=AppInstallProfile.UNDEAD_LEGACY,
        label=AppInstallProfile.UNDEAD_LEGACY.display_name,
        steam_branch_id=UNDEAD_LEGACY_RELEASE.steam_branch,
        game_version=UNDEAD_LEGACY_RELEASE.game_version,
        overhaul_version=UNDEAD_LEGACY_RELEASE.version,
    ),
)


class _InstallCancellationRequested(Exception):
    """Raised when an install reaches a cooperative cancellation boundary."""


@dataclass(frozen=True, slots=True)
class NodeAppInstallScopeOption:
    """One supported app that can be selected for node installation."""

    scope: str
    label: str

    def __post_init__(self) -> None:
        if not self.scope.strip() or not self.label.strip():
            raise ValueError("App install scope options require a scope and label.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallScopeOption":
        return cls(
            scope=_required_text(payload, "scope", label="install app scope"),
            label=_required_text(payload, "label", label="install app label"),
        )

    def to_mapping(self) -> dict[str, str]:
        return {"scope": self.scope, "label": self.label}


@dataclass(frozen=True, slots=True)
class NodeAppInstallerSettingsState:
    """The persisted node policy and its currently supported app choices."""

    node: str
    settings: config.AppInstallerSettings
    available_apps: tuple[NodeAppInstallScopeOption, ...]

    def __post_init__(self) -> None:
        if not self.node.strip():
            raise ValueError("App installer settings require a node.")
        scope_keys = tuple(option.scope.casefold() for option in self.available_apps)
        if len(set(scope_keys)) != len(scope_keys):
            raise ValueError("App installer settings must not contain duplicate app scopes.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallerSettingsState":
        raw_settings = payload.get("settings")
        if not isinstance(raw_settings, Mapping):
            raise ValueError("App installer settings are invalid.")
        return cls(
            node=_required_text(payload, "node", label="install settings node"),
            settings=config.AppInstallerSettings.model_validate(raw_settings),
            available_apps=tuple(
                NodeAppInstallScopeOption.from_mapping(app)
                for app in _mapping_sequence(payload.get("available_apps"), label="install app choices")
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "node": self.node,
            "settings": self.settings.model_dump(mode="json"),
            "available_apps": [app.to_mapping() for app in self.available_apps],
        }


@dataclass(frozen=True, slots=True)
class NodeAppInstallerSettingsMutationResult:
    node: str
    message: str
    settings: config.AppInstallerSettings

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallerSettingsMutationResult":
        raw_settings = payload.get("settings")
        if not isinstance(raw_settings, Mapping):
            raise ValueError("App installer settings mutation settings are invalid.")
        return cls(
            node=_required_text(payload, "node", label="install settings node"),
            message=_required_text(payload, "message", label="install settings message"),
            settings=config.AppInstallerSettings.model_validate(raw_settings),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "node": self.node,
            "message": self.message,
            "settings": self.settings.model_dump(mode="json"),
        }


@dataclass(frozen=True, slots=True)
class _ValidatedInstallRequest:
    """All resolved, non-mutating values needed to begin an app install."""

    recipe: AppInstallRecipe
    request: NodeAppInstallRequest
    create_request: AppInstanceCreateRequest
    plan: AppInstanceCreationPlan
    archive_source: Path | None
    factorio_credentials: FactorioInstallCredentials | None = None


class NodeAppInstallerManager(Protocol):
    """The narrow manager interface needed by the installer service."""

    @property
    def apps(self) -> Mapping[str, ManagedApp]: ...

    def get(self, name: str) -> ManagedApp: ...

    def list_install_recipes(self) -> tuple[AppInstallRecipe, ...]: ...

    def suggest_instance_install_defaults(self, *, scope: str) -> AppInstanceInstallDefaults: ...

    def prepare_instance_creation(self, request: AppInstanceCreateRequest) -> AppInstanceCreationPlan: ...

    def create_instance(self, request: AppInstanceCreateRequest) -> str: ...

    async def load_instance(self, *, scope: str, instance_key: str) -> object: ...

    def discard_unloaded_instance(self, *, scope: str, instance_key: str) -> None: ...


class NodeAppInstallScopePolicy(Protocol):
    """The node-local policy that determines which recipes may be installed."""

    def allows(self, scope: str) -> bool: ...


class NodeAppInstallerService:
    """Executes app-install operations and safely registers their app instances."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        invalidate_state_caches: Callable[[], None],
        scope_policy: Callable[[], NodeAppInstallScopePolicy] | None = None,
        require_manager: Callable[[], NodeAppInstallerManager] | None = None,
        require_acl: Callable[[], Access_Control] | None = None,
        require_available: Callable[[], None] | None = None,
        operations: NodeOperationService | None = None,
    ) -> None:
        self._node_name = node_name
        self._invalidate_state_caches = invalidate_state_caches
        self._scope_policy = scope_policy or _allow_all_install_scope_policy
        self._require_manager = require_manager
        self._require_acl = require_acl
        self._require_available = require_available
        self._operations = operations or NodeOperationService()
        self._last_download_cleanup: float | None = None

    @property
    def download_cache_directory(self) -> Path:
        return undead_legacy_download_cache_directory(root=config.DIR_OPT, node_name=self._node_name())

    async def cleanup_download_cache(self) -> None:
        now = time.monotonic()
        if self._last_download_cleanup is not None and now - self._last_download_cleanup < 60 * 60:
            return
        await run_blocking(cleanup_install_downloads, self.download_cache_directory)
        self._last_download_cleanup = now

    async def build_catalog(
        self,
        *,
        manager: NodeAppInstallerManager | None = None,
    ) -> NodeAppInstallCatalog:
        self._ensure_available()
        resolved_manager = self._resolve_manager(manager)
        return NodeAppInstallCatalog(
            node=self._node_name(),
            recipes=tuple(
                self._catalog_recipe(
                    recipe,
                    defaults=resolved_manager.suggest_instance_install_defaults(scope=recipe.scope),
                )
                for recipe in self._available_recipes(manager=resolved_manager)
            ),
        )

    async def build_recipe(
        self,
        *,
        scope: str,
        manager: NodeAppInstallerManager | None = None,
    ) -> NodeAppInstallRecipe:
        """Return one app's install recipe, discovering Steam releases when needed.

        The main catalogue intentionally avoids SteamCMD app-info discovery so
        choosing an app remains responsive. Release discovery happens only
        after the user has selected a specific app.
        """

        self._ensure_available()
        resolved_manager = self._resolve_manager(manager)
        recipe = await self._recipe_for_scope(manager=resolved_manager, scope=scope)
        return self._catalog_recipe(
            recipe,
            defaults=resolved_manager.suggest_instance_install_defaults(scope=recipe.scope),
        )

    async def preflight_install(
        self,
        *,
        actor_user_id: int,
        request: NodeAppInstallRequest,
        manager: NodeAppInstallerManager | None = None,
        acl: Access_Control | None = None,
    ) -> NodeAppInstallPreflight:
        """Validate an install target without creating a job or retaining secrets."""

        self._ensure_available()
        resolved_manager = self._resolve_manager(manager)
        await self._resolve_acl(acl).perm_check(actor_user_id, Power_Level.sudo)
        validated = await self._validated_install_request(
            manager=resolved_manager,
            request=request,
        )
        return NodeAppInstallPreflight(
            node=self._node_name(),
            scope=validated.request.scope,
            message="Server setup is ready to install.",
        )

    async def start_install(
        self,
        *,
        actor_user_id: int,
        request: NodeAppInstallRequest,
        manager: NodeAppInstallerManager | None = None,
        acl: Access_Control | None = None,
    ) -> NodeAppInstallStatus:
        self._ensure_available()
        resolved_manager = self._resolve_manager(manager)
        resolved_acl = self._resolve_acl(acl)
        await resolved_acl.perm_check(actor_user_id, Power_Level.sudo)
        validated = await self._validated_install_request(
            manager=resolved_manager,
            request=request,
        )
        secret_values = tuple(
            value
            for input_key, value in validated.request.inputs.items()
            if input_key.is_secret
        )

        directory_resource_key, instance_resource_key = self._install_resource_keys(validated.plan)
        try:
            operation = self._operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name=self._node_name(),
                subject=NodeAppInstallStatus.operation_subject(validated.plan.scope, validated.request.profile),
                requested_by_user_id=actor_user_id,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=(directory_resource_key, instance_resource_key),
            )
        except NodeOperationResourceConflict as xcp:
            if xcp.resource_key == directory_resource_key:
                raise RuntimeError("An install is already using that folder.") from xcp
            if xcp.resource_key == instance_resource_key:
                raise RuntimeError("An install is already using that instance key.") from xcp
            raise RuntimeError("An install resource is already in use.") from xcp

        job_id = operation.operation_id
        staging_directory = validated.plan.directory.with_name(
            f".{validated.plan.directory.name}.install-{job_id}"
        )
        task: asyncio.Task[None] | None = None
        try:
            task = asyncio.create_task(
                self._run_install(
                    operation_id=job_id,
                    staging_directory=staging_directory,
                    manager=resolved_manager,
                    plan=validated.plan,
                    create_request=validated.create_request,
                    recipe=validated.recipe,
                    branch_id=validated.request.branch_id,
                    factorio_credentials=validated.factorio_credentials,
                    secret_values=secret_values,
                    profile=validated.request.profile,
                    archive_source=validated.archive_source,
                ),
                name=f"app-install-{job_id}",
            )
            self._operations.track_task(
                operation_id=job_id,
                task=cast(asyncio.Task[object], task),
            )
        except Exception as xcp:
            if task is not None:
                task.cancel()
            self._operations.finish(
                operation_id=job_id,
                state=NodeOperationState.FAILED,
                summary="Install could not be started.",
                detail=type(xcp).__name__,
            )
            raise
        return self._status_from_operation(operation)

    def install_status(self, *, job_id: str) -> NodeAppInstallStatus:
        self._ensure_available()
        try:
            operation = self._operations.get(job_id)
        except LookupError as xcp:
            raise LookupError("Install job was not found.") from xcp
        return self._status_from_operation(operation)

    async def cancel_install(
        self,
        *,
        job_id: str,
        actor_user_id: int,
        acl: Access_Control | None = None,
    ) -> NodeAppInstallStatus:
        """Cancel an active install using its cancellation-safe executor path."""
        self._ensure_available()
        await self._resolve_acl(acl).perm_check(actor_user_id, Power_Level.sudo)
        try:
            operation = self._operations.get(job_id)
        except LookupError as xcp:
            raise LookupError("Install job was not found.") from xcp
        self._require_install_operation(operation)
        return self._status_from_operation(
            self._operations.hard_cancel(operation_id=operation.operation_id)
        )

    async def factorio_credential_sources(self, *, actor_user_id: int) -> NodeFactorioCredentialSources:
        """Describe saved authentication without disclosing either secret."""
        self._ensure_available()
        acl = self._resolve_acl(None)
        await acl.perm_check(actor_user_id, Power_Level.sudo)
        apps = tuple(
            (app, acl.can(actor_user_id, self._factorio_credential_copy_level(app)))
            for app in self._resolve_manager(None).apps.values() if app.scope == "factorio"
        )

        def describe() -> NodeFactorioCredentialSources:
            sources: list[NodeFactorioCredentialSource] = []
            for app, can_read in sorted(apps, key=lambda entry: entry[0].name.casefold()):
                if not can_read:
                    credentials = ()
                    reason = "Server settings read access is required to copy authentication."
                else:
                    try:
                        credentials = read_factorio_install_credentials(factorio_server_settings_path(app.directory))
                        reason = None if credentials else "No saved username and token or password."
                    except (OSError, ValueError):
                        credentials = ()
                        reason = "Saved Factorio authentication could not be read."
                sources.append(NodeFactorioCredentialSource(
                    app_name=app.name,
                    label=app.friendly,
                    username=credentials[0].username if credentials else None,
                    credential_kinds=tuple(credential.kind for credential in credentials),
                    unavailable_reason=reason,
                ))
            return NodeFactorioCredentialSources(node=self._node_name(), sources=tuple(sources))

        return await run_blocking(describe)

    async def factorio_credentials(
        self, *, actor_user_id: int, app_name: str, kind: FactorioCredentialKind,
    ) -> FactorioInstallCredentials:
        """Resolve a fresh credential snapshot for an authenticated node-to-node copy."""
        self._ensure_available()
        acl = self._resolve_acl(None)
        await acl.perm_check(actor_user_id, Power_Level.sudo)
        try:
            app = self._resolve_manager(None).get(app_name)
        except ValueError:
            raise LookupError("The source Factorio instance was not found.") from None
        if app.scope != "factorio":
            raise ValueError("Credential source must be a Factorio instance.")
        await acl.perm_check(actor_user_id, self._factorio_credential_copy_level(app))
        try:
            credentials = await run_blocking(read_factorio_install_credentials, factorio_server_settings_path(app.directory))
        except (OSError, ValueError):
            raise ValueError("Saved Factorio authentication could not be read.") from None
        for credential in credentials:
            if credential.kind == kind:
                return credential
        raise ValueError("The selected Factorio username and authentication type are no longer available.")

    @staticmethod
    def _factorio_credential_copy_level(app: ManagedApp) -> Power_Level:
        if config.FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY:
            return Power_Level.sudo
        return app.config_file_read_level_for_root("server")

    def _ensure_available(self) -> None:
        if self._require_available is not None:
            self._require_available()

    def _resolve_manager(
        self, manager: NodeAppInstallerManager | None
    ) -> NodeAppInstallerManager:
        if manager is not None:
            return manager
        if self._require_manager is None:
            raise RuntimeError("App installer manager is not configured.")
        return self._require_manager()

    def _resolve_acl(self, acl: Access_Control | None) -> Access_Control:
        if acl is not None:
            return acl
        if self._require_acl is None:
            raise RuntimeError("App installer access control is not configured.")
        return self._require_acl()

    def cancel_pending(self) -> None:
        self._operations.hard_cancel_pending(kind=NodeOperationKind.APP_INSTALL)

    async def _run_install(
        self,
        *,
        operation_id: str,
        staging_directory: Path,
        manager: NodeAppInstallerManager,
        plan: AppInstanceCreationPlan,
        create_request: AppInstanceCreateRequest,
        recipe: AppInstallRecipe,
        branch_id: str,
        factorio_credentials: FactorioInstallCredentials | None,
        secret_values: tuple[str, ...],
        profile: AppInstallProfile = AppInstallProfile.STANDARD,
        archive_source: Path | None = None,
    ) -> None:
        app_name: str | None = None
        instance_created = False
        promoted = False
        steam_update = (
            recipe.steam_update.with_selected_branch(branch_id, add_if_missing=True)
            if isinstance(recipe, AppSteamInstallRecipe) else None
        )
        try:
            operation = self._operations.begin(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Installing.",
                    phase=NodeAppInstallState.INSTALLING.value,
                    progress_percent=0.0,
                ),
            )
            self._raise_if_install_cancellation_requested(operation_id=operation_id)
            if operation.state is not NodeOperationState.RUNNING:
                return
            staging_directory.parent.mkdir(parents=True, exist_ok=True)
            staging_directory.mkdir()
            if isinstance(recipe, AppSteamInstallRecipe) and steam_update is not None:
                await self._install_steam_app(
                    operation_id=operation_id, staging_directory=staging_directory,
                    recipe=recipe, steam_update=steam_update, create_request=create_request,
                    secret_values=secret_values,
                )
                if profile is AppInstallProfile.UNDEAD_LEGACY:
                    await prepare_undead_legacy_install(
                        staging_directory,
                        cache_directory=self.download_cache_directory,
                        archive_source=archive_source,
                        report=lambda message: self._record_preparation_progress(operation_id, message),
                    )
            elif isinstance(recipe, AppFactorioInstallRecipe):
                version = await prepare_factorio_install(
                    staging_directory, branch=FactorioUpdateBranch(branch_id),
                    friendly_name=plan.friendly_name, credentials=factorio_credentials,
                    report=lambda message: self._record_preparation_progress(operation_id, message),
                )
                create_request = replace(create_request, initial_version=version, clear_template_version=False)
            else:
                raise TypeError("Unsupported app installation recipe.")

            self._raise_if_install_cancellation_requested(operation_id=operation_id)
            self._operations.update_active(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Registering app.",
                    phase=NodeAppInstallState.REGISTERING.value,
                    progress_percent=100.0,
                ),
            )
            self._raise_if_install_cancellation_requested(operation_id=operation_id)
            # This registration-and-rename sequence has no await point, so a
            # hard cancellation can only be observed before or after promotion.
            if plan.directory.exists():
                raise RuntimeError("Install folder was created while the job was running.")
            app_name = manager.create_instance(create_request)
            instance_created = True
            staging_directory.replace(plan.directory)
            promoted = True
            if self._operations.cancellation_requested(operation_id=operation_id):
                self._finish_promoted_install(
                    operation_id=operation_id,
                    app_name=app_name,
                    detail="The installer stopped before the app could be loaded.",
                )
                return
            try:
                await manager.load_instance(scope=plan.scope, instance_key=plan.instance_key)
            except Exception as xcp:
                detail = self._redact_install_detail(
                    detail=str(xcp),
                    steam_update=steam_update,
                    secret_values=secret_values,
                )
                log.warning("Installed app could not be loaded immediately: app=%s error=%s", app_name, detail)
                self._finish_promoted_install(
                    operation_id=operation_id,
                    app_name=app_name,
                    detail=detail,
                )
            else:
                self._finish_promoted_install(
                    operation_id=operation_id,
                    app_name=app_name,
                    detail=None,
                )
        except _InstallCancellationRequested:
            self._finish_cancelled_install(
                operation_id=operation_id,
                app_name=app_name,
                instance_created=instance_created,
                manager=manager,
                plan=plan,
                promoted=promoted,
            )
        except asyncio.CancelledError:
            self._finish_cancelled_install(
                operation_id=operation_id,
                app_name=app_name,
                instance_created=instance_created,
                manager=manager,
                plan=plan,
                promoted=promoted,
            )
            raise
        except Exception as xcp:
            if instance_created and not promoted:
                self._discard_incomplete_instance(manager=manager, plan=plan)
            detail = self._redact_install_detail(
                detail=str(xcp),
                steam_update=steam_update,
                secret_values=secret_values,
            )
            log.warning("App install failed: node=%s job=%s error=%s", self._node_name(), operation_id, detail)
            self._operations.finish(
                operation_id=operation_id,
                state=NodeOperationState.FAILED,
                summary="Install failed.",
                detail=detail,
            )
        finally:
            if promoted:
                self._invalidate_install_state_caches()
            try:
                if staging_directory.exists():
                    await run_blocking(shutil.rmtree, staging_directory, ignore_errors=True)
            except Exception:
                log.exception(
                    "Failed to remove app install staging directory: job=%s path=%s",
                    operation_id,
                    staging_directory,
                )

    async def _install_steam_app(
        self, *, operation_id: str, staging_directory: Path,
        recipe: AppSteamInstallRecipe, steam_update: SteamUpdateConfig,
        create_request: AppInstanceCreateRequest, secret_values: tuple[str, ...],
    ) -> None:
        branch = steam_update.selected_branch_config
        command = build_steamcmd_command(
            steam_update=steam_update,
            install_dir=staging_directory,
            branch=branch,
            validate=False,
        )
        log.info(
            "Starting app install: node=%s job=%s scope=%s branch=%s",
            self._node_name(),
            operation_id,
            recipe.scope,
            branch.branch_id,
        )
        completed = await run_steamcmd_command(
            command=command,
            cwd=staging_directory,
            on_output=lambda source, line: self._record_output(
                operation_id=operation_id,
                source=source,
                line=line,
                steam_update=steam_update,
                secret_values=secret_values,
            ),
        )
        self._raise_if_install_cancellation_requested(operation_id=operation_id)
        if not completed:
            raise RuntimeError("SteamCMD did not confirm the install.")
        if not any(staging_directory.iterdir()):
            raise RuntimeError("SteamCMD completed without installing files.")
        if recipe.post_steam_install is not None:
            self._operations.update_active(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Preparing app.",
                    phase=NodeAppInstallState.INSTALLING.value,
                    progress_percent=99.0,
                ),
            )
            await recipe.post_steam_install(staging_directory, create_request)

    @staticmethod
    def _catalog_recipe(
        recipe: AppInstallRecipe,
        *,
        defaults: AppInstanceInstallDefaults,
    ) -> NodeAppInstallRecipe:
        if isinstance(recipe, AppSteamInstallRecipe):
            selected_branch = recipe.steam_update.selected_branch
            branches = tuple(
                NodeAppInstallBranch(branch_id=branch.branch_id, label=branch.display_label)
                for branch in recipe.steam_update.branches
            )
        elif isinstance(recipe, AppFactorioInstallRecipe):
            selected_branch = recipe.factorio_update.selected_branch.value
            branches = tuple(NodeAppInstallBranch(branch_id=branch.value, label=branch.display_label) for branch in FactorioUpdateBranch)
        else:
            raise TypeError("Unsupported app installation recipe.")
        return NodeAppInstallRecipe(
            scope=recipe.scope,
            label=recipe.label,
            default_port=recipe.default_port,
            default_branch_id=selected_branch,
            default_instance_key=defaults.instance_key,
            default_subfolder=defaults.subfolder,
            branches=branches,
            fields=tuple(
                NodeAppInstallField(
                    key=install_input,
                    label=install_input.label,
                    help_text=install_input.help_text,
                    action_label=install_input.action_label,
                    action_url=install_input.action_url,
                    game_server_login_token_app_id=(
                        recipe.game_server_login_token_app_id
                        if install_input is AppInstallInput.GAME_SERVER_LOGIN_TOKEN
                        else None
                    ),
                    kind=(
                        NodeAppInstallInputKind.PASSWORD
                        if install_input.is_secret
                        else NodeAppInstallInputKind.TEXT
                    ),
                    required=install_input.required,
                )
                for install_input in recipe.inputs
            ),
            profiles=(
                _SEVENDAYS_INSTALL_PROFILES
                if recipe.scope == AppInstallProfile.UNDEAD_LEGACY.base_scope
                else STANDARD_INSTALL_PROFILES
            ),
        )

    def _record_preparation_progress(self, operation_id: str, message: str) -> None:
        self._record_install_progress(
            operation=self._operations.get(operation_id),
            progress=NodeOperationProgress(summary=message, phase=NodeAppInstallState.INSTALLING.value),
            log_line=message,
        )

    def _record_install_progress(
        self,
        *,
        operation: NodeOperationRecord,
        progress: NodeOperationProgress,
        log_line: str,
    ) -> None:
        if not operation.active:
            return
        if operation.state is NodeOperationState.CANCEL_REQUESTED:
            self._operations.append_log(operation_id=operation.operation_id, log_line=log_line)
            return
        self._operations.update_active(operation_id=operation.operation_id, progress=progress, log_line=log_line)

    def _available_recipes(self, *, manager: NodeAppInstallerManager) -> tuple[AppInstallRecipe, ...]:
        """Return recipes allowed by the node policy without SteamCMD discovery."""

        recipes = manager.list_install_recipes()
        policy = self._scope_policy()
        return tuple(recipe for recipe in recipes if policy.allows(recipe.scope))

    async def _recipe_for_scope(
        self, *, manager: NodeAppInstallerManager, scope: str, discover_branches: bool = True,
    ) -> AppInstallRecipe:
        scope_key = scope.strip().casefold()
        for recipe in self._available_recipes(manager=manager):
            if recipe.scope.casefold() == scope_key:
                return await self._with_discovered_branches(recipe) if discover_branches and isinstance(recipe, AppSteamInstallRecipe) else recipe
        raise ValueError("That app is not available for installation.")

    async def _validated_install_request(
        self,
        *,
        manager: NodeAppInstallerManager,
        request: NodeAppInstallRequest,
    ) -> _ValidatedInstallRequest:
        """Resolve and validate all non-mutating install inputs once."""

        recipe = await self._recipe_for_scope(
            manager=manager, scope=request.scope, discover_branches=request.profile is AppInstallProfile.STANDARD,
        )
        if request.profile is AppInstallProfile.UNDEAD_LEGACY:
            if recipe.scope != request.profile.base_scope:
                raise ValueError("Undead Legacy is only supported for fresh 7D2D instances.")
            if request.branch_id != UNDEAD_LEGACY_RELEASE.steam_branch:
                raise ValueError(f"Undead Legacy {UNDEAD_LEGACY_RELEASE.version} requires game {UNDEAD_LEGACY_RELEASE.game_version}.")
            archive_source = await run_blocking(validate_overhaul_archive_source, request.archive_source)
            branch_id = UNDEAD_LEGACY_RELEASE.steam_branch
        else:
            archive_source = None
            if request.archive_source:
                raise ValueError("An overhaul archive requires the Undead Legacy installation profile.")
            branch_id = self._recipe_branch(recipe=recipe, branch_id=request.branch_id)
        normalised_request = request.model_copy(
            update={"scope": recipe.scope, "branch_id": branch_id}
        )
        self._validate_recipe_inputs(recipe=recipe, inputs=normalised_request.inputs)
        credentials = None
        if isinstance(recipe, AppFactorioInstallRecipe):
            credentials = factorio_install_credentials(public_listing=request.public_listing, inputs=request.inputs)
        elif request.public_listing:
            raise ValueError("Public listing setup is only supported by Factorio.")
        create_request = self._create_request(normalised_request)
        plan = manager.prepare_instance_creation(create_request)
        if plan.directory.exists():
            raise ValueError("Install folder already exists.")
        return _ValidatedInstallRequest(
            recipe=recipe,
            request=normalised_request,
            create_request=create_request,
            plan=plan,
            archive_source=archive_source,
            factorio_credentials=credentials,
        )

    @staticmethod
    async def _with_discovered_branches(recipe: AppSteamInstallRecipe) -> AppSteamInstallRecipe:
        preset = steam_update_preset_for_scope(recipe.scope)
        if preset is None:
            return recipe
        working_directory = config.DIR_LOG / "steamcmd-app-info"
        try:
            discovered_branches = await load_steam_update_branches(
                recipe.steam_update,
                command_prefix=resolve_steamcmd_command_prefix(recipe.steam_update),
                working_directory=working_directory,
            )
        except Exception as xcp:
            discovered_branches = cached_steam_update_branches(recipe.steam_update.app_id, allow_stale=True) or ()
            log.warning(
                "Unable to discover Steam install branches: scope=%s app_id=%s error=%s",
                recipe.scope,
                recipe.steam_update.app_id,
                xcp,
            )
        branches = merge_steam_update_branches(discovered_branches, recipe.steam_update.branches)
        steam_update = recipe.steam_update.model_copy(update={"branches": branches})
        return replace(recipe, steam_update=preset.normalise_config(steam_update))

    @staticmethod
    def _recipe_branch(*, recipe: AppInstallRecipe, branch_id: str) -> str:
        try:
            if isinstance(recipe, AppSteamInstallRecipe):
                return recipe.steam_update.branch(branch_id).branch_id
            if isinstance(recipe, AppFactorioInstallRecipe):
                return recipe.factorio_update.branch(branch_id).value
            raise TypeError("Unsupported app installation recipe.")
        except ValueError as xcp:
            raise ValueError("That release channel is not available.") from xcp

    @staticmethod
    def _create_request(request: NodeAppInstallRequest) -> AppInstanceCreateRequest:
        factorio_branch = FactorioUpdateBranch(request.branch_id) if request.scope == "factorio" else None
        return AppInstanceCreateRequest(
            scope=request.scope,
            instance_key=request.instance_key,
            friendly_name=request.friendly_name,
            subfolder=request.subfolder,
            port=request.port,
            admin_password=request.inputs.get(AppInstallInput.ADMIN_PASSWORD),
            steam_game_server_login_token=request.inputs.get(AppInstallInput.GAME_SERVER_LOGIN_TOKEN),
            steam_branch=request.branch_id if factorio_branch is None else None,
            factorio_update=(
                FactorioUpdateConfig(selected_branch=factorio_branch, installed_branch=factorio_branch)
                if factorio_branch is not None else None
            ),
            clear_template_version=True,
        )

    @staticmethod
    def _validate_recipe_inputs(
        *,
        recipe: AppInstallRecipe,
        inputs: Mapping[AppInstallInput, str],
    ) -> None:
        supported_inputs = frozenset(recipe.inputs)
        unsupported_inputs = tuple(input_key for input_key in inputs if input_key not in supported_inputs)
        if unsupported_inputs:
            raise ValueError("An install detail is not supported by that app.")
        for input_key in recipe.inputs:
            if input_key.required and input_key not in inputs:
                raise ValueError(f"{input_key.label} is required.")

    def _record_output(
        self,
        *,
        operation_id: str,
        source: str,
        line: str,
        steam_update: SteamUpdateConfig,
        secret_values: tuple[str, ...],
    ) -> None:
        output = format_steamcmd_output(
            redact_steamcmd_output(
                text=line,
                steam_update=steam_update,
                additional_secrets=secret_values,
            )
        )
        if not output.text:
            return
        log_line = f"{source}: {output.text[:_INSTALL_LOG_LINE_MAX_LENGTH]}"
        try:
            operation = self._operations.get(operation_id)
        except LookupError:
            return
        summary = operation.summary
        progress_percent = operation.progress_percent
        if output.phase is not None:
            progress_percent = output.progress_percent
            summary = output.text
        self._record_install_progress(
            operation=operation,
            progress=NodeOperationProgress(
                summary=summary,
                phase=operation.phase,
                detail=output.text,
                progress_percent=progress_percent,
            ),
            log_line=log_line,
        )

    @staticmethod
    def _redact_install_detail(
        *,
        detail: str,
        steam_update: SteamUpdateConfig | None,
        secret_values: tuple[str, ...],
    ) -> str:
        return redact_steamcmd_output(
            text=detail,
            steam_update=steam_update,
            additional_secrets=secret_values,
        )

    @staticmethod
    def _install_resource_keys(plan: AppInstanceCreationPlan) -> tuple[str, str]:
        directory = plan.directory.resolve(strict=False)
        directory_resource_key = f"app-install-directory:{directory}"
        instance_resource_key = (
            f"app-install-instance:{plan.scope.casefold()}:{plan.instance_key.casefold()}"
        )
        return directory_resource_key, instance_resource_key

    @staticmethod
    def _require_install_operation(operation: NodeOperationRecord) -> None:
        if operation.kind is not NodeOperationKind.APP_INSTALL:
            raise LookupError("Install job was not found.")

    @classmethod
    def _status_from_operation(cls, operation: NodeOperationRecord) -> NodeAppInstallStatus:
        return NodeAppInstallStatus.from_operation(operation)

    def _finish_promoted_install(
        self,
        *,
        operation_id: str,
        app_name: str | None,
        detail: str | None,
    ) -> None:
        self._operations.finish(
            operation_id=operation_id,
            state=NodeOperationState.SUCCEEDED,
            summary=(
                "Installed."
                if detail is None
                else "Installed. Restart to load it."
            ),
            detail=detail,
            result_reference=app_name,
            progress_percent=100.0,
        )

    def _finish_cancelled_install(
        self,
        *,
        operation_id: str,
        app_name: str | None,
        instance_created: bool,
        manager: NodeAppInstallerManager,
        plan: AppInstanceCreationPlan,
        promoted: bool,
    ) -> None:
        if promoted:
            self._finish_promoted_install(
                operation_id=operation_id,
                app_name=app_name,
                detail="The installer stopped before the app could be loaded.",
            )
            return
        if instance_created and not self._discard_incomplete_instance(
            manager=manager, plan=plan
        ):
            self._operations.finish(
                operation_id=operation_id,
                state=NodeOperationState.FAILED,
                summary="Install cleanup failed.",
                detail="The incomplete app instance could not be discarded.",
            )
            return
        self._operations.finish(
            operation_id=operation_id,
            state=NodeOperationState.CANCELLED,
            summary="Install stopped.",
            detail=None,
        )

    def _raise_if_install_cancellation_requested(self, *, operation_id: str) -> None:
        if self._operations.cancellation_requested(operation_id=operation_id):
            raise _InstallCancellationRequested

    @staticmethod
    def _discard_incomplete_instance(
        *,
        manager: NodeAppInstallerManager,
        plan: AppInstanceCreationPlan,
    ) -> bool:
        try:
            manager.discard_unloaded_instance(
                scope=plan.scope,
                instance_key=plan.instance_key,
            )
        except Exception:
            log.exception(
                "Failed to discard incomplete app instance: scope=%s key=%s",
                plan.scope,
                plan.instance_key,
            )
            return False
        return True

    def _invalidate_install_state_caches(self) -> None:
        try:
            self._invalidate_state_caches()
        except Exception:
            log.exception("Failed to invalidate state caches after app install: node=%s", self._node_name())


class _AllowAllInstallScopePolicy:
    def allows(self, scope: str) -> bool:
        del scope
        return True


_ALLOW_ALL_INSTALL_SCOPE_POLICY = _AllowAllInstallScopePolicy()


def _allow_all_install_scope_policy() -> NodeAppInstallScopePolicy:
    return _ALLOW_ALL_INSTALL_SCOPE_POLICY


__all__: tuple[str, ...] = (
    "NodeAppInstallBranch",
    "NodeAppInstallCatalog",
    "NodeAppInstallField",
    "NodeAppInstallInputKind",
    "NodeAppInstallPreflight",
    "NodeAppInstallRecipe",
    "NodeAppInstallRequest",
    "NodeAppInstallScopeOption",
    "NodeAppInstallerService",
    "NodeAppInstallerSettingsMutationResult",
    "NodeAppInstallerSettingsState",
    "NodeAppInstallState",
    "NodeAppInstallStatus",
)
