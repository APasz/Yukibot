"""Adapt the mirror service to the standalone browser API."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import assert_never

import aiofiles
from fastapi import HTTPException, Request

from _async_utils import run_blocking, wait_with_deferred_cancellation
from _security import Power_Level
from computercraft_mirror import (
    COMPUTERCRAFT_MIRROR_STARTUP_DISPATCHER_PATH,
    COMPUTERCRAFT_MIRROR_STATE_ROOT,
)
from mirror_models import (
    GitMirrorSource,
    GitReferenceOption,
    MirrorConflict,
    MirrorError,
    MirrorNotFound,
    MirrorProject,
    MirrorTrackingMode,
)
from mirror_service import MirrorService
from mod_web_auth import ModWebUser
from web_api.mirrors_models import (
    GitMirrorRequest,
    MirrorAction,
    MirrorBranchRequest,
    MirrorInspectionRequest,
    MirrorMutationResult,
    MirrorReferences,
    MirrorReferencesRequest,
    MirrorsConfiguration,
    MirrorSetup,
    MirrorUploadFields,
    MirrorView,
)

from .runtime_imports import config
from .service_base import ModWebServiceSupport


class ModWebMirrorsMixin(ModWebServiceSupport):
    """Keep browser requests outside the mirror domain and storage implementation."""

    _mirror_upload_lock: asyncio.Lock | None = None

    def _mirror_service(self) -> MirrorService:
        if self._mirrors is None:
            raise HTTPException(404, "Update mirrors are hosted exclusively by Portal.")
        return self._mirrors

    def _mirror_user(self, request: Request) -> ModWebUser:
        self._mirror_service()
        return self._require_http_user(request=request, required_level=Power_Level.user)

    def authorize_mirrors(self, request: Request) -> None:
        self._mirror_user(request)

    def _mirror_view(self, project: MirrorProject) -> MirrorView:
        return MirrorView(
            project_id=project.project_id,
            display_name=project.display_name,
            owner_user_id=str(project.owner_user_id),
            source=project.source,
            publish_root=project.publish_root,
            sync_state=project.sync_state,
            status_detail=project.status_detail,
            published_revision=project.published_revision,
            published_at=project.published_at,
            last_checked_at=project.last_checked_at,
            next_check_at=project.next_check_at,
            base_url=self._mirror_public_base_url(project),
            snapshot_available=project.is_snapshot_available,
        )

    async def _mirror_work[T](self, operation: Callable[[], T]) -> T:
        """Retain owned file and lock lifetimes until blocking work finishes after a disconnect."""
        task = asyncio.create_task(run_blocking(operation))
        try:
            if await wait_with_deferred_cancellation(task):
                raise asyncio.CancelledError
            return task.result()
        except MirrorNotFound as error:
            raise HTTPException(404, str(error)) from error
        except MirrorConflict as error:
            raise HTTPException(409, str(error)) from error
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except MirrorError as error:
            raise HTTPException(422, str(error)) from error

    async def mirrors_configuration(self, request: Request) -> MirrorsConfiguration:
        user = self._mirror_user(request)
        service = self._mirror_service()
        projects = await self._mirror_work(
            lambda: service.list_projects(
                actor_user_id=user.discord_id,
                can_manage_all=self._user_has_level(user, Power_Level.admin),
            )
        )
        return MirrorsConfiguration(
            identity=self.browser_identity_for(user),
            archive_max_bytes=service.archive_limits.archive_bytes,
            projects=tuple(self._mirror_view(project) for project in projects),
        )

    async def inspect_mirror(
        self, request: Request, payload: MirrorInspectionRequest
    ) -> MirrorReferences:
        self._mirror_user(request)
        service = self._mirror_service()

        def inspect() -> MirrorReferences:
            inspection = service.inspect_git_repository_url(payload.repository_url)
            source = inspection.source
            options = service.list_git_reference_options(
                host=source.host,
                repository=source.repository,
                tracking_mode=source.tracking_mode,
            )
            return MirrorReferences(inspection=inspection, options=options)

        return await self._mirror_work(inspect)

    async def mirror_references(
        self, request: Request, source: MirrorReferencesRequest
    ) -> tuple[GitReferenceOption, ...]:
        self._mirror_user(request)
        return await self._mirror_work(
            lambda: self._mirror_service().list_git_reference_options(
                host=source.host,
                repository=source.repository,
                tracking_mode=source.tracking_mode,
            )
        )

    def _sync_mirror(
        self, *, project: MirrorProject, user: ModWebUser
    ) -> MirrorMutationResult:
        service = self._mirror_service()
        try:
            project = service.refresh_project(
                project_id=project.project_id,
                actor_user_id=user.discord_id,
                can_manage_all=self._user_has_level(user, Power_Level.admin),
            )
        except MirrorConflict:
            raise
        except MirrorError as error:
            current = service.get_project(project.project_id)
            if current is None:
                raise RuntimeError(
                    "Saved mirror disappeared during publication."
                ) from error
            return MirrorMutationResult(
                project=self._mirror_view(current), error=str(error)
            )
        return MirrorMutationResult(project=self._mirror_view(project))

    async def create_git_mirror(
        self, request: Request, payload: GitMirrorRequest
    ) -> MirrorMutationResult:
        user = self._mirror_user(request)

        def create() -> MirrorMutationResult:
            project = self._mirror_service().create_git_project_from_source(
                project_id=payload.project_id,
                display_name=payload.display_name,
                owner_user_id=user.discord_id,
                source=payload.source,
                publish_root=payload.publish_root,
            )
            return self._sync_mirror(project=project, user=user)

        return await self._mirror_work(create)

    async def upload_mirror(
        self, request: Request, fields: MirrorUploadFields
    ) -> MirrorMutationResult:
        user = self._mirror_user(request)
        service = self._mirror_service()
        media_type = (
            request.headers.get("content-type", "").partition(";")[0].strip().lower()
        )
        if media_type not in {"application/zip", "application/octet-stream"}:
            raise HTTPException(415, "Send the ZIP archive as application/zip.")
        limit = service.archive_limits.archive_bytes
        too_large_detail = f"ZIP archives must not exceed {limit} bytes."
        declared_length = request.headers.get("content-length")
        if declared_length is not None:
            try:
                length = int(declared_length)
            except ValueError as error:
                raise HTTPException(400, "Invalid Content-Length.") from error
            if length < 0:
                raise HTTPException(400, "Invalid Content-Length.")
            if length > limit:
                raise HTTPException(413, too_large_detail)
        if self._mirror_upload_lock is None:
            self._mirror_upload_lock = asyncio.Lock()
        if self._mirror_upload_lock.locked():
            raise HTTPException(
                429, "Another mirror ZIP is being received or published. Retry shortly."
            )
        async with self._mirror_upload_lock:
            with tempfile.TemporaryDirectory(prefix="yukibot-mirror-") as directory:
                path = Path(directory) / "upload.zip"
                received = 0
                async with aiofiles.open(path, "wb") as archive:
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > limit:
                            raise HTTPException(413, too_large_detail)
                        await archive.write(chunk)
                if received == 0:
                    raise HTTPException(422, "Choose a non-empty ZIP archive.")

                def publish() -> MirrorMutationResult:
                    project = service.create_upload_project(
                        project_id=fields.project_id,
                        display_name=fields.display_name,
                        owner_user_id=user.discord_id,
                        archive_path=path,
                        publish_root=fields.publish_root,
                        original_filename=fields.filename,
                    )
                    return self._sync_mirror(project=project, user=user)

                return await self._mirror_work(publish)

    def _managed_mirror(self, *, project_id: str, user: ModWebUser) -> MirrorProject:
        return self._mirror_service().require_project_manager(
            project_id=project_id,
            actor_user_id=user.discord_id,
            can_manage_all=self._user_has_level(user, Power_Level.admin),
        )

    async def mirror_action(
        self, request: Request, project_id: str, payload: MirrorAction
    ) -> MirrorMutationResult:
        user = self._mirror_user(request)
        service = self._mirror_service()

        def mutate() -> MirrorMutationResult:
            project = self._managed_mirror(project_id=project_id, user=user)
            match payload.action:
                case "sync":
                    return self._sync_mirror(project=project, user=user)
                case "pin":
                    operation = service.pin_current_revision
                case "disable":
                    operation = service.disable_project
                case "enable":
                    operation = service.enable_project
                case _:
                    assert_never(payload.action)
            project = operation(
                project_id=project_id,
                actor_user_id=user.discord_id,
                can_manage_all=self._user_has_level(user, Power_Level.admin),
            )
            return MirrorMutationResult(project=self._mirror_view(project))

        return await self._mirror_work(mutate)

    async def mirror_branches(
        self, request: Request, project_id: str
    ) -> MirrorReferences:
        user = self._mirror_user(request)

        def branches() -> MirrorReferences:
            project = self._managed_mirror(project_id=project_id, user=user)
            if not isinstance(project.source, GitMirrorSource):
                raise MirrorError("Only Git mirrors can track a branch.")
            source = project.source
            service = self._mirror_service()
            inspection = service.inspect_git_repository_url(source.web_url)
            options = service.list_git_reference_options(
                host=source.host,
                repository=source.repository,
                tracking_mode=MirrorTrackingMode.BRANCH,
            )
            return MirrorReferences(inspection=inspection, options=options)

        return await self._mirror_work(branches)

    async def track_mirror_branch(
        self, request: Request, project_id: str, payload: MirrorBranchRequest
    ) -> MirrorMutationResult:
        user = self._mirror_user(request)
        project = await self._mirror_work(
            lambda: self._mirror_service().track_branch(
                project_id=project_id,
                actor_user_id=user.discord_id,
                can_manage_all=self._user_has_level(user, Power_Level.admin),
                branch=payload.branch,
            )
        )
        return MirrorMutationResult(project=self._mirror_view(project))

    async def mirror_setup(self, request: Request, project_id: str) -> MirrorSetup:
        user = self._mirror_user(request)

        def setup() -> MirrorSetup:
            project = self._managed_mirror(project_id=project_id, user=user)
            if not project.is_snapshot_available:
                raise MirrorNotFound("Mirror snapshot is unavailable.")
            return MirrorSetup(
                has_startup=self._mirror_service().file_path(
                    project_id=project.project_id, relative_path="startup.lua"
                )
                is not None,
                automatic_command=self._computercraft_install_command(project),
                manual_command=self._computercraft_install_command(
                    project, enable_startup=False
                ),
                startup_snippet=self._computercraft_startup_snippet(project=project),
                state_root=COMPUTERCRAFT_MIRROR_STATE_ROOT,
            )

        return await self._mirror_work(setup)

    @staticmethod
    def _mirror_public_base_url(project: MirrorProject) -> str:
        return f"{config.MOD_WEB_SERVER.public_base_url.rstrip('/')}/mirror/v1/projects/{project.project_id}"

    @classmethod
    def _computercraft_install_command(
        cls, project: MirrorProject, *, enable_startup: bool = True
    ) -> str:
        installer = f"{config.MOD_WEB_SERVER.public_base_url.rstrip('/')}/mirror/v1/installer.lua"
        command = f"wget run {installer} {project.project_id} {cls._mirror_public_base_url(project)} /{project.project_id}"
        return f"{command} --enable-startup" if enable_startup else command

    @staticmethod
    def _computercraft_startup_snippet(*, project: MirrorProject) -> str:
        return (
            f'pcall(function() shell.run("{COMPUTERCRAFT_MIRROR_STARTUP_DISPATCHER_PATH}") end)\n'
            f'shell.run("/{project.project_id}/startup.lua")'
        )
