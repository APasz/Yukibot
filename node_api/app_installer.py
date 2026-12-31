"""Node-local, recipe-driven app provisioning."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from threading import Lock
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Protocol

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
    InstallAvailability,
    NodeCredentialSource,
    NodeCredentialSources,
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
from _async_utils import run_blocking, wait_with_deferred_cancellation
from _security import Access_Control, Power_Level
from apps._config import AppInstallProfile, FactorioUpdateBranch, FactorioUpdateConfig, SteamUpdateConfig
from apps._installation_models import AppFactorioInstallRecipe, AppNativeInstallRecipe
from apps._install_types import CredentialScope, InstallCredentialKind, InstallableLoader, MinecraftLoaderCatalog
from apps.beammp.configuration import BeamMPAuthKey, read_beammp_credentials, validate_auth_key
from apps.factorio import factorio_server_settings_path
from apps.factorio.installation import FactorioInstallCredentials, factorio_install_credentials, prepare_factorio_install, read_factorio_install_credentials
from apps.minecraft import loaders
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
from .background import BackgroundJob

type _InstallJob = BackgroundJob[NodeAppInstallStatus]

_INSTALL_LOG_LINES = 100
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
    """Run one installation at a time on this node and retain its latest status."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        invalidate_state_caches: Callable[[], None],
        scope_policy: Callable[[], NodeAppInstallScopePolicy] | None = None,
        require_manager: Callable[[], NodeAppInstallerManager] | None = None,
        require_acl: Callable[[], Access_Control] | None = None,
        require_available: Callable[[], None] | None = None,
    ) -> None:
        self._node_name = node_name
        self._invalidate_state_caches = invalidate_state_caches
        self._scope_policy = scope_policy or _allow_all_install_scope_policy
        self._require_manager = require_manager
        self._require_acl = require_acl
        self._require_available = require_available
        self._install_lock = Lock()
        self._job: _InstallJob | None = None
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
        """Return one app's install recipe, discovering publisher releases when needed.

        The main catalogue intentionally avoids network discovery so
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

    async def minecraft_loaders(self, game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
        self._ensure_available()
        recipe = await self._recipe_for_scope(manager=self._resolve_manager(None), scope="minecraft")
        return await loaders.loader_catalog(self._recipe_branch(recipe=recipe, branch_id=game_version), loader)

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
            preflight=True,
        )
        return NodeAppInstallPreflight(
            node=self._node_name(),
            scope=validated.request.scope,
            message="Server setup is ready to install.",
        )

    def _require_install_idle(self) -> None:
        if self._job is not None and not self._job.task.done():
            raise RuntimeError("Another install is already running on this node.")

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
        self._require_install_idle()
        validated = await self._validated_install_request(
            manager=resolved_manager,
            request=request,
        )
        job_id = uuid.uuid4().hex
        minecraft = validated.request.minecraft
        queued = NodeAppInstallStatus(
            job_id=job_id, node=self._node_name(), scope=validated.plan.scope,
            profile=validated.request.profile, state=NodeAppInstallState.QUEUED, summary="Queued.",
            minecraft_loader=minecraft.mod_loader.loader if minecraft and minecraft.mod_loader else None,
        )
        with self._install_lock:
            # Validation can yield while another request takes the slot.
            self._require_install_idle()
            self._job = BackgroundJob(
                queued,
                lambda job: self._run_install(job, resolved_manager, validated),
                name=f"app-install-{job_id}",
            )
        return queued

    def availability(self) -> InstallAvailability:
        status = self.current_install()
        return InstallAvailability(
            node=self._node_name(), job_id=status.job_id if status else None,
            blocked=status is not None and status.running,
        )

    def current_install(self) -> NodeAppInstallStatus | None:
        """Return the active or most recently completed install on this node."""
        self._ensure_available()
        job = self._job
        return job.status if job is not None else None

    def install_status(self, *, job_id: str) -> NodeAppInstallStatus:
        status = self.current_install()
        if status is None or status.job_id != job_id:
            raise LookupError("Install job was not found.")
        return status

    async def cancel_install(
        self, *, job_id: str, actor_user_id: int, acl: Access_Control | None = None,
    ) -> NodeAppInstallStatus:
        self._ensure_available()
        await self._resolve_acl(acl).perm_check(actor_user_id, Power_Level.sudo)
        with self._install_lock:
            job = self._job
            if job is None or job.status.job_id != job_id:
                raise LookupError("Install job was not found.")
            self._cancel(job)
            return job.status

    @staticmethod
    def _cancel(job: _InstallJob) -> None:
        if job.status.running and job.status.state is not NodeAppInstallState.CANCEL_REQUESTED:
            job.status = replace(job.status, state=NodeAppInstallState.CANCEL_REQUESTED, summary="Cancellation requested.")
            job.interrupt()

    @staticmethod
    def _read_credentials(scope: CredentialScope, directory: Path) -> tuple[FactorioInstallCredentials | BeamMPAuthKey, ...]:
        match scope:
            case CredentialScope.BEAMMP:
                return read_beammp_credentials(directory)
            case CredentialScope.FACTORIO:
                return read_factorio_install_credentials(factorio_server_settings_path(directory))

    async def credential_sources(self, *, actor_user_id: int, scope: CredentialScope) -> NodeCredentialSources:
        """Describe saved authentication without disclosing secrets."""
        self._ensure_available()
        acl = self._resolve_acl(None)
        await acl.perm_check(actor_user_id, Power_Level.sudo)
        apps = tuple(
            (app, acl.can(actor_user_id, self._credential_copy_level(app, scope)))
            for app in self._resolve_manager(None).apps.values() if app.scope == scope
        )

        def describe() -> NodeCredentialSources:
            sources: list[NodeCredentialSource] = []
            for app, can_read in sorted(apps, key=lambda entry: entry[0].name.casefold()):
                credentials: tuple[FactorioInstallCredentials | BeamMPAuthKey, ...] = ()
                if not can_read:
                    reason = "Server settings read access is required to copy authentication."
                else:
                    try:
                        credentials = self._read_credentials(scope, app.directory)
                        reason = None if credentials else f"No saved {scope.label} authentication."
                    except (OSError, ValueError):
                        reason = f"Saved {scope.label} authentication could not be read."
                sources.append(NodeCredentialSource(
                    app_name=app.name,
                    label=app.friendly,
                    username=credentials[0].username if credentials else None,
                    credential_kinds=tuple(credential.kind for credential in credentials),
                    unavailable_reason=reason,
                ))
            return NodeCredentialSources(node=self._node_name(), sources=tuple(sources))

        return await run_blocking(describe)

    async def install_credentials(
        self, *, actor_user_id: int, app_name: str, kind: InstallCredentialKind,
    ) -> FactorioInstallCredentials | BeamMPAuthKey:
        """Resolve a fresh credential snapshot for an authenticated node-to-node copy."""
        self._ensure_available()
        acl = self._resolve_acl(None)
        await acl.perm_check(actor_user_id, Power_Level.sudo)
        scope = CredentialScope.for_kind(kind)
        # A saved reference must not follow an alias to a different instance.
        app = self._resolve_manager(None).apps.get(app_name)
        if app is None:
            raise LookupError(f"The source {scope.label} instance was not found.")
        if app.scope != scope:
            raise ValueError(f"Credential source must be a {scope.label} instance.")
        await acl.perm_check(actor_user_id, self._credential_copy_level(app, scope))
        try:
            credentials = await run_blocking(self._read_credentials, scope, app.directory)
        except (OSError, ValueError):
            raise ValueError(f"Saved {scope.label} authentication could not be read.") from None
        for credential in credentials:
            if credential.kind == kind:
                return credential
        raise ValueError(f"The selected {scope.label} authentication is no longer available.")

    @staticmethod
    def _credential_copy_level(app: ManagedApp, scope: CredentialScope) -> Power_Level:
        match scope:
            case CredentialScope.BEAMMP:
                allow_sudo = config.BEAMMP_ALLOW_SUDO_CREDENTIAL_COPY
            case CredentialScope.FACTORIO:
                allow_sudo = config.FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY
        if allow_sudo:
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
        with self._install_lock:
            if self._job is not None:
                self._cancel(self._job)

    async def _run_install(
        self,
        job: _InstallJob,
        manager: NodeAppInstallerManager,
        install: _ValidatedInstallRequest,
    ) -> None:
        plan = install.plan
        staging_directory = plan.directory.with_name(f".{plan.directory.name}.install-{job.status.job_id}")
        recipe = install.recipe
        request = install.request
        create_request = install.create_request
        secret_values = tuple(value for key, value in request.inputs.items() if key.is_secret)
        steam_update: SteamUpdateConfig | None = None
        app_name: str | None = None
        staged = False
        promoted = False
        detail: str | None = None
        try:
            self._check_cancelled(job)
            job.status = replace(
                job.status, state=NodeAppInstallState.INSTALLING, summary="Installing.",
                started_at_unix_ms=time.time_ns() // 1_000_000, progress_percent=0.0,
            )
            staging_directory.parent.mkdir(parents=True, exist_ok=True)
            staging_directory.mkdir()
            staged = True
            version = None
            if isinstance(recipe, AppSteamInstallRecipe):
                steam_update = recipe.steam_update.with_selected_branch(request.branch_id, add_if_missing=True)
                await self._install_steam_app(
                    job=job, staging_directory=staging_directory,
                    recipe=recipe, steam_update=steam_update, create_request=create_request,
                    secret_values=secret_values,
                )
                if request.profile is AppInstallProfile.UNDEAD_LEGACY:
                    await prepare_undead_legacy_install(
                        staging_directory,
                        cache_directory=self.download_cache_directory,
                        archive_source=install.archive_source,
                        report=lambda message: self._record_progress(job, message, summary=message),
                    )
            elif isinstance(recipe, AppNativeInstallRecipe):
                version = await recipe.release(request.branch_id).prepare_install(
                    staging_directory, create_request, request.inputs,
                    lambda message, percent: self._record_progress(job, message, summary=message, percent=percent),
                )
            elif isinstance(recipe, AppFactorioInstallRecipe):
                version = await prepare_factorio_install(
                    staging_directory, branch=FactorioUpdateBranch(request.branch_id),
                    friendly_name=plan.friendly_name, credentials=install.factorio_credentials,
                    report=lambda message: self._record_progress(job, message, summary=message),
                )
            else:
                raise TypeError("Unsupported app installation recipe.")
            if version is not None:
                create_request = replace(create_request, initial_version=version, clear_template_version=False)

            self._check_cancelled(job)
            job.status = replace(
                job.status, state=NodeAppInstallState.REGISTERING,
                summary="Registering app.", detail=None, progress_percent=100.0,
            )
            # This registration-and-rename sequence has no await point, so a
            # hard cancellation can only be observed before or after promotion.
            if plan.directory.exists():
                raise RuntimeError("Install folder was created while the job was running.")
            app_name = manager.create_instance(create_request)
            staging_directory.replace(plan.directory)
            promoted = True
            self._check_cancelled(job)
            await manager.load_instance(scope=plan.scope, instance_key=plan.instance_key)
        except (asyncio.CancelledError, _InstallCancellationRequested):
            state = NodeAppInstallState.CANCELLED
            summary = "Install stopped."
            if promoted:
                detail = "The installer stopped before the app could be loaded."
        except Exception as xcp:
            state = NodeAppInstallState.FAILED
            summary = "Install failed."
            detail = self._redact_install_detail(
                detail=str(xcp), steam_update=steam_update, secret_values=secret_values,
            )
            log.warning("App install failed: node=%s job=%s error=%s", job.status.node, job.status.job_id, detail)
        else:
            state = NodeAppInstallState.READY
            summary = "Installed."

        # After promotion the app belongs to the manager, even if loading failed.
        if promoted:
            self._invalidate_install_state_caches()
            state = NodeAppInstallState.READY
            if detail is not None:
                summary = "Installed. Restart to load it."
        else:
            if app_name is not None and not self._discard_incomplete_instance(manager=manager, plan=plan):
                state = NodeAppInstallState.FAILED
                summary = "Install cleanup failed."
                detail = "The incomplete app instance could not be discarded."
            app_name = None
            if staged:
                try:
                    # A second cancellation must not skip even a still-queued cleanup.
                    cleanup = asyncio.create_task(run_blocking(shutil.rmtree, staging_directory))
                    await wait_with_deferred_cancellation(cleanup)
                except (asyncio.CancelledError, Exception):
                    log.exception(
                        "Failed to remove app install staging directory: job=%s path=%s",
                        job.status.job_id,
                        staging_directory,
                    )
                    state = NodeAppInstallState.FAILED
                    summary = "Install cleanup failed."
                    reason = "The staging directory could not be removed."
                    detail = f"{detail} {reason}" if detail else reason

        job.status = replace(
            job.status, state=state, summary=summary, detail=detail, app_name=app_name,
            finished_at_unix_ms=time.time_ns() // 1_000_000,
            progress_percent=100.0 if state is NodeAppInstallState.READY else None,
        )
        log.info("Install finished: node=%s job=%s state=%s", job.status.node, job.status.job_id, state)

    async def _install_steam_app(
        self, *, job: _InstallJob, staging_directory: Path,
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
            job.status.job_id,
            recipe.scope,
            branch.branch_id,
        )
        completed = await run_steamcmd_command(
            command=command,
            cwd=staging_directory,
            on_output=lambda source, line: self._record_output(
                job=job,
                source=source,
                line=line,
                steam_update=steam_update,
                secret_values=secret_values,
            ),
        )
        self._check_cancelled(job)
        if not completed:
            raise RuntimeError("SteamCMD did not confirm the install.")
        if not any(staging_directory.iterdir()):
            raise RuntimeError("SteamCMD completed without installing files.")
        if recipe.post_steam_install is not None:
            job.status = replace(job.status, summary="Preparing app.", progress_percent=99.0, detail=None)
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
        elif isinstance(recipe, AppNativeInstallRecipe):
            branches = tuple(
                NodeAppInstallBranch.native(recipe.scope, release.branch_id, release.label)
                for release in recipe.releases
            )
            selected_branch = branches[0].branch_id if branches else None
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
                    kind=NodeAppInstallInputKind.for_input(install_input),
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

    @staticmethod
    def _record_progress(
        job: _InstallJob, message: str, *, summary: str, detail: str | None = None, percent: float | None = None,
    ) -> None:
        status = job.status
        if not status.running:
            return
        lines = (*status.log_lines, message[:_INSTALL_LOG_LINE_MAX_LENGTH])[-_INSTALL_LOG_LINES:]
        if status.state is NodeAppInstallState.CANCEL_REQUESTED:
            job.status = replace(status, log_lines=lines)
        else:
            job.status = replace(status, summary=summary, detail=detail, progress_percent=percent, log_lines=lines)

    def _available_recipes(self, *, manager: NodeAppInstallerManager) -> tuple[AppInstallRecipe, ...]:
        """Apply the node policy before requesting releases."""

        recipes = manager.list_install_recipes()
        policy = self._scope_policy()
        return tuple(recipe for recipe in recipes if policy.allows(recipe.scope))

    async def _recipe_for_scope(
        self, *, manager: NodeAppInstallerManager, scope: str, discover_branches: bool = True,
    ) -> AppInstallRecipe:
        scope_key = scope.strip().casefold()
        for recipe in self._available_recipes(manager=manager):
            if recipe.scope.casefold() != scope_key:
                continue
            if not discover_branches:
                return recipe
            if isinstance(recipe, AppSteamInstallRecipe):
                return await self._with_discovered_branches(recipe)
            if isinstance(recipe, AppNativeInstallRecipe):
                releases = await recipe.discover()
                if not releases:
                    raise ValueError(f"No {recipe.label} releases are available.")
                return replace(recipe, releases=releases)
            return recipe
        raise ValueError("That app is not available for installation.")

    async def _validated_install_request(
        self,
        *,
        manager: NodeAppInstallerManager,
        request: NodeAppInstallRequest,
        preflight: bool = False,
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
        if request.minecraft and request.minecraft.mod_loader:
            await loaders.validate_build(branch_id, request.minecraft.mod_loader)
        normalised_request = request.model_copy(
            update={"scope": recipe.scope, "branch_id": branch_id}
        )
        self._validate_recipe_inputs(recipe=recipe, inputs=normalised_request.inputs)
        key = normalised_request.inputs.get(AppInstallInput.BEAMMP_AUTH_KEY)
        if key is not None:
            validate_auth_key(key, preflight=preflight)
        credentials = None
        if isinstance(recipe, AppFactorioInstallRecipe):
            credentials = factorio_install_credentials(public_listing=request.public_listing, inputs=request.inputs)
        elif request.public_listing:
            raise ValueError("Public listing setup is only supported by Factorio.")
        create_request = self._create_request(normalised_request, recipe)
        plan = manager.prepare_instance_creation(create_request)
        if plan.directory.exists():
            raise ValueError("Install folder already exists.")
        return _ValidatedInstallRequest(
            recipe=recipe,
            request=normalised_request,
            # Registration must still point at the directory used to stage the download.
            create_request=replace(create_request, planned_directory=plan.directory),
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
        if isinstance(recipe, AppNativeInstallRecipe):
            return recipe.release(branch_id).branch_id
        try:
            if isinstance(recipe, AppSteamInstallRecipe):
                return recipe.steam_update.branch(branch_id).branch_id
            if isinstance(recipe, AppFactorioInstallRecipe):
                return recipe.factorio_update.branch(branch_id).value
            raise TypeError("Unsupported app installation recipe.")
        except ValueError as xcp:
            raise ValueError("That release channel is not available.") from xcp

    @staticmethod
    def _create_request(request: NodeAppInstallRequest, recipe: AppInstallRecipe) -> AppInstanceCreateRequest:
        factorio_branch = FactorioUpdateBranch(request.branch_id) if isinstance(recipe, AppFactorioInstallRecipe) else None
        return AppInstanceCreateRequest(
            scope=request.scope,
            instance_key=request.instance_key,
            friendly_name=request.friendly_name,
            subfolder=request.subfolder,
            port=request.port,
            minecraft=request.minecraft,
            admin_password=request.inputs.get(AppInstallInput.ADMIN_PASSWORD),
            steam_game_server_login_token=request.inputs.get(AppInstallInput.GAME_SERVER_LOGIN_TOKEN),
            steam_branch=request.branch_id if isinstance(recipe, AppSteamInstallRecipe) else None,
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
        job: _InstallJob,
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
        self._record_progress(
            job, f"{source}: {output.text}", detail=output.text,
            summary=output.text if output.phase is not None else job.status.summary,
            percent=output.progress_percent if output.phase is not None else job.status.progress_percent,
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
    def _check_cancelled(job: _InstallJob) -> None:
        if job.status.state is NodeAppInstallState.CANCEL_REQUESTED:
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
