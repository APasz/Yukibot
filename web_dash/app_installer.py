"""Session-authenticated browser services for recipe-driven app installation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import cast
from urllib.parse import quote

from fastapi import HTTPException, Request

from apps._install_types import (
    INSTALL_PREFLIGHT_SECRET, AppInstallInput, CredentialScope, InstallableLoader, MinecraftLoaderCatalog,
    require_loader_support,
)
from apps.beammp.configuration import validate_auth_key
from apps.factorio.installation import factorio_install_credentials
from _security import Power_Level
from mod_web_auth import ModWebUser
from node_api.app_install_models import (
    NodeAppInstallCatalog,
    NodeAppInstallPreflight,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallStatus,
    NodeCredentialSources,
)
from node_auth import NodeApiScope
from web_api.app_installer_routes import (
    InstallAvailability,
    InstallerConfiguration,
    InstallerNode,
    InstallJob,
    InstallRequest,
    InstallerCredentialNode,
    InstallerCredentialReference,
)

from .browser import browser_deployment
from .links import mod_web_node_app_path
from .node_transport import NodeHttpError
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink

_INSTALL_REQUEST_TIMEOUT_SECONDS = 45.0
_CREDENTIAL_REQUEST_TIMEOUT_SECONDS = 10.0


def _node_choices[T](payload: Mapping[str, object], parse: Callable[[Mapping[str, object]], T], label: str) -> T:
    """Keep malformed node data out of user-facing validation errors."""
    try:
        return parse(payload)
    except (TypeError, ValueError):
        raise HTTPException(502, f"The node returned an invalid {label}.") from None


def _redact_install_error_detail(
    error: Exception | str,
    *,
    inputs: Mapping[AppInstallInput, str],
) -> str:
    """Remove submitted secret recipe values from a locally displayed error."""

    detail = str(error)
    secret_values: set[str] = set()
    for input_key, value in inputs.items():
        if input_key.is_secret:
            secret_values.update((value, value.strip()))
    secret_values.discard("")
    for value in sorted(secret_values, key=len, reverse=True):
        detail = detail.replace(value, "[REDACTED]")
    return detail


def _preflight_install_request(request: NodeAppInstallRequest) -> NodeAppInstallRequest:
    """Replace write-only values before a non-mutating remote preflight check."""

    return request.model_copy(
        update={
            "inputs": {
                input_key: (
                    INSTALL_PREFLIGHT_SECRET
                    if input_key.is_secret
                    else value
                )
                for input_key, value in request.inputs.items()
            }
        }
    )


def _validate_preflight_result(
    *,
    result: NodeAppInstallPreflight,
    node_name: str,
    scope: str,
) -> None:
    """Ensure a remote preflight response still belongs to the selected target."""

    if result.node.casefold() != node_name.casefold():
        raise ValueError(
            "The selected node returned a preflight result for a different node."
        )
    if result.scope.casefold() != scope.casefold():
        raise ValueError(
            "The selected node returned a preflight result for a different app."
        )


class ModWebAppInstallerMixin(ModWebServiceSupport):
    """Send each install and status read directly to its owning node."""

    def _installer_user(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=Power_Level.sudo)

    def authorize_installer(self, request: Request) -> None:
        """Check page access without building a browser configuration."""
        self._installer_user(request)

    def _installer_node(self, node_name: str) -> ModWebNodeLink:
        for node in self._node_links():
            if (
                node.node_name.casefold() == node_name.casefold()
                and not self._node_is_portal(node)
            ):
                return node
        raise HTTPException(404, "App node is unavailable.")

    async def installer_availability(self, request: Request, node_name: str) -> InstallAvailability:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors():
            if node.is_current:
                return self._node_api.app_installer.availability()
            payload = await self._remote_json_async(
                node=node, app_name=None, path="/app-installer/availability",
                scopes=(NodeApiScope.APP_MANAGE,), user=user,
            )
            result = InstallAvailability.model_validate(payload)
            if result.node.casefold() != node.node_name.casefold():
                raise RuntimeError("The selected node returned availability for a different node.")
            return result

    def installer_configuration(self, request: Request) -> InstallerConfiguration:
        user = self._installer_user(request)
        return InstallerConfiguration(
            identity=self.browser_identity_for(user),
            deployment=browser_deployment(),
            nodes=tuple(
                InstallerNode(
                    node_name=node.node_name,
                    label=node.label,
                    avatar_uri=self._node_bot_avatar_uri(node_name=node.node_name, allow_local_icon=True),
                    color_hex=self._node_role_color_hex(node_name=node.node_name),
                )
                for node in self._node_links()
                if not self._node_is_portal(node)
            ),
        )

    @staticmethod
    @asynccontextmanager
    async def _installer_errors(
        inputs: Mapping[AppInstallInput, str] | None = None,
    ) -> AsyncGenerator[None]:
        try:
            yield
        except Exception as error:
            if isinstance(error, HTTPException | NodeHttpError):
                code = error.status_code
                detail = str(error.detail)
            else:
                if isinstance(error, PermissionError):
                    code = 403
                elif isinstance(error, LookupError):
                    code = 404
                elif isinstance(error, ValueError):
                    code = 400
                elif isinstance(error, RuntimeError):
                    code = 409
                else:
                    code = 502
                detail = str(error)
            detail = _redact_install_error_detail(detail, inputs=inputs or {})
            raise HTTPException(
                code,
                detail or "The app node could not complete this request.",
                headers=error.headers if isinstance(error, HTTPException) else None,
            ) from None

    async def installer_catalog(
        self, request: Request, node_name: str
    ) -> NodeAppInstallCatalog:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors():
            catalog = await self._app_install_catalog(node=node, user=user)
            if catalog.node.casefold() != node.node_name.casefold():
                raise RuntimeError(
                    "The selected node returned app choices for a different node."
                )
            return catalog

    async def installer_recipe(
        self, request: Request, node_name: str, scope: str
    ) -> NodeAppInstallRecipe:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors():
            recipe = await self._app_install_recipe(node=node, scope=scope, user=user)
            if recipe.scope.casefold() != scope.casefold():
                raise RuntimeError(
                    "The selected node returned release options for a different app."
                )
            return recipe

    async def installer_minecraft_loaders(
        self, request: Request, node_name: str, game_version: str, loader: InstallableLoader,
    ) -> MinecraftLoaderCatalog:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors():
            if node.is_current:
                return await self._node_api.app_installer.minecraft_loaders(game_version, loader)
            require_loader_support(game_version, loader)
            payload = await self._remote_json_async(
                node=node, app_name=None,
                path=f"/app-installer/minecraft/{quote(game_version, safe='')}/loaders/{loader.value}",
                timeout=_INSTALL_REQUEST_TIMEOUT_SECONDS, scopes=(NodeApiScope.APP_MANAGE,), user=user,
            )
            catalog = _node_choices(payload, MinecraftLoaderCatalog.model_validate, "loader list")
            if catalog.game_version != game_version or catalog.loader != loader:
                raise RuntimeError("The selected node returned builds for a different release or loader.")
            return catalog

    async def installer_preflight(
        self, request: Request, node_name: str, payload: InstallRequest
    ) -> NodeAppInstallPreflight:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors(payload.inputs):
            resolved = await self._resolve_installer_credentials(payload=payload, user=user, preflight=True)
            result = await self._preflight_app_install(
                node=node, request=_preflight_install_request(resolved), user=user
            )
            _validate_preflight_result(
                result=result, node_name=node.node_name, scope=payload.scope
            )
            return result

    @staticmethod
    def _installer_job_view(
        node: ModWebNodeLink, status: NodeAppInstallStatus
    ) -> InstallJob:
        if status.node.casefold() != node.node_name.casefold():
            raise RuntimeError(
                "The selected node returned an install for a different node."
            )
        return InstallJob(
            status=status,
            running=status.running,
            app_url=mod_web_node_app_path(node.node_name, status.app_name)
            if status.app_name is not None
            else None,
        )

    async def installer_start(
        self, request: Request, node_name: str, payload: InstallRequest
    ) -> InstallJob:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors(payload.inputs):
            resolved = await self._resolve_installer_credentials(payload=payload, user=user, preflight=False)
            async with self._installer_errors(resolved.inputs):
                status = await self._start_app_install(node=node, request=resolved, user=user)
                return self._installer_job_view(node, status)

    async def installer_credential_sources(self, request: Request, scope: CredentialScope) -> tuple[InstallerCredentialNode, ...]:
        user = self._installer_user(request)

        async def describe(node: ModWebNodeLink) -> InstallerCredentialNode:
            try:
                result = await self._credential_sources(node=node, user=user, scope=scope)
                return InstallerCredentialNode(node_name=node.node_name, label=node.label, sources=result.sources)
            except Exception:
                return InstallerCredentialNode(
                    node_name=node.node_name, label=node.label,
                    unavailable_reason="Saved authentication is unavailable. Check node access, connectivity and version.",
                )

        return tuple(await asyncio.gather(*(describe(node) for node in self._node_links() if not self._node_is_portal(node))))

    async def _credential_sources(self, *, node: ModWebNodeLink, user: ModWebUser, scope: CredentialScope) -> NodeCredentialSources:
        if node.is_current:
            result = await self._node_api.app_installer.credential_sources(actor_user_id=user.discord_id, scope=scope)
        else:
            try:
                payload = await self._remote_json_async(
                    node=node, app_name=None,
                    path=f"/app-installer/{scope}/credential-sources",
                    scopes=(NodeApiScope.APP_MANAGE,), user=user,
                    timeout=_CREDENTIAL_REQUEST_TIMEOUT_SECONDS,
                )
                result = NodeCredentialSources.model_validate(payload)
            except NodeHttpError as error:
                raise HTTPException(error.status_code, f"Could not list {scope.label} credentials on the source node.") from None
            except (TypeError, ValueError):
                raise ValueError(f"The source node returned invalid {scope.label} authentication choices.") from None
        if result.node.casefold() != node.node_name.casefold():
            raise ValueError("The source node returned authentication choices for a different node.")
        if any(CredentialScope.for_kind(kind) != scope for item in result.sources for kind in item.credential_kinds):
            raise ValueError("The source node returned authentication for a different game.")
        return result

    async def _resolve_installer_credentials(
        self, *, payload: InstallRequest, user: ModWebUser, preflight: bool,
    ) -> NodeAppInstallRequest:
        """Resolve references on the server, exposing only placeholders during preflight."""
        values = payload.model_dump(exclude={"credential_source"})
        source = payload.credential_source
        if source is None:
            return NodeAppInstallRequest.model_validate(values)
        scope = CredentialScope.for_kind(source.kind)
        node = self._installer_node(source.node_name)
        if preflight:
            sources = await self._credential_sources(node=node, user=user, scope=scope)
            metadata = next((item for item in sources.sources if item.app_name == source.app_name), None)
            if metadata is None or metadata.unavailable_reason or source.kind not in metadata.credential_kinds:
                raise ValueError(f"The selected {scope.label} authentication is no longer available. Refresh the source list.")
            inputs = {source.kind: INSTALL_PREFLIGHT_SECRET}
            if metadata.username:
                inputs[AppInstallInput.FACTORIO_USERNAME] = metadata.username
            values["inputs"] = inputs
        elif node.is_current:
            credentials = await self._node_api.app_installer.install_credentials(
                actor_user_id=user.discord_id, app_name=source.app_name, kind=source.kind,
            )
            values["inputs"] = credentials.to_inputs()
        else:
            try:
                values["inputs"] = await self._remote_json_async(
                    node=node, app_name=source.app_name,
                    path=f"/app-installer/{scope}/credentials/{quote(source.app_name, safe='')}?kind={source.kind.value}",
                    scopes=(NodeApiScope.APP_MANAGE,), user=user, method="POST", json_payload={},
                    timeout=_CREDENTIAL_REQUEST_TIMEOUT_SECONDS,
                )
            except NodeHttpError as error:
                raise HTTPException(error.status_code, f"Could not copy the selected {scope.label} authentication. Check the source instance and node access.") from None
        return self._validate_copied_credentials(values, source=source, preflight=preflight)

    @staticmethod
    def _validate_copied_credentials(
        values: Mapping[str, object], *, source: InstallerCredentialReference, preflight: bool,
    ) -> NodeAppInstallRequest:
        try:
            resolved = NodeAppInstallRequest.model_validate(values)
            expected = {source.kind}
            if resolved.public_listing:
                expected.add(AppInstallInput.FACTORIO_USERNAME)
            if resolved.inputs.keys() != expected:
                raise ValueError("Unexpected authentication fields.")
            if source.kind == AppInstallInput.BEAMMP_AUTH_KEY:
                validate_auth_key(resolved.inputs[source.kind], preflight=preflight)
            else:
                factorio_install_credentials(public_listing=True, inputs=resolved.inputs)
            return resolved
        except (TypeError, ValueError):
            raise ValueError("The source instance returned invalid authentication.") from None

    async def installer_job(
        self, request: Request, node_name: str, job_id: str, *, cancel: bool = False
    ) -> InstallJob:
        user = self._installer_user(request)
        node = self._installer_node(node_name)
        async with self._installer_errors():
            if job_id in {".", ".."}:
                raise LookupError("Install job was not found.")
            if node.is_current:
                installer = self._node_api.app_installer
                status = (
                    await installer.cancel_install(job_id=job_id, actor_user_id=user.discord_id)
                    if cancel else installer.install_status(job_id=job_id)
                )
            else:
                path = f"/app-installer/jobs/{quote(job_id, safe='')}"
                result = await self._remote_json_async(
                    node=node, app_name=None, path=path + ("/cancel" if cancel else ""),
                    scopes=(NodeApiScope.APP_MANAGE,), user=user,
                    method="POST" if cancel else "GET", json_payload={} if cancel else None,
                )
                status = NodeAppInstallStatus.from_mapping(result)
            if status.job_id != job_id:
                raise RuntimeError(
                    "The selected node returned a different install job."
                )
            return self._installer_job_view(node, status)

    async def _app_install_catalog(
        self,
        *,
        node: ModWebNodeLink,
        user: ModWebUser,
    ) -> NodeAppInstallCatalog:
        if node.is_current:
            return await self._node_api.app_installer.build_catalog()
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/app-installer",
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
        )
        return _node_choices(payload, NodeAppInstallCatalog.from_mapping, "app catalog")

    async def _app_install_recipe(
        self,
        *,
        node: ModWebNodeLink,
        scope: str,
        user: ModWebUser,
    ) -> NodeAppInstallRecipe:
        """Load one app's current release options after it has been selected."""

        if node.is_current:
            return await self._node_api.app_installer.build_recipe(scope=scope)
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path=f"/app-installer/apps/{quote(scope, safe='')}",
            timeout=_INSTALL_REQUEST_TIMEOUT_SECONDS,
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
        )
        return _node_choices(payload, NodeAppInstallRecipe.from_mapping, "release list")

    async def _preflight_app_install(
        self,
        *,
        node: ModWebNodeLink,
        request: NodeAppInstallRequest,
        user: ModWebUser,
    ) -> NodeAppInstallPreflight:
        """Validate the selected target before the user confirms installation."""

        if node.is_current:
            return await self._node_api.app_installer.preflight_install(
                request=request,
                actor_user_id=user.discord_id,
            )
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/app-installer/preflight",
            timeout=_INSTALL_REQUEST_TIMEOUT_SECONDS,
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
            method="POST",
            json_payload=cast(
                dict[str, object],
                request.model_dump(mode="json", exclude_defaults=True, by_alias=True),
            ),
        )
        return NodeAppInstallPreflight.from_mapping(payload)

    async def _start_app_install(
        self,
        *,
        node: ModWebNodeLink,
        request: NodeAppInstallRequest,
        user: ModWebUser,
    ) -> NodeAppInstallStatus:
        if node.is_current:
            return await self._node_api.app_installer.start_install(
                request=request,
                actor_user_id=user.discord_id,
            )
        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path="/app-installer/jobs",
            timeout=_INSTALL_REQUEST_TIMEOUT_SECONDS,
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
            method="POST",
            json_payload=cast(
                dict[str, object],
                request.model_dump(mode="json", exclude_defaults=True, by_alias=True),
            ),
        )
        return NodeAppInstallStatus.from_mapping(payload)

__all__: tuple[str, ...] = ("ModWebAppInstallerMixin",)
