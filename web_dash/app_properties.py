"""Permission-checked projections and mutations for the Svelte properties drawer."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from urllib.parse import quote

from fastapi import HTTPException, Request
from pydantic import BaseModel, ValidationError

from _async_utils import run_blocking
from apps._config import (
    AppTitleFont,
    app_title_font_default_label,
    app_title_font_options,
    resolve_app_title_font,
)
from apps._profile_models import ProfileMigrationExecution, ProfileMigrationRequest
from apps._property_models import (
    APP_FRIENDLY_NAME_MAX_LENGTH,
    PROPERTY_CONFLICT,
    PROPERTY_FIELDS,
    AppPropertyValues,
    startup_override,
)
from apps._steam import STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL
from font_assets import font_assets
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActionRequest,
    NodeAppDetailsRequest,
    NodeAppEntry,
    NodeAppMutationAction,
    NodeAppMutationRequest,
    NodeAppTokenRequest,
    required_app_mutation_level,
)
from node_auth import NodeApiScope
from web_api.workspace_shell import (
    PropertyCommand,
    PropertyConfiguration,
    PropertyEdit,
    PropertyResult,
    PropertySnapshot,
    SetToken,
    SteamTokenStatus,
)

from .constants import _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS
from .links import mod_web_node_path
from .node_transport import NodeHttpError
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink, RemoteNodeCircuitOpenError
from .utils import _resolve_app_scope


_CLEARABLE_FIELDS = frozenset({"notes", "startup_cpu_points", "startup_ram_points"})
_CAPABILITY_FIELDS = frozenset(
    name
    for name, field in AppPropertyValues.model_fields.items()
    if not field.is_required() and name not in _CLEARABLE_FIELDS
)


@contextmanager
def node_request(*, private_error: str | None = None) -> Generator[None]:
    """Keep the node's status but replace its diagnostics for requests involving credentials."""
    try:
        yield
    except NodeHttpError as error:
        if private_error is not None:
            raise HTTPException(error.status_code, private_error) from None
        if error.issues:
            raise HTTPException(error.status_code, [issue.model_dump(mode="json") for issue in error.issues]) from None
        raise HTTPException(error.status_code, error.detail) from None
    except RemoteNodeCircuitOpenError:
        raise HTTPException(503, "This node is temporarily unavailable. Please try again shortly.") from None
    except RuntimeError, ValueError:
        raise HTTPException(502, private_error or "Invalid or missing node response.") from None


def title_font_style(*, app_name: str, title_font_preset: str, app_scope: str | None = None) -> str | None:
    font = resolve_app_title_font(
        value=title_font_preset,
        scope=_resolve_app_scope(app_name=app_name, app_scope=app_scope),
    )
    if font.css_font_family is None:
        return None
    style = f"font-family: {font.css_font_family} !important;"
    return style if font.is_builtin else style + "font-weight: 400 !important;font-style: normal !important;"


def title_fonts(scope: str, selected: str | None = None) -> dict[str, str]:
    options = app_title_font_options(
        custom_font_families=font_assets.available_font_families(scope=scope),
        selected_value=selected,
    )
    options[AppTitleFont.AUTO.value] = f"Auto · {app_title_font_default_label(scope=scope)}"
    return options


def _snapshot(entry: NodeAppEntry, values: AppPropertyValues) -> PropertySnapshot:
    return PropertySnapshot(
        values=values,
        revision=values.revision,
        title_style=title_font_style(
            app_name=entry.name,
            app_scope=entry.scope,
            title_font_preset=values.title_font_preset or entry.title_font_preset,
        ),
    )


def _configuration(
    entry: NodeAppEntry, *, can_delete: bool, can_edit_token: bool, can_migrate: bool
) -> PropertyConfiguration:
    scope = _resolve_app_scope(app_name=entry.name, app_scope=entry.scope)
    token = entry.steam_game_server_login_token_status
    values = entry.property_values()
    snapshot = _snapshot(entry, values)
    return PropertyConfiguration(
        values=values,
        revision=snapshot.revision,
        title_style=snapshot.title_style,
        fonts=title_fonts(scope, entry.title_font_preset),
        name_limit=APP_FRIENDLY_NAME_MAX_LENGTH,
        providers={p.provider_id: p.label for p in entry.activity_providers},
        progress_label=entry.relay_notice_progress_label,
        advancement_label=entry.relay_advancement_term,
        token=SteamTokenStatus(
            configured=token.configured,
            game_app_id=token.game_app_id,
            can_edit=can_edit_token,
            management_url=STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL,
        )
        if token
        else None,
        enabled=entry.enabled,
        running=entry.running,
        can_delete=can_delete,
        can_migrate=can_migrate if scope == "sevendays" else None,
        node_url=mod_web_node_path(entry.node),
    )


