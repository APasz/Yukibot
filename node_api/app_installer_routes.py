"""HTTP routes for the node’s exclusive installation job."""

from __future__ import annotations

import logging
from typing import Annotated, Protocol

from fastapi import Body, FastAPI, Request, Response
from pydantic import ValidationError

from _audit import audit_log
from _security import Power_Level
from apps._install_types import AppInstallInput, FactorioCredentialKind
from apps.factorio.installation import FactorioInstallCredentials
from .app_install_models import (
    InstallAvailability,
    NodeAppInstallCatalog,
    NodeAppInstallPreflight,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallStatus,
    NodeFactorioCredentialSources,
)
from .request_auth import NodeRequestContext
from .route_contracts import HttpExceptionFactory
from node_auth import NodeApiScope


class NodeAppInstallerRouteService(Protocol):
    """The small installation interface consumed by the HTTP registrar."""

    async def build_catalog(self) -> NodeAppInstallCatalog: ...

    async def build_recipe(self, *, scope: str) -> NodeAppInstallRecipe: ...

    async def factorio_credential_sources(self, *, actor_user_id: int) -> NodeFactorioCredentialSources: ...

    async def factorio_credentials(
        self, *, actor_user_id: int, app_name: str, kind: FactorioCredentialKind,
    ) -> FactorioInstallCredentials: ...

    async def preflight_install(
        self,
        *,
        request: NodeAppInstallRequest,
        actor_user_id: int,
    ) -> NodeAppInstallPreflight: ...

    async def start_install(
        self,
        *,
        request: NodeAppInstallRequest,
        actor_user_id: int,
    ) -> NodeAppInstallStatus: ...

    def availability(self) -> InstallAvailability: ...

    def install_status(self, *, job_id: str) -> NodeAppInstallStatus: ...

    async def cancel_install(
        self,
        *,
        job_id: str,
        actor_user_id: int,
    ) -> NodeAppInstallStatus: ...


