"""Change the loader build on a stopped, managed Minecraft server."""

import asyncio
import logging
import re
import shlex
import shutil
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import override

from _async_utils import run_blocking_owned, wait_with_deferred_cancellation
from _file import FileStamp
from apps._install_types import (
    DEFAULT_MINECRAFT_HEAP_GIB, MINECRAFT_LOADERS, InstallableLoader, LoaderRange, MinecraftLoaderBuild,
    MinecraftLoaderCatalog, require_loader_support,
)
from apps._update_models import (
    AppUpdateBranchState, AppUpdateInfo, AppUpdateOperationKind, AppUpdateProviderKind, AppUpdateState,
    AppUpdateTarget, MinecraftUpdateDetails, UpdateBranchConflict,
)
from apps._updater import AppUpdateOperationResult, ReleaseListing, UpdateManagerApp, Update_Manager
from apps.minecraft.configuration import Minecraft_Config
from apps.minecraft.files import managed_path
from apps.minecraft.installation import LAUNCH_SCRIPT, PreparedRuntime, runtime_release
from apps.minecraft.loaders import provider
from apps.minecraft.loaders.base import BuildOrder, build_order
from apps.minecraft.loaders.forge_base import USER_JVM_ARGS

log = logging.getLogger(__name__)
_MAX_SCRIPT_BYTES = 16 * 1024

type _Builds = tuple[AppUpdateBranchState, ...]


class _ReviewedInstallation(AppUpdateInfo):
    """Bind the review to the wrapper on disk without exposing file metadata in the API."""

    script_stamp: FileStamp | None
    saved_heap_gib: int | None

    @property
    def heap_gib(self) -> int:
        if self.minecraft is None:
            raise ValueError("Missing Minecraft update settings.")
        return self.minecraft.max_heap_gib


def _script_stamp(directory: Path) -> FileStamp | None:
    try:
        return FileStamp.from_stat((directory / LAUNCH_SCRIPT).lstat())
    except FileNotFoundError:
        return None


def _script_heap(directory: Path) -> int | None:
    """Read only the heap argument from older Yukibot wrappers. Never execute them."""
    script = managed_path(directory, LAUNCH_SCRIPT)
    try:
        with script.open("rb") as stream:
            data = stream.read(_MAX_SCRIPT_BYTES + 1)
        if len(data) > _MAX_SCRIPT_BYTES:
            return None
        command = shlex.split(data.decode(), comments=True)
        if len(command) >= 3 and command[0] == "exec" and (match := re.fullmatch(r"-Xmx([1-9][0-9]*)G", command[2])):
            return int(match[1])
    except (OSError, ValueError):
        return None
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
    def __init__(self, app: UpdateManagerApp) -> None:
        super().__init__(app)
        if not isinstance(app.cfg, Minecraft_Config):
            raise TypeError("Expected Minecraft settings.")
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
        heap = self._cfg.max_heap_gib or _script_heap(self.app.directory)
        return MinecraftUpdateDetails(
            game_version=self._game, loader=self._loader, max_heap_gib=heap or DEFAULT_MINECRAFT_HEAP_GIB,
            default_heap=heap is None,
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
        del target
        before = self._installation_before_operation
        if not isinstance(before, _ReviewedInstallation):
            raise ValueError("Missing Minecraft update settings.")
        build = MinecraftLoaderBuild(loader=self._loader, version=branch.branch_id)
        release = await runtime_release(self._game)
        work = Path(tempfile.mkdtemp(dir=self.app.directory, prefix=".yukibot-loader-"))
        change = _RuntimeChange(self.app.directory, work)
        try:
            change.staged.mkdir()
            self._report(f"Preparing {self._loader.display_name} {build.version}.", 0)
            runtime = await release.prepare_runtime(change.staged, build, before.heap_gib, self._report)
            self._report("Installing verified runtime files.", 98)
            task = asyncio.create_task(self._publish(change, runtime, before, kind))
            cancelled = await wait_with_deferred_cancellation(task)
        finally:
            cleanup = asyncio.create_task(run_blocking_owned(change.cleanup))
            interrupted = await wait_with_deferred_cancellation(cleanup)
        verb = "Repaired" if kind is AppUpdateOperationKind.VERIFY else "Installed"
        message = f"{verb} {self._loader.display_name} {build.version} for Minecraft {self._game}."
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
            was_dirty = self._cfg.client_pack_content_dirty
            self._cfg.invalidate_pack_for_version(runtime.version)
            self._cfg.max_heap_gib = before.heap_gib
            try:
                self._persist_installation(runtime.version)
                change.pending = False
            except Exception:
                self._cfg.max_heap_gib = before.saved_heap_gib
                self._cfg.client_pack_content_dirty = was_dirty
                raise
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
            or self.app.check_running()
        ):
            raise UpdateBranchConflict("The server changed. Review the update again.")
