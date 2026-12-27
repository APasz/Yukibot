"""Actor-scoped, per-instance banner and icon access."""

import errno
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from pydantic import ValidationError
from starlette.datastructures import UploadFile

import ykart
from _api_forms import PrivateFormRoute, require_multipart_upload
from _async_utils import run_blocking, run_blocking_owned
from _audit import audit_log
from _security import ARTWORK_WRITE_ACCESS, Power_Level
from apps._app import App
from apps._artwork import (
    ARTWORK_BINDINGS, ARTWORK_LAYER, ARTWORK_IMAGE_POLICY, ARTWORK_ROUTE, ARTWORK_UPLOAD,
    ArtworkMapping, ArtworkSlot, ArtworkState, ArtworkUpload, ImageVersion, Revision, prepare_artwork,
)
from apps._node_api import matches_etag
from node_auth import NodeApiScope
from .artwork import InstanceArtwork
from .route_contracts import NodeAuthenticatedRouteService

if TYPE_CHECKING:
    from _manager import App_Manager


@contextmanager
def _errors() -> Generator[None]:
    try:
        yield
    except (ValidationError, UnicodeError):
        raise HTTPException(422, "Invalid artwork or channel mapping.") from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from None
    except OSError as error:
        raise HTTPException(507 if error.errno == errno.ENOSPC else 503, "Artwork storage unavailable.") from None


def _layer_response(artwork: InstanceArtwork, digest: ImageVersion, validator: str | None) -> Response:
    """Check membership and read on the same worker, keeping conditional hits metadata-only."""
    snapshot = artwork.read()
    state = snapshot.state
    if state.problem:
        raise HTTPException(409, "Stored artwork is damaged. Ask an Admin to repair it.")
    if snapshot.stamp is None or state.manifest is None:
        raise HTTPException(404, "No installed artwork.")
    try:
        index = state.digests.index(digest)
    except ValueError:
        raise HTTPException(404, "No such layer in the installed artwork.") from None

    etag = f'"{digest}"'
    headers = {
        "Cache-Control": "private, no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": ARTWORK_IMAGE_POLICY,
    }
    if matches_etag(validator, etag):
        return Response(status_code=304, headers=headers)
    media = "image/svg+xml" if state.manifest.layers[index].is_svg else "image/webp"
    return Response(artwork.layer(snapshot.stamp, index), media_type=media, headers=headers)


def register_artwork_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    manager: Callable[[], "App_Manager"], api_prefix: str,
    invalidate: Callable[[str], None],
) -> None:
    prefix = f"{api_prefix}/apps/{{app_name}}{ARTWORK_ROUTE}"
    router = APIRouter(prefix=prefix, route_class=PrivateFormRoute)
    assets = APIRouter(prefix=prefix)

    async def access(request: Request, app_name: str, *, write: bool) -> tuple[App, int]:
        scope = NodeApiScope.ARTWORK_WRITE if write else NodeApiScope.ARTWORK_READ
        context = auth.require_access(request, None, app_name=app_name, scopes=(scope,))
        actor = auth.require_actor(await auth.require_actor_level(
            context, ARTWORK_WRITE_ACCESS if write else Power_Level.visitor,
        ))
        return resolve_app(app_name), actor.require_actor_user_id()

    def commit(
        app: App, actor: int, slot: ArtworkSlot, revision: Revision, change: ArtworkUpload | ArtworkMapping | None,
    ) -> ArtworkState:
        with manager().instance_maintenance(app):
            saved = InstanceArtwork(app.directory, slot).change(revision, change)
        audit_log(
            "artwork.updated", node_name=auth.node_name, app_name=app.name, actor_user_id=actor,
            required_level=ARTWORK_WRITE_ACCESS.name, slot=slot.value,
            action="reset" if change is None else "upload" if isinstance(change, ArtworkUpload) else "channels",
        )
        return saved

    async def publish(
        app: App, actor: int, slot: ArtworkSlot, revision: Revision, change: ArtworkUpload | ArtworkMapping | None,
    ) -> ArtworkState:
        saved = await run_blocking_owned(commit, app, actor, slot, revision, change)
        invalidate(app.name)
        return saved

    @router.get("/{slot}")
    async def state(request: Request, app_name: str, slot: ArtworkSlot) -> ArtworkState:
        app, _ = await access(request, app_name, write=False)
        with _errors():
            return (await run_blocking(InstanceArtwork(app.directory, slot).read)).state

    @router.post(ARTWORK_UPLOAD)
    async def upload(request: Request, app_name: str, slot: ArtworkSlot, revision: Revision) -> ArtworkState:
        app, actor = await access(request, app_name, write=True)
        require_multipart_upload(request)
        async with request.form(max_files=1, max_fields=0) as form:
            file = form.get("upload")
            if not isinstance(file, UploadFile) or not file.filename:
                raise HTTPException(422, "Send one artwork file as upload.")
            data = await file.read(ykart.MAX_PACKAGE_BYTES + 1)
            if len(data) > ykart.MAX_PACKAGE_BYTES:
                raise HTTPException(413, "Artwork exceeds the upload limit.")
            with _errors():
                package = await run_blocking_owned(prepare_artwork, slot, file.filename, data)
                return await publish(app, actor, slot, revision, package)

    @router.put(ARTWORK_BINDINGS)
    async def bind(request: Request, app_name: str, payload: ArtworkMapping) -> ArtworkState:
        app, actor = await access(request, app_name, write=True)
        with _errors():
            return await publish(app, actor, ArtworkSlot.BANNER, payload.revision, payload)

    @router.delete("/{slot}")
    async def reset(request: Request, app_name: str, slot: ArtworkSlot, revision: Revision) -> ArtworkState:
        app, actor = await access(request, app_name, write=True)
        with _errors():
            return await publish(app, actor, slot, revision, None)

    @assets.get(ARTWORK_LAYER)
    async def layer(request: Request, app_name: str, slot: ArtworkSlot, digest: ImageVersion) -> Response:
        app, _ = await access(request, app_name, write=False)
        with _errors():
            artwork = InstanceArtwork(app.directory, slot)
            return await run_blocking(_layer_response, artwork, digest, request.headers.get("if-none-match"))

    api.include_router(router)
    api.include_router(assets)
