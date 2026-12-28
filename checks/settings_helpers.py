"""Game configuration files and settings managers for adapter checks."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import Mock, patch

from apps._config import App_Config, AppVersion
from apps._settings import Settings_Manager
from apps.factorio import Factorio_Settings
from apps.sevendays import SevenDays, SevenDays_Settings
from apps.sevendays.installation import (
    UNDEAD_LEGACY_MANIFEST,
    UNDEAD_LEGACY_RELEASE,
    UndeadLegacyInstallation,
)


def _write_sevendays_xml_files(
    root: Path,
    *,
    server_properties: Mapping[str, str],
    trader_biomes: Mapping[str, str] | None = None,
) -> tuple[Path, Path]:
    trader_biome_map = {
        "trader_rekt": "forest",
        "trader_jen": "burntforest",
        "trader_bob": "desert",
        "trader_hugh": "snow",
        "trader_joel": "wasteland",
    }
    if trader_biomes is not None:
        trader_biome_map.update(trader_biomes)

    server_pointer = root / "serverconfig.xml"
    server_xml = "\n".join(
        f'    <property name="{name}" value="{value}"/>' for name, value in server_properties.items()
    )
    server_pointer.write_text(
        f'<?xml version="1.0"?>\n<ServerSettings>\n{server_xml}\n</ServerSettings>\n',
        encoding="utf-8",
    )

    rwgmixer_pointer = root / "Data" / "Config" / "rwgmixer.xml"
    rwgmixer_pointer.parent.mkdir(parents=True, exist_ok=True)
    rwgmixer_xml = "\n".join(
        (
            f'    <prefab_spawn_adjust partial_name="{partial_name}" biomeTags="{biome}" '
            'bias="20" min_count="2" max_count="4"/>'
        )
        for partial_name, biome in trader_biome_map.items()
    )
    rwgmixer_pointer.write_text(
        f'<?xml version="1.0"?>\n<rwgmixer>\n{rwgmixer_xml}\n</rwgmixer>\n',
        encoding="utf-8",
    )
    return server_pointer, rwgmixer_pointer


def _sevendays_config(root: Path) -> App_Config:
    return App_Config(name="sevendays_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="sevendays")


def _sevendays_settings_manager(settings: SevenDays_Settings) -> Settings_Manager:
    return Settings_Manager(_sevendays_config(settings.pointer.parent), settings)


def _sevendays_startup_app(root: Path, version: str) -> SevenDays:
    cfg = _sevendays_config(root)
    cfg.version = AppVersion(main=version)
    with patch("apps._app.config.DIR_LOG", root / "logs"), patch("apps._app.Mod_Manager"):
        return SevenDays(Mock(), Mock(), cfg)


def _read_sevendays_properties(pointer: Path) -> dict[str, str]:
    return {
        element.attrib["name"]: element.attrib["value"] for element in ET.parse(pointer).getroot().findall("property")
    }


def _write_computercraft_config(root: Path, *, level_name: str = "world") -> Path:
    pointer = root / level_name / "serverconfig" / "computercraft-server.toml"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        "\n".join(
            (
                "[http]",
                "enabled = true",
                "websocket_enabled = true",
                "",
                "[http.proxy]",
                'type = "HTTP"',
                'host = "" # Proxy hostname',
                "port = 8080",
                "",
                "[[http.rules]]",
                'host = "$private"',
                'action = "deny"',
                "",
                "[[http.rules]]",
                'host = "*"',
                'action = "allow"',
                "",
                "[peripheral]",
                "command_block_enabled = false",
                "modem_range = 64",
                "modem_high_altitude_range = 384",
                "modem_range_during_storm = 64",
                "modem_high_altitude_range_during_storm = 384",
                'unmanaged_setting = "preserved"',
            )
        ),
        encoding="utf-8",
    )
    return pointer


def _factorio_settings_with_instance_config(root: Path) -> tuple[Factorio_Settings, App_Config, Path]:
    pointer = root / "data" / "server-settings.json"
    pointer.parent.mkdir()
    pointer.write_text("{}", encoding="utf-8")
    cfg = App_Config(name="factorio_alpha", instance_key="alpha", directory=root, apps_dir=root, scope="factorio")
    instances = root / "instances.json"
    instances.write_text(json.dumps({"alpha": {"enabled": True}, "other": {"enabled": False}}))
    return Factorio_Settings(pointer, saves_directory=root / "saves", cfg=cfg), cfg, instances


def undead_legacy_settings(root: Path, **properties: str) -> SevenDays_Settings:
    pointer, _ = _write_sevendays_xml_files(
        root,
        server_properties={
            "GameWorld": "Navezgane",
            "GameName": "Review",
            **properties,
        },
    )
    manifest = root / UNDEAD_LEGACY_MANIFEST
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text(
        UndeadLegacyInstallation(
            version=UNDEAD_LEGACY_RELEASE.version,
            game_version=UNDEAD_LEGACY_RELEASE.game_version,
            core_sha256=UNDEAD_LEGACY_RELEASE.core_sha256,
            mod_names=("UndeadLegacy",),
        ).model_dump_json()
    )
    return SevenDays_Settings(pointer, version_getter=lambda: AppVersion(main="2.6"))
