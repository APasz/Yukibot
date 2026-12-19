"""HTTP registration for mod inventory, mutation, and client-pack routes."""

from __future__ import annotations

import logging
import errno
from collections.abc import Callable
from typing import cast

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import Response
from starlette.datastructures import UploadFile as StarletteUploadFile

from _audit import audit_log
from _file import InsufficientDiskSpaceError
from _mod_ops import RunningAppModMutationError
from _security import Power_Level
from apps._app import App
from apps._mod_catalog import ModSourceKind
from apps._config import (
    ModPlacement,
)
from apps.factorio.node_api import (
    NodeModPortalInstallRequest,
    NodeModUpdateRequest,
)
from apps.minecraft.pack_export import PackFormat, PackPurpose
from .mod import (
    NodeBulkLauncherMetadataApplyRequest,
    NodeBulkLauncherMetadataRequest,
    NodeClientPackConfigUpdateRequest,
    NodeClientPackPublishRequest,
    NodeDownloadRequest,
    NodeGmodWorkshopAutoUpdateRequest,
    NodeGmodWorkshopClientContentAddRequest,
    NodeGmodWorkshopClientRequirementUpdateRequest,
    NodeGmodWorkshopClientContentUpdateRequest,
    NodeGmodWorkshopCollectionUpdateRequest,
    NodeModMetadataFetchRequest,
    NodeModMetadataResolveRequest,
    NodeModMutationRequest,
    NodeModNotesUpdateRequest,
    NodeModPageResolveRequest,
    NodeModPropertiesUpdateRequest,
    NodeModUploadSelection,
)
from .client_pack import NodeClientPackService
from .downloads import NodeDownloadStore
from .mod_service import NodeModService
from .operation_service import NodeOperationApiService
from .operations import NodeOperationKind
from .route_contracts import NodeAuthenticatedRouteService
from node_auth import NodeApiScope