class NodeAppInstallerRouteAuth(Protocol):
    """The authentication operations used by app-installer routes."""

    @property
    def node_name(self) -> str: ...

    def require_access(
        self,
        request: Request,
        access_token: str | None,
        *,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext: ...

    def require_actor(self, context: NodeRequestContext) -> NodeRequestContext: ...


def register_app_installer_routes(
    nicegui_app: FastAPI,
    *,
    auth: NodeAppInstallerRouteAuth,
    installer: NodeAppInstallerRouteService,
    api_prefix: str,
    http_exception: HttpExceptionFactory,
    traffic_log: logging.Logger,
) -> None:
    """Register the Sudo-only app installation catalogue and job endpoints."""

    @nicegui_app.get(f"{api_prefix}/app-installer")
    async def _catalog(request: Request, access_token: str | None = None) -> dict[str, object]:
        traffic_log.info("Node API app installer catalog request: node=%s", auth.node_name)
        auth.require_access(request, access_token, app_name=None, scopes=(NodeApiScope.APP_MANAGE,))
        return (await installer.build_catalog()).to_mapping()

    @nicegui_app.get(f"{api_prefix}/app-installer/apps/{{scope}}")
    async def _recipe(scope: str, request: Request, access_token: str | None = None) -> dict[str, object]:
        traffic_log.info(
            "Node API app installer recipe request: node=%s scope=%s",
            auth.node_name,
            scope,
        )
        auth.require_access(request, access_token, app_name=None, scopes=(NodeApiScope.APP_MANAGE,))
        try:
            return (await installer.build_recipe(scope=scope)).to_mapping()
        except ValueError as xcp:
            raise http_exception(404, str(xcp)) from xcp

    @nicegui_app.get(f"{api_prefix}/app-installer/factorio/credential-sources")
    async def _credential_sources(request: Request, access_token: str | None = None) -> dict[str, object]:
        context = auth.require_access(request, access_token, app_name=None, scopes=(NodeApiScope.APP_MANAGE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        try:
            sources = await installer.factorio_credential_sources(actor_user_id=actor_user_id)
        except PermissionError as error:
            raise http_exception(403, str(error)) from None
        return sources.model_dump(mode="json")

    @nicegui_app.post(f"{api_prefix}/app-installer/factorio/credentials/{{app_name}}")
    async def _credentials(
        app_name: str, kind: FactorioCredentialKind, request: Request, response: Response, access_token: str | None = None,
    ) -> dict[AppInstallInput, str]:
        response.headers["Cache-Control"] = "no-store"
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.APP_MANAGE,))
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        try:
            credentials = await installer.factorio_credentials(actor_user_id=actor_user_id, app_name=app_name, kind=kind)
        except PermissionError as error:
            raise http_exception(403, str(error)) from None
        except LookupError:
            raise http_exception(404, "The source Factorio instance was not found.") from None
        except ValueError as error:
            raise http_exception(400, str(error)) from None
        return credentials.to_inputs()

    @nicegui_app.post(f"{api_prefix}/app-installer/jobs")
    async def _start_job(
        request: Request,
        payload: Annotated[object, Body()],
        access_token: str | None = None,
    ) -> dict[str, object]:
        install_request = _install_request_from_payload(payload=payload, http_exception=http_exception)
        traffic_log.info(
            "Node API app installer start request: node=%s scope=%s",
            auth.node_name,
            install_request.scope,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=None,
            scopes=(NodeApiScope.APP_MANAGE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        try:
            status = await installer.start_install(
                request=install_request,
                actor_user_id=actor_user_id,
            )
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        except RuntimeError as xcp:
            raise http_exception(409, str(xcp)) from xcp
        audit_log(
            "app.install_started",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_scope=install_request.scope,
            instance_key=install_request.instance_key,
            branch_id=install_request.branch_id,
            job_id=status.job_id,
            required_level=Power_Level.sudo.name,
        )
        return status.to_mapping()

    @nicegui_app.post(f"{api_prefix}/app-installer/preflight")
    async def _preflight(
        request: Request,
        payload: Annotated[object, Body()],
        access_token: str | None = None,
    ) -> dict[str, str]:
        install_request = _install_request_from_payload(payload=payload, http_exception=http_exception)
        traffic_log.info(
            "Node API app installer preflight request: node=%s scope=%s",
            auth.node_name,
            install_request.scope,
        )
        context = auth.require_access(
            request,
            access_token,
            app_name=None,
            scopes=(NodeApiScope.APP_MANAGE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        try:
            result = await installer.preflight_install(
                request=install_request,
                actor_user_id=actor_user_id,
            )
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/app-installer/availability")
    async def _availability(request: Request, access_token: str | None = None) -> InstallAvailability:
        auth.require_access(request, access_token, app_name=None, scopes=(NodeApiScope.APP_MANAGE,))
        return installer.availability()

    @nicegui_app.get(f"{api_prefix}/app-installer/jobs/{{job_id}}")
    async def _job_status(
        job_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API app installer status request: node=%s job=%s", auth.node_name, job_id)
        auth.require_access(request, access_token, app_name=None, scopes=(NodeApiScope.APP_MANAGE,))
        try:
            return installer.install_status(job_id=job_id).to_mapping()
        except LookupError as xcp:
            raise http_exception(404, "Install job was not found.") from xcp

    @nicegui_app.post(f"{api_prefix}/app-installer/jobs/{{job_id}}/cancel")
    async def _cancel_job(
        job_id: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API app installer cancellation request: node=%s job=%s", auth.node_name, job_id)
        context = auth.require_access(
            request,
            access_token,
            app_name=None,
            scopes=(NodeApiScope.APP_MANAGE,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        try:
            status = await installer.cancel_install(
                job_id=job_id,
                actor_user_id=actor_user_id,
            )
        except LookupError as xcp:
            raise http_exception(404, "Install job was not found.") from xcp
        audit_log(
            "app.install_cancel_requested",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            job_id=status.job_id,
            required_level=Power_Level.sudo.name,
        )
        return status.to_mapping()


def _install_request_from_payload(
    *,
    payload: object,
    http_exception: HttpExceptionFactory,
) -> NodeAppInstallRequest:
    if not isinstance(payload, dict):
        raise http_exception(400, "App install request is invalid.")
    try:
        return NodeAppInstallRequest.model_validate(payload)
    except (TypeError, ValidationError):
        # Pydantic error details retain submitted input, which may be a secret token.
        raise http_exception(400, "App install request is invalid.") from None


__all__: tuple[str, ...] = ("register_app_installer_routes",)
