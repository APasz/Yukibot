"""Node-owned Minecraft metadata previews and resumable, instance-scoped jobs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from weakref import WeakKeyDictionary, ref

from fastapi import HTTPException

from _async_utils import run_blocking
from apps._app import App
from apps._launcher_metadata import (
    LauncherMetadataTarget,
    discover_bulk_launcher_metadata,
    preview_launcher_metadata,
)
from apps._launcher_models import (
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    LauncherLookup,
    LauncherPreview,
    MetadataApplied,
    MetadataApply,
    MetadataJobStatus,
    MetadataKind,
    MetadataMatch,
    MetadataReview,
    MetadataScan,
    MetadataState,
    ModPlatformMetadata,
)
from apps._mod import LauncherUpdate
from apps._mod_models import (
    KnownModPageProvider,
    ModPageLink,
    ModSourceKind,
    known_mod_page_providers,
)

from .background import BackgroundJob
from .mod import NodeModEntry, NodeModMutationAction, required_mod_mutation_level
from .mod_previews import ModPreview, preview_expiry, require_preview, retain_preview
from .mod_service import NodeModService

log = logging.getLogger(__name__)
_REVIEW_LIFETIME = timedelta(hours=1)
_MAX_RESULTS = 32
_MAX_PREVIEWS = 128


def _target(entry: NodeModEntry) -> LauncherMetadataTarget:
    if entry.source is not ModSourceKind.LOCAL or entry.mod_type.classification_locked:
        raise HTTPException(409, "Only editable local mods support launcher metadata.")
    if not entry.artifact_available:
        raise HTTPException(409, "Mod file unavailable.")
    return LauncherMetadataTarget(
        mod_name=entry.name,
        friendly_name=entry.friendly,
        local_path=Path(entry.source_path),
        existing_mod_pages=entry.mod_pages,
        existing_platforms=entry.platforms,
    )


def _needs_metadata(entry: NodeModEntry) -> bool:
    platforms = entry.platforms
    if platforms.modrinth is None or platforms.curseforge is None:
        return True
    providers = known_mod_page_providers(entry.mod_pages)
    return KnownModPageProvider.MODRINTH not in providers or (
        platforms.curseforge.page_url is not None and KnownModPageProvider.CURSEFORGE not in providers
    )


def _scan_files(
    entries: tuple[NodeModEntry, ...],
    *,
    explicit: bool,
) -> dict[str, tuple[str, LauncherMetadataTarget]]:
    targets: dict[str, tuple[str, LauncherMetadataTarget]] = {}
    for entry in entries:
        if not _needs_metadata(entry):
            continue
        if not Path(entry.source_path).is_file():
            if explicit:
                raise HTTPException(409, "Launcher discovery requires local mod files.")
            continue
        targets[entry.name] = entry.id, _target(entry)
    return targets


@dataclass(frozen=True, slots=True)
class _Preview(ModPreview):
    mod_id: str
    platforms: ModPlatformMetadata
    pages: tuple[ModPageLink, ...]


@dataclass(frozen=True, slots=True)
class _Discovery:
    revision: str
    matches: dict[str, BulkLauncherMetadataEntry]
    review: MetadataReview


@dataclass(frozen=True, slots=True)
class _Outcome:
    status: MetadataJobStatus
    discovery: _Discovery | None


class _Job(BackgroundJob[MetadataJobStatus]):
    """Poll the worker's staged count without scheduling loop callbacks for every file."""

    started = False
    staged = 0

    def record_stage(self, count: int) -> None:
        self.staged = count

    def snapshot(self) -> MetadataJobStatus:
        return self.status.model_copy(update={"staged": self.staged})

    def interrupt(self) -> None:
        # Cancel before a queued commit continuation can publish its drafts.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self.started and self.task.get_loop() is loop:
            self.task.cancel()
        else:
            super().interrupt()


