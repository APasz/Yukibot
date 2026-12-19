"""HTTP registration for configs, Factorio files, saves, and blueprints."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, cast

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.datastructures import FormData, UploadFile as StarletteUploadFile

from _audit import audit_log
from _security import Power_Level
from apps._app import App
from apps.factorio.node_api import (
    FactorioNodeApiService,
    NodeFactorioGenerationUpdateRequest,
    NodeFactorioMapExchangeImportRequest,
)
from apps.satisfactory.node_api import NodeBlueprintMutationResult, SatisfactoryBlueprintService
from .files import (
    NodeConfigCreateRequest,
    NodeConfigWriteRequest,
    NodeSaveBatchMutationResult,
    NodeSaveMutationResult,
    NodeSaveRenameRequest,
    NodeSaveUploadTransport,
)
from .storage_service import NodeStorageService
from .downloads import NodeDownloadStore
from .route_contracts import HttpExceptionFactory, NodeAuthenticatedRouteService
from node_auth import NodeApiScope


FACTORIO_MOD_SETTINGS_ACCESS_LEVEL = Power_Level.sudo
FACTORIO_GENERATION_ACCESS_LEVEL = Power_Level.sudo


def _upload_form_text(form: FormData, name: str, *, required: bool = False) -> str | None:
    value = form.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise HTTPException(422, f"Upload field {name!r} must be text{' and must not be empty' if required else ''}.")
    return value


def _save_upload_files(form: FormData, *, multiple: bool) -> list[UploadFile]:
    values = form.getlist("upload")
    if not values or (not multiple and len(values) != 1) or any(
        not isinstance(value, StarletteUploadFile) for value in values
    ):
        raise HTTPException(422, "Select one or more save files." if multiple else "Select exactly one save file.")
    return cast(list[UploadFile], values)


def _save_upload_transport(form: FormData) -> NodeSaveUploadTransport:
    value = _upload_form_text(form, "upload_transport")
    try:
        return NodeSaveUploadTransport.DIRECT if value is None else NodeSaveUploadTransport(value)
    except ValueError as xcp:
        raise HTTPException(422, "Invalid save upload transport.") from xcp


def register_storage_routes(
    nicegui_app: FastAPI,
    *,
    auth: NodeAuthenticatedRouteService,
    resolve_app: Callable[[str], App],
    storage: NodeStorageService,
    factorio: FactorioNodeApiService,
    blueprints: SatisfactoryBlueprintService,
    api_prefix: str,
    http_exception: HttpExceptionFactory,
    traffic_log: logging.Logger,
    downloads: NodeDownloadStore | None = None,
) -> None:
    """Register all app-scoped storage and file-management endpoints."""
    download_store = downloads if downloads is not None else NodeDownloadStore()
    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/configs")
    async def _list_configs(app_name: str, request: Request, access_token: str | None = None) -> dict[str, object]:
        traffic_log.info("Node API config list request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        actor_user_id = auth.resolve_actor_if_available(context).actor_user_id
        return storage.build_config_list(app=app, actor_user_id=actor_user_id).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/configs")
    async def _create_config(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API config create request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        create_request = NodeConfigCreateRequest.model_validate(payload)
        app = resolve_app(app_name)
        try:
            required_level = app.config_file_write_level_for_root(create_request.root_id)
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        context = await auth.require_actor_level(
            context,
            required_level,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = storage.create_config_file(
            app=app,
            root_id=create_request.root_id,
            relative_path=create_request.relative_path,
            content=create_request.content,
        )
        audit_log(
            "config.file_created",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            config_id=result.config.id,
            required_level=required_level.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/factorio/mod-settings")
    async def _factorio_mod_settings_state(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio mod settings state request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        await auth.require_actor_level(context, FACTORIO_MOD_SETTINGS_ACCESS_LEVEL)
        return factorio.mod_settings_state(app=app).to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/factorio/generation")
    async def _factorio_generation_state(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio generation state request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        await auth.require_actor_level(context, FACTORIO_GENERATION_ACCESS_LEVEL)
        return factorio.generation_state(app=app).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/factorio/generation")
    async def _update_factorio_generation(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio generation update request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            FACTORIO_GENERATION_ACCESS_LEVEL,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = factorio.update_generation(
            app=app,
            update=NodeFactorioGenerationUpdateRequest.model_validate(payload),
        )
        audit_log(
            "factorio.generation_updated",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            required_level=FACTORIO_GENERATION_ACCESS_LEVEL.name,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/factorio/generation/map-exchange-string")
    async def _import_factorio_map_exchange_string(
        app_name: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio map exchange import request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            FACTORIO_GENERATION_ACCESS_LEVEL,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await factorio.import_map_exchange_string(
            app=app,
            import_request=NodeFactorioMapExchangeImportRequest.model_validate(payload),
        )
        audit_log(
            "factorio.map_exchange_imported",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            required_level=FACTORIO_GENERATION_ACCESS_LEVEL.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/factorio/generation/map-exchange-string")
    async def _export_factorio_map_exchange_string(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio map exchange export request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        await auth.require_actor_level(context, FACTORIO_GENERATION_ACCESS_LEVEL)
        return (await factorio.export_map_exchange_string(app=app)).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/factorio/generation/running-world")
    async def _sync_factorio_generation_from_running_world(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API Factorio running-world generation sync request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            FACTORIO_GENERATION_ACCESS_LEVEL,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await factorio.sync_generation_from_running_world(app=app)
        audit_log(
            "factorio.running_world_generation_synced",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            required_level=FACTORIO_GENERATION_ACCESS_LEVEL.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/factorio/mod-settings/download")
    async def _download_factorio_mod_settings(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> FileResponse:
        traffic_log.info("Node API Factorio mod settings download request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        await auth.require_actor_level(context, FACTORIO_MOD_SETTINGS_ACCESS_LEVEL)
        return factorio.mod_settings_download_response(app=app)

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/factorio/mod-settings/upload")
    async def _upload_factorio_mod_settings(
        app_name: str,
        request: Request,
        upload: Annotated[UploadFile, File()],
        filename: Annotated[str | None, Form()] = None,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio mod settings upload request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            FACTORIO_MOD_SETTINGS_ACCESS_LEVEL,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = await factorio.upload_mod_settings(
            app=app,
            upload=upload,
            upload_name=filename or upload.filename or "",
        )
        audit_log(
            "factorio.mod_settings_uploaded",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            required_level=FACTORIO_MOD_SETTINGS_ACCESS_LEVEL.name,
        )
        return result.to_mapping()

    @nicegui_app.delete(f"{api_prefix}/apps/{{app_name}}/factorio/mod-settings")
    async def _delete_factorio_mod_settings(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API Factorio mod settings delete request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            FACTORIO_MOD_SETTINGS_ACCESS_LEVEL,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = factorio.delete_mod_settings(app=app)
        audit_log(
            "factorio.mod_settings_deleted",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            required_level=FACTORIO_MOD_SETTINGS_ACCESS_LEVEL.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/configs/roots/{{root_id}}/download")
    async def _download_config_root(
        app_name: str,
        root_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> Response:
        traffic_log.info(
            "Node API config root download request: node=%s app=%s root=%s",
            auth.node_name,
            app_name,
            root_id,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        try:
            required_level = app.config_file_read_level_for_root(root_id)
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        context = await auth.require_actor_level(
            context,
            required_level,
        )
        actor_user_id = auth.resolve_actor_if_available(context).actor_user_id
        return await download_store.response(
            request=request, context=context,
            build=lambda: storage.build_config_root_download_response(
                app=app, root_id=root_id, actor_user_id=actor_user_id,
            ),
        )

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/configs/{{config_id:path}}")
    async def _read_config(
        app_name: str,
        config_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API config read request: node=%s app=%s config=%s", auth.node_name, app_name, config_id
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_READ,),
        )
        app = resolve_app(app_name)
        try:
            required_level = app.config_file_read_level_for_id(config_id)
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        await auth.require_actor_level(context, required_level)
        return storage.read_config_file(app=app, config_id=config_id).to_mapping()

    @nicegui_app.put(f"{api_prefix}/apps/{{app_name}}/configs/{{config_id:path}}")
    async def _write_config(
        app_name: str,
        config_id: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API config write request: node=%s app=%s config=%s", auth.node_name, app_name, config_id
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        write_request = NodeConfigWriteRequest.model_validate(payload)
        app = resolve_app(app_name)
        try:
            required_level = app.config_file_write_level_for_id(config_id)
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        context = await auth.require_actor_level(context, required_level)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = storage.write_config_file(
            app=app,
            config_id=config_id,
            content=write_request.content,
        )
        audit_log(
            "config.file_written",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            config_id=config_id,
            required_level=required_level.name,
        )
        return result.to_mapping()

    @nicegui_app.delete(f"{api_prefix}/apps/{{app_name}}/configs/{{config_id:path}}")
    async def _delete_config(
        app_name: str,
        config_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API config delete request: node=%s app=%s config=%s", auth.node_name, app_name, config_id
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.CONFIGS_WRITE,),
        )
        app = resolve_app(app_name)
        try:
            required_level = app.config_file_write_level_for_id(config_id)
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        context = await auth.require_actor_level(context, required_level)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = storage.delete_config_file(app=app, config_id=config_id)
        audit_log(
            "config.file_deleted",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            config_id=result.config_id,
            required_level=required_level.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/saves")
    async def _list_saves(app_name: str, request: Request, access_token: str | None = None) -> dict[str, object]:
        traffic_log.info("Node API save list request: node=%s app=%s", auth.node_name, app_name)
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.SAVES_READ,))
        app = resolve_app(app_name)
        return (await storage.build_save_list(app)).to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/saves/{{save_id:path}}/download")
    async def _download_save(
        app_name: str,
        save_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> Response:
        traffic_log.info(
            "Node API save download request: node=%s app=%s save=%s", auth.node_name, app_name, save_id
        )
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.SAVES_DOWNLOAD,))
        app = resolve_app(app_name)
        return await download_store.response(
            request=request, context=context, build=lambda: storage.build_save_download_response(app=app, save_id=save_id),
        )

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/saves/upload")
    async def _upload_save(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        # Authorise before multipart parsing so a token can expire during a slow transfer.
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.SAVES_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            app.save_file_write_level,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        async with request.form() as form:
            root_id = _upload_form_text(form, "root_id", required=True)
            assert root_id is not None
            upload = _save_upload_files(form, multiple=False)[0]
            filename = _upload_form_text(form, "filename")
            upload_transport = _save_upload_transport(form)
            traffic_log.info(
                "Node API save upload received: node=%s app=%s root=%s transport=%s bytes=%s",
                auth.node_name, app_name, root_id, upload_transport.value, upload.size,
            )
            result: NodeSaveMutationResult = await storage.upload_save_file(
                app=app, root_id=root_id, upload=upload, upload_name=filename,
                actor_user_id=actor_user_id, upload_transport=upload_transport,
            )
        audit_log(
            "save.file_uploaded",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            save_id=result.save.id,
            root_id=root_id,
            required_level=app.save_file_write_level.name,
            upload_transport=upload_transport.value,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/saves/upload-inferred")
    async def _upload_saves_to_inferred_roots(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.SAVES_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            app.save_file_write_level,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        async with request.form() as form:
            uploads = _save_upload_files(form, multiple=True)
            upload_transport = _save_upload_transport(form)
            traffic_log.info(
                "Node API inferred save upload received: node=%s app=%s uploads=%s transport=%s bytes=%s",
                auth.node_name, app_name, len(uploads), upload_transport.value,
                sum(upload.size or 0 for upload in uploads),
            )
            result: NodeSaveBatchMutationResult = await storage.upload_save_files_to_inferred_roots(
                app=app, uploads=uploads, actor_user_id=actor_user_id, upload_transport=upload_transport,
            )
        audit_log(
            "save.files_uploaded",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            save_ids=tuple(save.id for save in result.saves),
            root_ids=tuple(save.root_id for save in result.saves),
            required_level=app.save_file_write_level.name,
            upload_transport=upload_transport.value,
        )
        return result.to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/saves/{{save_id:path}}/rename")
    async def _rename_save(
        app_name: str,
        save_id: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API save rename request: node=%s app=%s save=%s", auth.node_name, app_name, save_id)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.SAVES_WRITE,),
        )
        rename_request: NodeSaveRenameRequest = NodeSaveRenameRequest.model_validate(payload)
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            app.save_file_write_level,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result: NodeSaveMutationResult = await storage.rename_save_file(
            app=app,
            save_id=save_id,
            new_name=rename_request.new_name,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "save.file_renamed",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            save_id=save_id,
            destination_save_id=result.save.id,
            required_level=app.save_file_write_level.name,
        )
        return result.to_mapping()

    @nicegui_app.delete(f"{api_prefix}/apps/{{app_name}}/saves/{{save_id:path}}")
    async def _delete_save(
        app_name: str,
        save_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API save delete request: node=%s app=%s save=%s", auth.node_name, app_name, save_id)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.SAVES_WRITE,),
        )
        app = resolve_app(app_name)
        context = await auth.require_actor_level(
            context,
            app.save_file_write_level,
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result: NodeSaveMutationResult = await storage.delete_save_file(
            app=app,
            save_id=save_id,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "save.file_deleted",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            save_id=save_id,
            required_level=app.save_file_write_level.name,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/blueprints")
    async def _list_blueprints(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API blueprint list request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.BLUEPRINTS_READ,),
        )
        app = resolve_app(app_name)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        return blueprints.build_list(app=app, actor_user_id=actor_user_id).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/blueprints/upload")
    async def _upload_blueprint(
        app_name: str,
        request: Request,
        session_name: Annotated[str, Form()],
        upload: Annotated[list[UploadFile], File()],
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API blueprint upload request: node=%s app=%s session=%s",
            auth.node_name,
            app_name,
            session_name,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.BLUEPRINTS_WRITE,),
        )
        app = resolve_app(app_name)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result: NodeBlueprintMutationResult = await blueprints.upload_files(
            app=app,
            session_name=session_name,
            uploads=upload,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "blueprint.file_uploaded",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            blueprint_id=result.blueprint.id,
            session_name=session_name,
        )
        return result.to_mapping()

    @nicegui_app.delete(f"{api_prefix}/apps/{{app_name}}/blueprints/{{blueprint_id:path}}")
    async def _delete_blueprint(
        app_name: str,
        blueprint_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API blueprint delete request: node=%s app=%s blueprint=%s",
            auth.node_name,
            app_name,
            blueprint_id,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(NodeApiScope.BLUEPRINTS_WRITE,),
        )
        app = resolve_app(app_name)
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        result = blueprints.delete_file(
            app=app,
            blueprint_id=blueprint_id,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "blueprint.file_deleted",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            blueprint_id=blueprint_id,
        )
        return result.to_mapping()
