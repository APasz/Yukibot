"""Export frontend contracts and shared theme tokens without starting Yukibot."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from textwrap import dedent

from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mod_web_theme import DEFAULT_MOD_WEB_THEME  # noqa: E402
from web_api.network_models import NetworkReportInput  # noqa: E402
from web_api.aliases_routes import create_aliases_router  # noqa: E402
from web_api.aliases_models import AliasProfile  # noqa: E402
from web_api.about_routes import create_about_router  # noqa: E402
from web_api.app_installer_routes import create_app_installer_router  # noqa: E402
from web_api.mirrors_routes import create_mirrors_router  # noqa: E402
from web_api.network_routes import create_network_router  # noqa: E402
from web_api.preview_routes import create_preview_router  # noqa: E402
from web_api.signin_routes import create_signin_router  # noqa: E402
from web_api.user_settings_routes import create_user_settings_router  # noqa: E402
from web_api.notification_models import (  # noqa: E402
    NotificationCatalog,
    NotificationCenterSettings,
    NotificationEvent,
    NotificationHistory,
    NotificationPayload,
    notification_catalog,
)
from map_annotations import (  # noqa: E402
    MapAnnotationDraft,
    MapAnnotationList,
    MapManifest,
    MapTileIndexResponse,
    MapWorldSettings,
)


def main() -> None:
    application = FastAPI()
    application.include_router(create_network_router())
    application.include_router(create_preview_router())
    application.include_router(create_aliases_router())
    application.include_router(create_about_router())
    application.include_router(create_app_installer_router())
    application.include_router(create_mirrors_router())
    application.include_router(create_signin_router())
    application.include_router(create_user_settings_router())

    def contract_only() -> None:
        raise RuntimeError("Schema-only route.")

    for name, model in (
        ("manifest", MapManifest), ("annotations", MapAnnotationList), ("draft", MapAnnotationDraft),
        ("tiles", MapTileIndexResponse), ("world", MapWorldSettings),
    ):
        application.add_api_route(f"/contracts/map/{name}", contract_only, response_model=model)
    for name, model in (
        ("payload", NotificationPayload), ("event", NotificationEvent),
        ("history", NotificationHistory), ("catalog", NotificationCatalog),
        ("settings", NotificationCenterSettings),
    ):
        application.add_api_route(f"/contracts/notifications/{name}", contract_only, response_model=model)
    destination = ROOT / "frontend" / "src" / "generated"
    destination.mkdir(parents=True, exist_ok=True)
    for name, schema in (
        ("openapi.json", application.openapi()),
        ("report.schema.json", NetworkReportInput.model_json_schema()),
        ("alias-profile.schema.json", AliasProfile.model_json_schema()),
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
        "/* Generated from mod_web_theme.py. */\n"
        + dedent(DEFAULT_MOD_WEB_THEME.root_variables_css()).strip()
        + "\n",
        encoding="utf-8", newline="\n",
    )


if __name__ == "__main__":
    main()