def register_mod_routes(
    nicegui_app: FastAPI,
    *,
    auth: NodeAuthenticatedRouteService,
    resolve_app: Callable[[str], App],
    mod_service: NodeModService,
    operation_api: NodeOperationApiService,
    client_packs: NodeClientPackService,
    api_prefix: str,
    traffic_log: logging.Logger,
    downloads: NodeDownloadStore | None = None,
) -> None:
    """Register all app-scoped mod and client-pack endpoints."""
    download_store = downloads if downloads is not None else NodeDownloadStore()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/sources/{{source}}/refresh")
    async def _refresh_mod_source(
        app_name: str,
        source: ModSourceKind,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod source refresh request: node=%s app=%s source=%s",
            auth.node_name,
            app_name,
            source.value,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.refresh_inventory_source(
            app=resolve_app(app_name),
            source=source,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "mod.source_refreshed",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            mod_name=source.value,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/collection")
    async def _update_gmod_workshop_collection(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.update_gmod_workshop_collection(
            app=resolve_app(app_name),
            update=NodeGmodWorkshopCollectionUpdateRequest.model_validate(payload),
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_collection_updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/auto-update")
    async def _update_gmod_workshop_auto_update(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.update_gmod_workshop_auto_update(
            app=resolve_app(app_name),
            update=NodeGmodWorkshopAutoUpdateRequest.model_validate(payload),
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_auto_update_updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/client-content")
    async def _update_gmod_workshop_client_content(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.update_gmod_workshop_client_content(
            app=resolve_app(app_name),
            update=NodeGmodWorkshopClientContentUpdateRequest.model_validate(payload),
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_client_content_updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/client-content/items")
    async def _add_gmod_workshop_client_content(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        add = NodeGmodWorkshopClientContentAddRequest.model_validate(payload)
        result = await mod_service.add_gmod_workshop_client_content(
            app=resolve_app(app_name),
            add=add,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_client_content_added",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            mod_name=add.item_reference,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.delete(
        f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/client-content/items/{{item_id}}"
    )
    async def _remove_gmod_workshop_client_content(
        app_name: str,
        item_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.remove_gmod_workshop_client_content(
            app=resolve_app(app_name),
            item_id=item_id,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_client_content_removed",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            mod_name=result.mod_name,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.put(
        f"{api_prefix}/apps/{{app_name}}/mods/sources/steam_workshop/client-content/items/{{item_id}}/required"
    )
    async def _update_gmod_workshop_item_client_required(
        app_name: str,
        item_id: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        update = NodeGmodWorkshopClientRequirementUpdateRequest.model_validate(payload)
        result = await mod_service.update_gmod_workshop_item_client_required(
            app=resolve_app(app_name),
            item_id=item_id,
            update=update,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "gmod.workshop_client_requirement_updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app_name,
            mod_name=result.mod_name,
            required_level=Power_Level.sudo.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/mods/download")
    async def _download_mods(
        app_name: str,
        request: Request,
        enabled_only: bool = False,
        selected_only: bool = False,
        excluded_only: bool = False,
        client_pack: bool = False,
        pack_purpose: PackPurpose | None = None,
        pack_format: PackFormat = PackFormat.GENERIC_ZIP,
        publish_client_pack: bool = False,
        publish_changelog: str | None = None,
        include_kubejs_scripts: bool = True,
        include_servers_dat: bool = True,
        include_options_txt: bool = True,
        access_token: str | None = None,
    ) -> Response:
        mod_names = tuple(request.query_params.getlist("mod_name"))
        traffic_log.info(
            "Node API mods archive request: node=%s app=%s enabled_only=%s selected_only=%s "
            "excluded_only=%s client_pack=%s purpose=%s format=%s selected=%s",
            auth.node_name,
            app_name,
            enabled_only,
            selected_only,
            excluded_only,
            client_pack,
            pack_purpose,
            pack_format,
            len(mod_names),
        )
        required_scopes = (NodeApiScope.MODS_DOWNLOAD,)
        if pack_purpose in {PackPurpose.SERVER, PackPurpose.ADMIN} or publish_client_pack:
            required_scopes = (NodeApiScope.MODS_DOWNLOAD, NodeApiScope.MODS_WRITE)
        context = auth.require_access(request, access_token, app_name=app_name, scopes=required_scopes)
        app = resolve_app(app_name)
        return await download_store.response(
            request=request, context=context,
            build=lambda: client_packs.build_mod_download_response(app=app, request=NodeDownloadRequest(
                enabled_only=enabled_only,
                mod_names=mod_names,
                selected_only=selected_only,
                excluded_only=excluded_only,
                client_pack=client_pack,
                pack_purpose=pack_purpose,
                pack_format=pack_format,
                publish_client_pack=publish_client_pack,
                publish_changelog=publish_changelog,
                include_kubejs_scripts=include_kubejs_scripts,
                include_servers_dat=include_servers_dat,
                include_options_txt=include_options_txt,
            )),
        )

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/download")
    async def _download_mod(
        app_name: str,
        mod_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> Response:
        traffic_log.info(
            "Node API single mod request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_DOWNLOAD,),
        )
        app = resolve_app(app_name)
        return await download_store.response(
            request=request, context=context,
            build=lambda: client_packs.build_mod_download_response(app=app, request=NodeDownloadRequest(mod_name=mod_name)),
        )

    async def _receive_mod_upload(
        app_name: str, request: Request, placement: ModPlacement, access_token: str | None, *, inspect: bool,
    ) -> dict[str, object]:
        # Validate the short-lived token before a potentially hours-long transfer.
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        try:
            mod_service.require_mod_upload_allowed(app=app, placement=placement, inspect=inspect)
            async with request.form() as form:
                raw_uploads = form.getlist("upload")
                if not raw_uploads or any(not isinstance(value, StarletteUploadFile) for value in raw_uploads):
                    raise ValueError("Select one or more mod files to upload.")
                uploads = [cast(UploadFile, value) for value in raw_uploads]
                raw_names = form.getlist("filename")
                if any(not isinstance(value, str) for value in raw_names):
                    raise ValueError("Mod upload filenames must be text.")
                names = [cast(str, value) for value in raw_names] if raw_names else None
                if inspect:
                    preview = await mod_service.inspect_mod_uploads(
                        app=app, uploads=uploads, upload_names=names,
                        actor_user_id=actor_user_id, placement=placement,
                    )
                    return preview.model_dump(mode="json")
                result = await mod_service.upload_mod_files(
                    app=app, uploads=uploads, upload_names=names,
                    actor_user_id=actor_user_id, placement=placement,
                )
        except RunningAppModMutationError as xcp:
            raise HTTPException(409, str(xcp)) from xcp
        except InsufficientDiskSpaceError as xcp:
            raise HTTPException(507, str(xcp)) from xcp
        except ValueError as xcp:
            raise HTTPException(400, str(xcp)) from xcp
        except OSError as xcp:
            if xcp.errno == errno.ENOSPC:
                raise HTTPException(507, "Insufficient free disk space for this mod upload.") from xcp
            raise
        audit_log(
            "mod.file_uploaded",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            mod_name=",".join(mod.name for mod in result.mods),
            required_level=Power_Level.user.name,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/upload")
    async def _upload_mod(
        app_name: str, request: Request, placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        access_token: str | None = None,
    ) -> dict[str, object]:
        return await _receive_mod_upload(app_name, request, placement, access_token, inspect=False)

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/upload/inspect")
    async def _inspect_mod_upload(
        app_name: str, request: Request,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        access_token: str | None = None,
    ) -> dict[str, object]:
        return await _receive_mod_upload(app_name, request, placement, access_token, inspect=True)

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/upload/{{upload_id}}/apply")
    async def _apply_mod_upload(
        app_name: str, upload_id: str, request: Request, selection: NodeModUploadSelection,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        try:
            result = await mod_service.apply_mod_upload(
                app=app, actor_user_id=actor_user_id, upload_id=upload_id, names=selection.names,
                replace_names=selection.replace_names,
            )
        except (RunningAppModMutationError, FileExistsError) as xcp:
            raise HTTPException(409, str(xcp)) from xcp
        except InsufficientDiskSpaceError as xcp:
            raise HTTPException(507, str(xcp)) from xcp
        except ValueError as xcp:
            raise HTTPException(400, str(xcp)) from xcp
        audit_log(
            "mod.file_uploaded", actor_user_id=actor_user_id, node_name=auth.node_name,
            app_name=app.name, mod_name=",".join(mod.name for mod in result.mods),
            required_level=(Power_Level.sudo if any(mod.coremod for mod in result.mods) else Power_Level.user).name,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/upload/{{upload_id}}/discard")
    async def _discard_mod_upload(
        app_name: str, upload_id: str, request: Request, access_token: str | None = None,
    ) -> dict[str, bool]:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        await mod_service.discard_mod_upload(
            app=resolve_app(app_name), actor_user_id=auth.require_actor(context).require_actor_user_id(), upload_id=upload_id,
        )
        return {"discarded": True}

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/install-link")
    async def _install_mod_link(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod link install request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        install_request = NodeModPortalInstallRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        result = await mod_service.install_mod_from_link(
            app=app,
            url=install_request.url,
            actor_user_id=actor_user_id,
            selected_mod_ids=install_request.selected_mod_ids,
            version=install_request.version,
        )
        audit_log(
            "mod.link_installed",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            mod_name=",".join(mod.name for mod in result.mods),
            required_level=Power_Level.user.name,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/resolve-link")
    async def _resolve_mod_link(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod link resolve request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        resolve_request = NodeModPortalInstallRequest.model_validate(payload)
        app = resolve_app(app_name)
        result = await mod_service.resolve_mod_link_dependencies(
            app=app,
            url=resolve_request.url,
            version=resolve_request.version,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/resolve-link/versions")
    async def _resolve_mod_link_versions(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod link version list request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        resolve_request = NodeModPortalInstallRequest.model_validate(payload)
        app = resolve_app(app_name)
        result = await mod_service.list_mod_link_versions(app=app, url=resolve_request.url)
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/mutate")
    async def _mutate_mod(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod mutation request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        mutation_request = NodeModMutationRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        result = await mod_service.mutate_mod(
            app=app,
            mod_name=mod_name,
            action=mutation_request.action,
            actor_user_id=actor_user_id,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/check-update")
    async def _check_mod_update(
        app_name: str,
        mod_name: str,
        request: Request,
        version: str | None = None,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod update check request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        update_request = NodeModUpdateRequest.model_validate({"version": version})
        app = resolve_app(app_name)
        result = await mod_service.check_mod_update(app=app, mod_name=mod_name, version=update_request.version)
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/versions")
    async def _list_mod_versions(
        app_name: str,
        mod_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod version list request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        app = resolve_app(app_name)
        result = await mod_service.list_installed_mod_versions(app=app, mod_name=mod_name)
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/update")
    async def _update_mod(
        app_name: str,
        mod_name: str,
        request: Request,
        payload: dict[str, object] | None = None,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod update request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        update_request = NodeModUpdateRequest.model_validate(payload or {})
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        result = await mod_service.update_mod(
            app=app,
            mod_name=mod_name,
            actor_user_id=actor_user_id,
            version=update_request.version,
        )
        audit_log(
            "mod.updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            mod_name=",".join(mod.name for mod in result.mods),
            required_level=Power_Level.user.name,
        )
        return result.to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/properties")
    async def _update_mod_properties(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API mod properties update request: node=%s app=%s mod=%s",
            auth.node_name,
            app_name,
            mod_name,
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        update_request = NodeModPropertiesUpdateRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.update_mod_properties(
            app=resolve_app(app_name),
            mod_name=mod_name,
            update=update_request,
            actor_user_id=actor_user_id,
        )
        return result.to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/notes")
    async def _update_mod_notes(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        update_request = NodeModNotesUpdateRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.update_mod_notes(
            app=resolve_app(app_name),
            mod_name=mod_name,
            notes=update_request.notes,
            actor_user_id=actor_user_id,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/launcher-metadata")
    async def _fetch_mod_launcher_metadata(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        fetch_request = NodeModMetadataFetchRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        resolution = await mod_service.fetch_mod_launcher_metadata(
            app=resolve_app(app_name),
            mod_name=mod_name,
            fetch_request=fetch_request,
            actor_user_id=actor_user_id,
        )
        return resolution.model_dump(mode="json")

    @nicegui_app.post(
        f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/launcher-metadata/resolve"
    )
    async def _resolve_mod_launcher_metadata(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        resolve_request = NodeModMetadataResolveRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        discovery = await mod_service.resolve_mod_launcher_metadata(
            app=resolve_app(app_name),
            mod_name=mod_name,
            resolve_request=resolve_request,
            actor_user_id=actor_user_id,
        )
        return discovery.model_dump(mode="json")

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/{{mod_name}}/mod-pages/resolve")
    async def _resolve_mod_pages(
        app_name: str,
        mod_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        resolve_request = NodeModPageResolveRequest.model_validate(payload)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        discovery = await mod_service.find_mod_pages(
            app=resolve_app(app_name),
            mod_name=mod_name,
            resolve_request=resolve_request,
            actor_user_id=actor_user_id,
        )
        return discovery.model_dump(mode="json")

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/metadata/discover")
    async def _discover_bulk_mod_metadata(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        discovery_request = NodeBulkLauncherMetadataRequest.model_validate(payload)
        app = resolve_app(app_name)
        operation = await mod_service.start_bulk_metadata_discovery(
            app=app,
            discovery_request=discovery_request,
            actor_user_id=actor_user_id,
        )
        return operation_api.get_operation(
            operation_id=operation.operation_id,
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            app_name=app.name,
        ).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/metadata/apply")
    async def _apply_bulk_mod_metadata(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        apply_request = NodeBulkLauncherMetadataApplyRequest.model_validate(payload)
        app = resolve_app(app_name)
        operation = await mod_service.start_bulk_metadata_apply(
            app=app,
            apply_request=apply_request,
            actor_user_id=actor_user_id,
        )
        return operation_api.get_operation(
            operation_id=operation.operation_id,
            kind=NodeOperationKind.MOD_METADATA_APPLY,
            app_name=app.name,
        ).to_mapping()

    @nicegui_app.get(
        f"{api_prefix}/apps/{{app_name}}/mods/metadata/discover/{{operation_id}}/result"
    )
    async def _bulk_mod_metadata_discovery_result(
        app_name: str,
        operation_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        discovery = await mod_service.bulk_metadata_discovery_result(
            app=resolve_app(app_name),
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )
        return discovery.model_dump(mode="json")

    @nicegui_app.get(
        f"{api_prefix}/apps/{{app_name}}/mods/metadata/apply/{{operation_id}}/result"
    )
    async def _bulk_mod_metadata_apply_result(
        app_name: str,
        operation_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_WRITE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await mod_service.bulk_metadata_apply_result(
            app=resolve_app(app_name),
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )
        return result.model_dump(mode="json")

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/mods/client-pack-config")
    async def _update_client_pack_config(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API client-pack configuration request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        return await client_packs.update_config(
            app=resolve_app(app_name),
            update=NodeClientPackConfigUpdateRequest.model_validate(payload),
            actor_user_id=actor_user_id,
        )

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mods/client-pack-config/publish")
    async def _publish_client_pack_config(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_WRITE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        return await client_packs.publish_config(
            app=resolve_app(app_name),
            update=NodeClientPackPublishRequest.model_validate(payload),
            actor_user_id=actor_user_id,
        )