class MetadataJobs:
    """One active bulk task per instance. Only single-mod previews belong to an editor."""

    def __init__(
        self,
        service: NodeModService,
        select: Callable[[App, int, str, tuple[str, ...] | None], Awaitable[tuple[str, tuple[NodeModEntry, ...]]]],
    ) -> None:
        self._service = service
        self._select = select
        self._previews: dict[str, _Preview] = {}
        self._active: WeakKeyDictionary[App, _Job] = WeakKeyDictionary()
        self._history: WeakKeyDictionary[App, dict[str, _Outcome]] = WeakKeyDictionary()

    def _require_access(self, app: App, actor: int) -> None:
        if self._service.actor_level(actor) < required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES):
            raise HTTPException(403, "Mod properties access is required for launcher metadata.")
        if not app.mod_capabilities.launcher_metadata_providers or app.mods is None:
            raise HTTPException(404, "Launcher metadata is unavailable for this instance.")

    async def preview(
        self,
        app: App,
        actor: int,
        lookup: LauncherLookup,
    ) -> LauncherPreview:
        self._require_access(app, actor)
        async with self._service.scope_lock(app):
            _, (entry,) = await self._select(app, actor, lookup.revision, (lookup.id,))
            target = _target(entry)
            version = app.cfg.version
            base_id = lookup.base_preview_id
            if base_id:
                base = self.review(app, actor, lookup.revision, lookup.id, base_id)
                if lookup.mod_pages is None:
                    lookup = lookup.model_copy(update={"mod_pages": base.pages})
        try:
            preview, platforms = await preview_launcher_metadata(
                scope=app.scope,
                target=target,
                lookup=lookup,
                detected_version=entry.version,
                game_version=version.main if version else None,
                loader=version.loader if version else None,
            )
        except OSError as error:
            raise HTTPException(409, "Could not read the selected mod file.") from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        self._require_access(app, actor)
        if base_id:
            # The editor may have saved the base while the provider request was outstanding.
            base = self.review(app, actor, lookup.revision, lookup.id, base_id)
            assert lookup.providers
            platforms = base.platforms.replace_providers(lookup.providers, platforms)
            proposed = platforms.sources()
            cleared = tuple(
                provider for provider in app.mod_capabilities.launcher_metadata_providers
                if preview.current.has_provider(provider) and not proposed.has_provider(provider)
            )
            preview = preview.model_copy(update={"proposed": proposed, "clear": cleared})
            expires = base.expires
        else:
            expires = preview_expiry()
        if platforms == entry.platforms and preview.mod_pages == entry.mod_pages:
            return preview
        item = _Preview(ref(app), actor, lookup.revision, expires, lookup.id, platforms, preview.mod_pages)
        key = retain_preview(self._previews, item, limit=_MAX_PREVIEWS)
        return preview.model_copy(update={"preview_id": key, "expires_at": expires})

    def review(self, app: App, actor: int, revision: str, mod_id: str, key: str) -> _Preview:
        item = require_preview(self._previews, key, app, actor, revision)
        if item.mod_id != mod_id:
            raise HTTPException(412, "Launcher preview unavailable. Review the mod again.")
        return item

    def discard(self, key: str) -> None:
        self._previews.pop(key, None)

    def _results(self, app: App) -> dict[str, _Outcome]:
        results = self._history.setdefault(app, {})
        now = datetime.now(UTC)
        while results:
            first = next(iter(results))
            expiry = results[first].status.expires_at
            if expiry and expiry > now:
                break
            del results[first]
        return results

    def status(self, app: App, actor: int, job_id: str | None) -> MetadataJobStatus | None:
        self._require_access(app, actor)
        job = self._active.get(app)
        if job and (job_id is None or job.status.job_id == job_id):
            return job.snapshot()
        results = self._results(app)
        if job_id is None:
            return next(reversed(results.values())).status if results else None
        if job_id not in results:
            raise HTTPException(404, "Metadata job unavailable.")
        return results[job_id].status

    def cancel(self, app: App, actor: int, job_id: str) -> MetadataJobStatus:
        self._require_access(app, actor)
        return self._cancel(app, job_id)

    def _cancel(self, app: App, job_id: str) -> MetadataJobStatus:
        job = self._active.get(app)
        if not job or job.status.job_id != job_id:
            raise HTTPException(404, "Active metadata job not found.")
        if job.status.state is MetadataState.RUNNING:
            job.status = job.status.model_copy(update={"state": MetadataState.CANCEL_REQUESTED})
            job.interrupt()
        return job.snapshot()

    def cancel_pending(self) -> None:
        for app, job in tuple(self._active.items()):
            self._cancel(app, job.status.job_id)

    def _require_idle(self, app: App) -> None:
        if app in self._active:
            raise HTTPException(409, "Another metadata job is already running for this instance.")

    def _start(
        self,
        app: App,
        kind: MetadataKind,
        total: int,
        run: Callable[[_Job], Coroutine[object, object, _Discovery | MetadataApplied]],
    ) -> MetadataJobStatus:
        self._require_idle(app)
        status = MetadataJobStatus(job_id=uuid4().hex, kind=kind, total=total)

        async def execute(job: _Job) -> None:
            job.started = True
            discovery = None
            result = None
            detail = None
            try:
                if job.status.state is MetadataState.CANCEL_REQUESTED:
                    raise asyncio.CancelledError
                outcome = await run(job)
                if isinstance(outcome, _Discovery):
                    discovery = outcome
                    result = outcome.review
                else:
                    result = outcome
                state = MetadataState.SUCCEEDED
            except asyncio.CancelledError:
                state = MetadataState.CANCELLED
            except Exception as error:
                state = MetadataState.FAILED
                if isinstance(error, HTTPException):
                    detail = str(error.detail)
                elif isinstance(error, ValueError):
                    detail = str(error)
                else:
                    log.exception("Metadata %s failed for %s", kind, app.name)
                    detail = "Metadata operation failed. Check the node log."
            finished = MetadataJobStatus(
                job_id=status.job_id,
                kind=kind,
                total=total,
                staged=job.staged,
                state=state,
                detail=detail,
                result=result,
                expires_at=datetime.now(UTC) + _REVIEW_LIFETIME,
            )
            results = self._results(app)
            if len(results) >= _MAX_RESULTS:
                del results[next(iter(results))]
            results[status.job_id] = _Outcome(finished, discovery)
            del self._active[app]

        self._active[app] = _Job(status, execute, name=f"metadata-{kind}-{app.name}")
        return status

    async def discover(
        self,
        app: App,
        actor: int,
        scan: MetadataScan,
    ) -> MetadataJobStatus:
        self._require_access(app, actor)
        self._require_idle(app)
        async with self._service.scope_lock(app):
            revision, entries = await self._select(app, actor, scan.revision, scan.ids)
            targets = await run_blocking(_scan_files, entries, explicit=scan.ids is not None)

        async def run(job: _Job) -> _Discovery:
            discovery = await discover_bulk_launcher_metadata(
                scope=app.scope,
                targets=tuple(target for _, target in targets.values()),
            )
            if job.status.state is MetadataState.CANCEL_REQUESTED:
                raise asyncio.CancelledError
            matches = {targets[entry.mod_name][0]: entry for entry in discovery.entries}
            review = MetadataReview(
                entries=tuple(
                    MetadataMatch(
                        id=mod_id,
                        name=entry.mod_name,
                        friendly=entry.friendly_name,
                        status=entry.status,
                        matched_providers=entry.matched_providers,
                        mod_pages=entry.mod_pages,
                        launcher_urls=entry.platforms.sources(),
                        suggested_mod_type=entry.suggested_mod_type,
                        can_apply_type=entry.assignable_type is not None,
                    )
                    for mod_id, entry in matches.items()
                ),
                provider_errors=discovery.provider_errors,
            )
            return _Discovery(revision, matches, review)

        return self._start(app, "discovery", len(targets), run)

    async def apply(
        self,
        app: App,
        actor: int,
        request: MetadataApply,
    ) -> MetadataJobStatus:
        self._require_access(app, actor)
        self._require_idle(app)
        outcome = self._results(app).get(request.discovery_id)
        discovery = outcome.discovery if outcome else None
        if discovery is None:
            raise HTTPException(412, "Metadata discovery expired. Scan again.")
        types = frozenset(request.type_ids)
        for mod_id in request.ids:
            match = discovery.matches.get(mod_id)
            if match is None or match.status is not BulkLauncherMetadataStatus.EXACT:
                raise HTTPException(409, "Only exact matches from this discovery can be applied.")
            if mod_id in types and match.assignable_type is None:
                raise HTTPException(409, "Select only non-Regular, assignable type suggestions.")

        async def selection() -> tuple[NodeModEntry, ...]:
            revision, entries = await self._select(app, actor, request.revision, request.ids)
            # A second editor may have a different permission level and thus a different catalogue revision.
            if revision != discovery.revision:
                raise HTTPException(412, "The scanned inventory changed. Scan again.")
            return entries

        async with self._service.scope_lock(app):
            await selection()

        async def run(job: _Job) -> MetadataApplied:
            async with self._service.scope_lock(app):
                entries = await selection()
                manager = app.has_mod_manager

                def before_publish() -> None:
                    self._require_access(app, actor)
                    dirty = app.cfg.client_pack_content_dirty
                    try:
                        self._service.invalidate_mod_content(app)
                    except Exception:
                        app.cfg.client_pack_content_dirty = dirty
                        raise

                updates = tuple(
                    LauncherUpdate(
                        match=discovery.matches[entry.id],
                        installation=entry.installation_state,
                        apply_type=entry.id in types,
                    )
                    for entry in entries
                )
                self._require_access(app, actor)
                await manager.apply_launcher_batch(
                    updates,
                    on_stage=job.record_stage,
                    before_publish=before_publish,
                )
            return MetadataApplied(ids=request.ids, type_ids=request.type_ids)

        return self._start(app, "apply", len(request.ids), run)
