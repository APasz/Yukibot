"""Change the loader or Java version on a stopped, managed Minecraft server."""

import asyncio
import logging
import shutil
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import override

from _async_utils import run_blocking_owned, wait_with_deferred_cancellation
from _file import FileStamp
from apps._app import App
from apps._install_types import (
    DEFAULT_MINECRAFT_HEAP_GIB, MINECRAFT_LOADERS, InstallableLoader, LoaderRange, MinecraftJava, MinecraftLoaderBuild,
    MinecraftLoaderCatalog, minecraft_java_versions, require_loader_support,
)
from apps._update_models import (
    AppUpdateBranchState, AppUpdateInfo, AppUpdateOperationKind, AppUpdateProviderKind, AppUpdateState,
    AppUpdateTarget, MinecraftUpdateDetails, UpdateBranchConflict,
)
from apps._updater import AppUpdateOperationResult, ReleaseListing, Update_Manager
from apps.minecraft.configuration import Minecraft_Config
from apps.minecraft.files import managed_path
from apps.minecraft.installation import LAUNCH_SCRIPT, PreparedRuntime, launch_settings, runtime_release
from apps.minecraft.loaders import provider
from apps.minecraft.loaders.base import BuildOrder, build_order
from apps.minecraft.loaders.forge_base import USER_JVM_ARGS

log = logging.getLogger(__name__)

type _Builds = tuple[AppUpdateBranchState, ...]


class _ReviewedInstallation(AppUpdateInfo):
    """Bind the review to the wrapper on disk without exposing file metadata in the API."""

    script_stamp: FileStamp | None
    saved_heap_gib: int | None
    saved_java_major: MinecraftJava | None
    java_revision: int

    @property
    def settings(self) -> MinecraftUpdateDetails:
        if self.minecraft is None:
            raise ValueError("Missing Minecraft update settings.")
        return self.minecraft


def _script_stamp(directory: Path) -> FileStamp | None:
    try:
        return FileStamp.from_stat((directory / LAUNCH_SCRIPT).lstat())
    except FileNotFoundError:
        return None


def _version_key(support: LoaderRange, version: str) -> BuildOrder:
    key = support.version_key(version)
    if key is None:
        raise ValueError(f"Unsupported loader build: {version}")
    return build_order(version, key)


def _branches(catalog: MinecraftLoaderCatalog) -> _Builds:
    return _listed_builds(catalog.stable, catalog.prereleases)


@lru_cache(maxsize=sum(map(len, MINECRAFT_LOADERS.values())))
def _listed_builds(stable: tuple[str, ...], prereleases: tuple[str, ...]) -> _Builds:
    return tuple(
        AppUpdateBranchState(branch_id=version, version=version, label=version, opt_in=opt_in)
        for versions, opt_in in ((stable, False), (prereleases, True))
        for version in versions
    )


