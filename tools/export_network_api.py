"""Export frontend contracts and shared theme tokens without starting Yukibot."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from textwrap import dedent
from typing import get_args

from fastapi import FastAPI
from PIL import Image
from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps import _map_models as maps  # noqa: E402
from apps._install_types import MAX_INSTALL_PORT, MINECRAFT_MOD_RELEASE, InstallableLoader, MinecraftInstallOptions  # noqa: E402
from apps._artwork import ARTWORK_EXTENSIONS, MAX_BINDINGS, ArtworkSlot, validate_artwork  # noqa: E402
from web_api.theme import DEFAULT_PALETTE  # noqa: E402
from web_api.network_models import NetworkReportInput  # noqa: E402
from web_api.aliases_routes import create_aliases_router  # noqa: E402
from web_api.aliases_models import AliasProfile  # noqa: E402
from web_api.about_routes import create_about_router  # noqa: E402
from web_api.app_installer_routes import create_app_installer_router  # noqa: E402
from web_api.properties_routes import create_properties_router  # noqa: E402
from web_api.mod_models import ModPanelFeed  # noqa: E402
from web_api.mod_routes import create_mod_router  # noqa: E402
from web_api.config_routes import create_config_router  # noqa: E402
from web_api.currency_routes import create_currency_router  # noqa: E402
from web_api.discord_time_routes import create_discord_time_router  # noqa: E402
from web_api.unit_routes import create_unit_router  # noqa: E402
from web_api.map_routes import create_map_router  # noqa: E402
from web_api.update_routes import create_update_router  # noqa: E402
from web_api.artwork_routes import create_artwork_router  # noqa: E402
from ykart import MAX_PACKAGE_BYTES, Manifest, svg_profile  # noqa: E402
from web_api.blueprint_routes import create_blueprint_router  # noqa: E402
from web_api.recipe_routes import create_recipe_router  # noqa: E402
from web_api.generation_routes import create_generation_router  # noqa: E402
from web_api.name_routes import create_name_router  # noqa: E402
from web_api.save_routes import create_save_router  # noqa: E402
from web_api.chat_routes import create_chat_router  # noqa: E402
from web_api.chat_models import ChatSnapshot  # noqa: E402
from web_api.mirrors_routes import create_mirrors_router  # noqa: E402
from web_api.network_routes import create_network_router  # noqa: E402
from web_api.preview_routes import FrontendFailurePreview, create_preview_router  # noqa: E402
from web_api.signin_routes import create_signin_router  # noqa: E402
from web_api.standard_drinks_routes import create_standard_drinks_router  # noqa: E402
from web_api.status_models import StatusPageConfiguration, StatusPageDocument  # noqa: E402
from web_api.status_content import frontend_failure_configuration, http_error_configuration  # noqa: E402
from web_api.status_pages import frontend_fallback_html  # noqa: E402
from web_api.status_routes import create_status_router  # noqa: E402
from web_api.user_settings_routes import create_user_settings_router  # noqa: E402
from web_api.home_routes import create_home_router  # noqa: E402
from web_api.monitor_routes import create_monitor_router  # noqa: E402
from web_api.monitor_models import MonitorSnapshot  # noqa: E402
from web_api.home_models import HomeSnapshot  # noqa: E402
from web_api.transfers import TransferSnapshot  # noqa: E402
from web_api.transfer_routes import create_transfer_router  # noqa: E402
from web_api.workspace_routes import create_workspace_router  # noqa: E402
from web_api.workspace_shell import WorkspaceSnapshot, ConsoleOutput  # noqa: E402
from web_api.notification_models import (  # noqa: E402
    NotificationCatalog,
    NotificationCenterSettings,
    NotificationEvent,
    NotificationHistory,
    NotificationPayload,
    notification_catalog,
)


def http_error_templates() -> dict[str, object]:
    """Generate the complete 4xx/5xx lookup, sharing identical pages and illustrations."""
    first = HTTPStatus.BAD_REQUEST.value
    templates: dict[StatusPageConfiguration, int] = {}
    indices: list[int] = []
    for status in range(first, 600):
        page = replace(http_error_configuration(status_code=status), badge_text="")
        indices.append(templates.setdefault(page, len(templates)))

    illustrations: dict[str, int] = {}
    pages: list[dict[str, object]] = []
    for page in templates:
        if not page.icon_markup:
            raise ValueError(f"Missing HTTP error illustration for {page.title!r}")
        values: dict[str, object] = asdict(page)
        fields = {
            key: value
            for key, value in values.items()
            if value is not None and key not in {"icon_markup", "badge_text"}
        }
        fields["illustration"] = illustrations.setdefault(page.icon_markup, len(illustrations))
        pages.append(fields)
    return {
        "first_status": first,
        "indices": indices,
        "connection": indices[HTTPStatus.BAD_GATEWAY - first],
        "pages": pages,
        "illustrations": list(illustrations),
    }


def write_asset(path: Path, data: bytes) -> None:
    """Leave unchanged artwork alone so file watchers do not reload it."""
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def export_about_avatar() -> None:
    """Provide a high-density thumbnail for the About credits, preserving transparency."""
    directory = ROOT / "resources" / "AiviA"
    with Image.open(directory / "nekomimi20250224.png") as avatar:
        avatar.thumbnail((256, 256), Image.Resampling.LANCZOS)
        output = BytesIO()
        avatar.save(output, "WEBP", quality=90)
    write_asset(directory / "avatar.webp", output.getvalue())


def export_banners() -> dict[str, str]:
    """Build the static browser fallbacks from the same packages the node accepts."""
    positions: dict[str, str] = {}
    directory = ROOT / "resources" / "artwork" / "apps"
    for path in sorted(directory.glob("*.ykart")):
        canvas = validate_artwork(ArtworkSlot.BANNER, path.read_bytes())
        layers = canvas.manifest.layers
        if len(layers) != 1 or layers[0].is_svg or layers[0].opacity != 1:
            raise ValueError(f"Bundled banner {path.name} requires a single opaque WebP layer.")
        rendered, = canvas.images
        write_asset(path.with_suffix(".webp"), rendered)
        focus = canvas.manifest.focus
        positions[path.stem] = f"{focus.x * 100:g}% {focus.y * 100:g}%"
    return positions


def main() -> None:
    loaders: tuple[InstallableLoader, ...] = get_args(InstallableLoader)
    application = FastAPI()
    application.include_router(create_network_router())
    application.include_router(create_preview_router())
    application.include_router(create_aliases_router())
    application.include_router(create_about_router())
    application.include_router(create_app_installer_router())
    application.include_router(create_chat_router())
    application.include_router(create_mirrors_router())
    application.include_router(create_signin_router())
    application.include_router(create_status_router())
    application.include_router(create_user_settings_router())
    application.include_router(create_standard_drinks_router())
    application.include_router(create_currency_router())
    application.include_router(create_discord_time_router())
    application.include_router(create_unit_router())
    application.include_router(create_home_router())
    application.include_router(create_map_router())

    def contract_only() -> None:
        raise RuntimeError("Schema-only route.")

    for name, model in (
        ("payload", NotificationPayload), ("event", NotificationEvent),
        ("history", NotificationHistory), ("catalog", NotificationCatalog),
        ("settings", NotificationCenterSettings),
    ):
        application.add_api_route(f"/contracts/notifications/{name}", contract_only, response_model=model)
    application.add_api_route("/contracts/status/document", contract_only, response_model=StatusPageDocument)
    application.include_router(create_transfer_router())
    application.include_router(create_workspace_router())
    application.add_api_route("/contracts/workspace/snapshot", contract_only, response_model=WorkspaceSnapshot)
    application.add_api_route("/contracts/workspace/output", contract_only, response_model=ConsoleOutput)
    application.include_router(create_monitor_router())
    application.include_router(create_properties_router())
    application.include_router(create_mod_router())
    application.include_router(create_config_router())
    application.include_router(create_update_router())
    application.include_router(create_artwork_router())
    application.include_router(create_blueprint_router())
    application.include_router(create_generation_router())
    application.include_router(create_recipe_router())
    application.include_router(create_name_router())
    application.include_router(create_save_router())
    destination = ROOT / "frontend" / "src" / "generated"
    destination.mkdir(parents=True, exist_ok=True)
    export_about_avatar()
    (destination / "frontend-fallback.html").write_text(frontend_fallback_html(), encoding="utf-8", newline="\n")
    for name, schema in (
        ("ykart-v1.schema.json", Manifest.model_json_schema()),
        ("banner-positions.json", export_banners()),
        ("artwork-svg.json", svg_profile()),
        ("artwork-import.json", {
            "accept": ",".join(ARTWORK_EXTENSIONS),
            "maxBindings": MAX_BINDINGS,
            "maxBytes": MAX_PACKAGE_BYTES,
            "requirements": {slot.value: slot.requirement for slot in ArtworkSlot},
        }),
        ("monitor-snapshot.schema.json", MonitorSnapshot.model_json_schema()),
        ("home-snapshot.schema.json", HomeSnapshot.model_json_schema()),
        ("chat-snapshot.schema.json", ChatSnapshot.model_json_schema()),
        ("transfer-snapshot.schema.json", TransferSnapshot.model_json_schema(mode="serialization")),
        ("workspace-snapshot.schema.json", WorkspaceSnapshot.model_json_schema()),
        ("mod-feed.schema.json", ModPanelFeed.model_json_schema()),
        ("console-output.schema.json", ConsoleOutput.model_json_schema()),
        ("openapi.json", application.openapi()),
        ("installer.json", {
            "maxPort": MAX_INSTALL_PORT,
            "minecraft": MinecraftInstallOptions().model_dump(),
            "minecraftModRelease": MINECRAFT_MOD_RELEASE,
            "minecraftLoaders": {loader.value: loader.display_name for loader in loaders},
        }),
        ("map-limits.json", {
            "maxViewportTiles": maps.MAX_VIEWPORT_TILES,
            "maxAnnotationLabel": maps.MAX_ANNOTATION_LABEL,
            "maxAnnotationPoints": maps.MAX_ANNOTATION_POINTS,
            "minTileIndex": maps.MIN_TILE_INDEX,
            "maxTileIndex": maps.MAX_TILE_INDEX,
            "minTileSize": maps.MIN_TILE_SIZE,
            "maxZoom": maps.MAX_MAP_ZOOM,
        }),
        ("report.schema.json", NetworkReportInput.model_json_schema()),
        ("alias-profile.schema.json", AliasProfile.model_json_schema()),
        ("status-document.schema.json", TypeAdapter(StatusPageDocument).json_schema()),
        ("http-errors.json", http_error_templates()),
        ("frontend-preview.schema.json", TypeAdapter(FrontendFailurePreview).json_schema()),
        ("frontend-failure.json", TypeAdapter(StatusPageDocument).dump_python(
            StatusPageDocument(page=frontend_failure_configuration()), mode="json"
        )),
        ("notification.schema.json", NotificationPayload.model_json_schema(mode="serialization")),
        ("notification-event.schema.json", NotificationEvent.model_json_schema(mode="serialization")),
        ("notification-history.schema.json", NotificationHistory.model_json_schema(mode="serialization")),
        ("notification-settings.schema.json", NotificationCenterSettings.model_json_schema(mode="serialization")),
        ("notification-catalog.schema.json", NotificationCatalog.model_json_schema(mode="serialization")),
        ("notification-catalog.json", notification_catalog().model_dump(mode="json")),
    ):
        (destination / name).write_text(
            json.dumps(schema, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    (destination / "theme.css").write_text(
        "/* Generated from web_api/theme.py. */\n"
        + dedent(DEFAULT_PALETTE.root_variables_css()).strip()
        + "\n",
        encoding="utf-8", newline="\n",
    )


if __name__ == "__main__":
    main()