async def _details(entry: NodeAppEntry, edit: PropertyEdit) -> NodeAppDetailsRequest:
    current = entry.property_values()
    if edit.revision != current.revision:
        raise HTTPException(412, PROPERTY_CONFLICT)
    values = edit.values
    if any((getattr(values, key) is None) != (getattr(current, key) is None) for key in _CAPABILITY_FIELDS):
        raise HTTPException(422, "Property controls do not match instance capabilities.")
    if any(getattr(current, key) is not None for key in _CLEARABLE_FIELDS - values.model_fields_set):
        raise HTTPException(422, "Incomplete edit. Set a field to null to clear it.")
    disabled = set(values.disabled_activity_provider_ids or ())
    providers = tuple(p.provider_id for p in entry.activity_providers if p.provider_id in disabled)
    if len(providers) != len(disabled):
        raise HTTPException(422, "Unknown activity provider.")
    if values.title_font_preset != current.title_font_preset:
        scope = _resolve_app_scope(app_name=entry.name, app_scope=entry.scope)
        if values.title_font_preset not in await run_blocking(title_fonts, scope):
            raise HTTPException(422, "Invalid title font.")
    try:
        return NodeAppDetailsRequest.model_validate(
            values.model_dump()
            | {
                "expected_revision": edit.revision,
                "disabled_activity_provider_ids": providers,
                "startup_cpu_points": startup_override(values.running_cpu_points, values.startup_cpu_points),
                "startup_ram_points": startup_override(values.running_ram_points, values.startup_ram_points),
            }
        )
    except ValidationError as error:
        raise HTTPException(422, error.errors(include_input=False)[0]["msg"]) from error


class ModWebPropertiesMixin(ModWebServiceSupport):
    async def _property_access(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        action: NodeAppMutationAction = NodeAppMutationAction.UPDATE_DETAILS,
    ) -> tuple[ModWebUser, ModWebNodeLink, NodeAppEntry]:
        user = await run_blocking(
            self._require_http_user, request=request, required_level=required_app_mutation_level(action)
        )
        node = self._remote_node_link(node_name)
        with node_request():
            entry = await self._remote_app_entry_async(node, app_name, user, properties_only=True)
        return user, node, entry

    async def instance_properties(self, request: Request, node_name: str, app_name: str) -> PropertyConfiguration:
        user, _, entry = await self._property_access(request, node_name, app_name)
        return await run_blocking(
            _configuration,
            entry,
            can_delete=self._user_has_level(user, required_app_mutation_level(NodeAppMutationAction.DELETE)),
            can_edit_token=self._user_has_level(
                user, required_app_mutation_level(NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN)
            ),
            can_migrate=self._user_has_level(user, max(entry.save_write_level, entry.config_write_level)),
        )

    async def save_instance_properties(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        edit: PropertyEdit,
    ) -> PropertySnapshot:
        user, node, entry = await self._property_access(request, node_name, app_name)
        mutation = await _details(entry, edit)
        with node_request():
            await self._remote_app_mutation_async(node, entry.name, mutation, user)
        values = AppPropertyValues.model_validate(mutation.model_dump(include=PROPERTY_FIELDS))
        return _snapshot(entry, values)

    async def instance_action(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        command: PropertyCommand,
    ) -> PropertyResult:
        action = NodeAppMutationAction(command.action)
        user, node, entry = await self._property_access(request, node_name, app_name, action)
        token = isinstance(command, SetToken) or action is NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN
        if token and entry.steam_game_server_login_token_status is None:
            raise HTTPException(422, "Steam login tokens are unavailable.")
        mutation: NodeAppMutationRequest
        try:
            if isinstance(command, SetToken):
                mutation = NodeAppTokenRequest(steam_game_server_login_token=command.token.get_secret_value())
            else:
                mutation = NodeAppActionRequest.model_validate({"action": command.action})
        except ValidationError:
            raise HTTPException(422, "Invalid Steam token." if token else "Invalid instance action.") from None
        with node_request(private_error="Steam token update failed." if token else None):
            result = await self._remote_app_mutation_async(node, entry.name, mutation, user)
        return PropertyResult(message="Steam token updated." if token else result.message)

    async def instance_profiles[T: BaseModel](
        self,
        request: Request,
        node_name: str,
        app_name: str,
        response: type[T],
        payload: ProfileMigrationRequest | ProfileMigrationExecution | None = None,
    ) -> T:
        user, node, entry = await self._property_access(request, node_name, app_name)
        if _resolve_app_scope(app_name=entry.name, app_scope=entry.scope) != "sevendays":
            raise HTTPException(404, "Player profile migration is unavailable.")
        self._require_user_level(user=user, required_level=max(entry.save_write_level, entry.config_write_level))
        suffix = "" if payload is None else "/preview" if isinstance(payload, ProfileMigrationRequest) else "/migrate"
        with node_request():
            data = await self._remote_json_async(
                node=node,
                app_name=entry.name,
                path=f"/apps/{quote(entry.name, safe='')}/sevendays/profiles{suffix}",
                scopes=(NodeApiScope.SAVES_WRITE, NodeApiScope.CONFIGS_WRITE),
                user=user,
                method="GET" if payload is None else "POST",
                json_payload=payload.model_dump(mode="json") if payload is not None else None,
                timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
            )
            return response.model_validate(data)