@dataclass(slots=True)
class _RuntimeChange:
    directory: Path
    work: Path
    files: list[tuple[Path, Path | None]] = field(default_factory=list, init=False)
    directories: list[Path] = field(default_factory=list, init=False)
    pending: bool = field(default=False, init=False)

    @property
    def staged(self) -> Path:
        return self.work / "new"

    @property
    def backup(self) -> Path:
        return self.work / "previous"

    def _ensure_parent(self, parent: Path) -> None:
        if parent == self.directory or parent.exists():
            return
        self._ensure_parent(parent.parent)
        parent.mkdir()
        self.directories.append(parent)

    def replace(self, runtime: PreparedRuntime, script_stamp: FileStamp | None) -> None:
        if _script_stamp(self.directory) != script_stamp:
            raise UpdateBranchConflict("The launch script changed during preparation.")
        self.pending = True
        for relative in runtime.files:
            incoming = managed_path(self.staged, relative)
            destination = managed_path(self.directory, relative)
            if relative == LAUNCH_SCRIPT and _script_stamp(self.directory) != script_stamp:
                raise UpdateBranchConflict("The launch script changed during installation.")
            if not destination.exists():
                self._ensure_parent(destination.parent)
                # Publish without overwriting a file created since the check. Cleanup removes the staging link.
                try:
                    destination.hardlink_to(incoming)
                except FileExistsError:
                    raise UpdateBranchConflict(f"{relative} was created during installation.") from None
                self.files.append((destination, None))
                continue
            if relative == USER_JVM_ARGS:
                continue
            original = self.backup / relative
            original.parent.mkdir(parents=True, exist_ok=True)
            destination.replace(original)
            self.files.append((destination, original))
            incoming.replace(destination)

    def rollback(self) -> None:
        failed = False
        for destination, original in reversed(self.files):
            try:
                if original is None:
                    destination.unlink(missing_ok=True)
                else:
                    original.replace(destination)
            except OSError:
                failed = True
                log.exception("Cannot restore %s", destination)
        for directory in reversed(self.directories):
            try:
                directory.rmdir()
            except OSError:
                log.warning("Cannot remove new library directory %s", directory)
        if failed:
            raise RuntimeError(f"Rollback failed. Check the backup in {self.backup}.")
        self.pending = False

    def cleanup(self) -> None:
        if self.pending:
            return
        try:
            shutil.rmtree(self.work)
        except OSError:
            log.exception("Cannot remove Minecraft update files in %s", self.work)


class MinecraftUpdater(Update_Manager):
    def __init__(self, app: App[Minecraft_Config]) -> None:
        super().__init__(app)
        self._edit_config = app.edit_instance_config
        self._cfg = app.cfg
        version = self._cfg.version
        loader = self._cfg.update_loader
        if loader is None or version is None:
            raise ValueError("Loader updates require a managed modded server.")
        self._game = version.semantic_main
        self._loader: InstallableLoader = loader
        self._provider = provider(self._game, self._loader)
        self._last_builds: tuple[_Builds, str, _Builds] | None = None

    @staticmethod
    @override
    def _branch_key(branch_id: str) -> str:
        # Prerelease identifiers are case-sensitive parts of the publisher's artifact path.
        return branch_id

    @override
    def _cached_releases(self, max_age_seconds: int) -> ReleaseListing | None:
        cached = self._provider.cached_catalog(self._game, max_age_seconds)
        return cached.map(_branches) if cached else None

    @override
    async def _discover(self) -> ReleaseListing:
        return (await self._provider.fetch_catalog(self._game)).map(_branches)

    def _details(self) -> MinecraftUpdateDetails:
        major, heap = self._cfg.java_major, self._cfg.max_heap_gib
        if major is None or heap is None:
            script = launch_settings(self.app.directory)
            major = major or script.java_major
            heap = heap or script.heap_gib
        return MinecraftUpdateDetails(
            game_version=self._game, loader=self._loader, max_heap_gib=heap or DEFAULT_MINECRAFT_HEAP_GIB,
            default_heap=heap is None, java_major=major, java_versions=minecraft_java_versions(self._game),
        )

    def _installed(self) -> str:
        version = self._cfg.version
        if (self.app.cfg is not self._cfg or self._cfg.update_loader != self._loader
                or version is None or version.main != self._game or not version.framework):
            raise UpdateBranchConflict("The Minecraft installation changed. Reload the workspace.")
        return version.framework

    def _review_builds(self, installed: str) -> _Builds:
        releases = self._branches
        cached = self._last_builds
        if cached:
            source, version, builds = cached
            if source is releases and version == installed:
                return builds
        support = require_loader_support(self._game, self._loader)
        current = _version_key(support, installed)
        branches = tuple(
            branch.model_copy(update={
                "confirm_downgrade": _version_key(support, branch.branch_id) < current,
                "verify_blocked": reason,
            })
            for branch, reason in self._review_branches(installed)
        )
        if releases is self._branches:
            self._last_builds = releases, installed, branches
        return branches

    @override
    def info(self) -> _ReviewedInstallation:
        installed = self._installed()
        return _ReviewedInstallation(
            script_stamp=_script_stamp(self.app.directory), saved_heap_gib=self._cfg.max_heap_gib,
            saved_java_major=self._cfg.java_major, java_revision=self._cfg.java_revision,
            provider_kind=AppUpdateProviderKind.MINECRAFT,
            provider_label=f"{self._loader.display_name} · Minecraft {self._game}",
            installed_branch_id=installed, selected_branch_id=installed, installed_version=installed,
            branches=self._review_builds(installed), minecraft=self._details(), recovery_required=self.app.update_guard.required,
        )

    def _report(self, message: str, percent: float) -> None:
        self._update_running_status(summary=message, detail=None, progress_percent=percent)
        self._append_log(message)

    @override
    async def _execute(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        before = self._installation_before_operation
        if not isinstance(before, _ReviewedInstallation):
            raise ValueError("Missing Minecraft update settings.")
        build = MinecraftLoaderBuild(loader=self._loader, version=branch.branch_id)
        settings = before.settings
        major = target.java_major or settings.java_major
        release = await runtime_release(self._game)
        work = Path(tempfile.mkdtemp(dir=self.app.directory, prefix=".yukibot-loader-"))
        change = _RuntimeChange(self.app.directory, work)
        try:
            change.staged.mkdir()
            self._report(f"Preparing {self._loader.display_name} {build.version}.", 0)
            runtime = await release.prepare_runtime(
                change.staged, build, settings.max_heap_gib, self._report, java_major=major,
            )
            self._report("Installing verified runtime files.", 98)
            task = asyncio.create_task(self._publish(change, runtime, before, kind))
            cancelled = await wait_with_deferred_cancellation(task)
        finally:
            cleanup = asyncio.create_task(run_blocking_owned(change.cleanup))
            interrupted = await wait_with_deferred_cancellation(cleanup)
        verb = "Repaired" if kind is AppUpdateOperationKind.VERIFY else "Installed"
        message = (
            f"{verb} {self._loader.display_name} {build.version} for Minecraft {self._game} "
            f"with Java {runtime.java_major}."
        )
        if cancelled or interrupted:
            self._finish_operation(state=AppUpdateState.SUCCEEDED, summary=message, resulting_version=build.version)
            raise asyncio.CancelledError
        return AppUpdateOperationResult(kind, message, build.version)

    async def _publish(
        self, change: _RuntimeChange, runtime: PreparedRuntime, before: _ReviewedInstallation, kind: AppUpdateOperationKind,
    ) -> None:
        """Keep the old runtime until the node commits the new instance settings."""
        self._check_installation(before)
        created = self.app.update_guard.begin()
        if not created and not before.recovery_required:
            raise UpdateBranchConflict("An incomplete update was detected. Review the update again.")
        try:
            await run_blocking_owned(change.replace, runtime, before.script_stamp)
            # Instance metadata shares a registry with other apps. Commit on the node's owning loop.
            self._check_installation(before)
            try:
                with self._edit_config() as cfg:
                    cfg.invalidate_pack_for_version(runtime.version)
                    cfg.max_heap_gib = before.settings.max_heap_gib
                    cfg.java_major = runtime.java_major
                    if runtime.java_major != before.settings.java_major:
                        cfg.java_revision += 1
                    self.app.apply_version(runtime.version, persist=False)
            except Exception:
                raise RuntimeError("Could not save the Minecraft settings.") from None
            change.pending = False
        except (Exception, asyncio.CancelledError) as error:
            await run_blocking_owned(change.rollback)
            if created:
                self.app.update_guard.clear()
            if isinstance(error, asyncio.CancelledError):
                raise
            raise RuntimeError(f"Restored the previous Minecraft runtime. {error}") from error
        self._clear_update_guard(kind)

    def _check_installation(self, before: _ReviewedInstallation) -> None:
        if (
            self._installed() != before.installed_version or self._cfg.max_heap_gib != before.saved_heap_gib
            or self._cfg.java_major != before.saved_java_major or self._cfg.java_revision != before.java_revision
            or self.app.check_running()
        ):
            raise UpdateBranchConflict("The server changed. Review the update again.")
