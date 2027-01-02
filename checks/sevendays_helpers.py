"""7 Days to Die map and Undead Legacy spawn fixtures."""

from __future__ import annotations

import logging
import struct
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest.mock import Mock

from fastapi import FastAPI, HTTPException

from _security import Access_Control, Power_Level
from apps._config import AppVersion
from apps._settings import Settings_Manager
from apps.sevendays import Players, SevenDays, SevenDays_Settings
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST, UndeadLegacyInstallation
from apps.sevendays.map import SevenDaysMapProvider
from checks.node_api_helpers import NodeAppStub, _build_app
from checks.settings_helpers import _sevendays_settings_manager, undead_legacy_settings
from checks.workspace_helpers import isolated_acl
from mod_web_auth import ModWebUser
from node_api.map_routes import register_map_routes
from node_api.map_service import NodeMapService
from node_api.request_auth import NodeRequestAuth
from node_api.service import NodeApiService


def _png(color: tuple[int, int, int, int] = (80, 120, 80, 255)) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    pixels = b"".join(b"\0" + bytes(color) * 128 for _ in range(128))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def _app(root: Path, *, overhaul: bool = False) -> SevenDays:
    root.mkdir(exist_ok=True)
    if overhaul:
        manifest = root / UNDEAD_LEGACY_MANIFEST
        manifest.parent.mkdir()
        manifest.write_text(
            UndeadLegacyInstallation(
                version="2.7.40",
                game_version="2.6",
                core_sha256="0" * 64,
                mod_names=("UndeadLegacy",),
            ).model_dump_json()
        )
    app = object.__new__(SevenDays)
    app.directory = root
    app.name = "sevendays_alpha"
    app.friendly = "7D2D"
    app._tail_matchers = set()
    app._console_response_matchers = set()
    app._console_response_resetters = set()
    app._players = Players(app)
    app._map_provider = SevenDaysMapProvider(app._map_selection, app._players.map_snapshot)
    _configure(app)
    return app


def _configure(app: SevenDays, *, enabled: bool = True, save: str = "The Leg") -> None:
    (app.directory / "serverconfig.xml").write_text(
        '<ServerSettings><property name="GameWorld" value="Kotavu County" />'
        f'<property name="GameName" value="{save}" />'
        f'<property name="EnableMapRendering" value="{str(enabled).lower()}" />'
        '<property name="WebDashboardEnabled" value="false" /></ServerSettings>'
    )


def _tiles(app: SevenDays) -> Path:
    save = app._save_directory_path()
    assert save is not None
    root = save / "map"
    (root / "4" / "-2").mkdir(parents=True)
    (root / "mapinfo.json").write_text('\ufeff{"blockSize":128,"maxZoom":4}')
    (root / "4" / "-2" / "3.png").write_bytes(_png())
    return root


def _acl() -> Access_Control:
    acl = isolated_acl({1: Power_Level.visitor, 2: Power_Level.user, 3: Power_Level.user, 4: Power_Level.admin})
    acl._guests_enabled = False
    return acl


def _node_map_api(app: SevenDays) -> FastAPI:
    def creator_name(_: object, actor: int, user: ModWebUser | None) -> str:
        assert user is None or user.discord_id == actor
        return f"Player {actor}"

    acl = _acl()
    auth = NodeRequestAuth(node_name=lambda: "erin", http_exception=HTTPException, logger=logging.getLogger(__name__))
    auth.set_acl(acl)
    web_auth = Mock(enabled=True)
    web_auth.current_user.side_effect = lambda request: ModWebUser(
        discord_id=int(request.headers.get("test-user", 1)),
        username="tester",
        global_name=None,
        avatar_hash=None,
    )
    auth.set_web_auth(web_auth)
    api = FastAPI()
    register_map_routes(
        api,
        auth=auth,
        resolve_app=lambda _: app,
        maps=NodeMapService(lambda: acl),
        api_prefix="/api/node",
        map_annotation_creator_name=creator_name,
    )
    return api


def browser_map(root: Path) -> tuple[FastAPI, str]:
    """Expose a temporary rendered save through the real node routes for Chromium."""
    app = _app(root)
    _tiles(app)
    return _node_map_api(app), f"/api/node/apps/{app.name}/map"


def install_ul_fixture(tmp_path: Path) -> Path:
    undead_legacy_settings(tmp_path, UserDataFolder="userdata")
    groups = {
        "ZombiesAll": "zombieBoe\nzombieMoe, .25\nzombieNurse, .75",
        "ZombiesNight": "zombieBoe\nzombieBoeFeral, .25\nzombieMoe, .25",
        "ZombiesDesert": "zombieRancher\nzombieMoe, .25\nzombieNurse, .25",
        "ZombiesDesertNight": "zombieRancher\nzombieRancherFeral, .1\nzombieMoe, .5",
        "ZombiesSnow": "zombieChuck\nzombieMoe, .5",
        "ZombiesSnowNight": "zombieChuck\nzombieChuckFeral, .1\nzombieChuckRadiated, .1\nzombieChuckInfernal, .1\nzombieChuckCharged, .1\nzombieMoe, .5",
        "EnemyAnimalsSnow": "animalBear\nnone, 99",
        "QuestZombies": "zombieChuck\nzombieRancher",
    }
    root = ET.Element("entitygroups")
    for name, text in groups.items():
        ET.SubElement(root, "entitygroup", name=name).text = "\n" + text + "\n"
    ET.ElementTree(root).write(tmp_path / "Data/Config/entitygroups.xml")
    entities = ET.Element("entity_classes")
    names = {line.partition(",")[0] for text in groups.values() for line in text.splitlines()} - {"none"}
    for name in sorted(names):
        ET.SubElement(entities, "entity_class", name=name)
    backpack = ET.SubElement(entities, "entity_class", name="Backpack")
    ET.SubElement(backpack, "property", name="TimeStayAfterDeath", value="3600")
    ET.ElementTree(entities).write(tmp_path / "Data/Config/entityclasses.xml")

    ul = tmp_path / "Mods/UndeadLegacy"
    (ul / "Config").mkdir(parents=True)
    (ul / "ModInfo.xml").write_text('<xml><Name value="UndeadLegacy"/></xml>')
    (ul / "Config/entitygroups.xml").write_text("""<Subquake>
      <set xpath="/entitygroups/entitygroup[@name='EnemyAnimalsSnow']">
        animalBear, 20
        ulmAnimalScorpionFrostbite, 30
        none, 50
      </set>
      <append xpath="/entitygroups">
        <entitygroup name="ulmScorpions">ulmAnimalScorpionFrostbite</entitygroup>
      </append>
    </Subquake>""")
    (ul / "Config/entityclasses.xml").write_text("""<Subquake><append xpath="/entity_classes">
      <entity_class name="ulmAnimalScorpionFrostbite"/>
    </append></Subquake>""")
    spawns = ET.Element("spawning")
    for biome, day, night in (
        ("snow", "ZombiesSnow", "ZombiesSnowNight"),
        ("desert", "ZombiesDesert", "ZombiesDesertNight"),
    ):
        element = ET.SubElement(spawns, "biome", name=biome)
        ET.SubElement(element, "spawn", id="day", entitygroup=day, maxcount="2", time="Day")
        ET.SubElement(element, "spawn", id="night", entitygroup=night, maxcount="4", time="Night")
        ET.SubElement(element, "spawn", id="town", entitygroup="ZombiesAll", tags="downtown")
        if biome == "snow":
            ET.SubElement(element, "spawn", id="animals", entitygroup="EnemyAnimalsSnow")
    legacy = ET.SubElement(spawns, "entityspawner", name="SpawnSnowSmall")
    ET.SubElement(legacy, "property", name="EntityGroupName", value="ZombiesSnow")
    ET.ElementTree(spawns).write(tmp_path / "Data/Config/spawning.xml")
    patches = ET.Element("Subquake")
    for biome in spawns.findall("biome"):
        operation = ET.SubElement(patches, "set", xpath=f"/spawning/biome[@name='{biome.attrib['name']}']")
        operation.extend(list(biome))
    ET.ElementTree(patches).write(ul / "Config/spawning.xml")
    return tmp_path


def _settings(root: Path) -> SevenDays_Settings:
    return SevenDays_Settings(root / "serverconfig.xml", version_getter=lambda: AppVersion(main="2.6"))


def _manager(settings: SevenDays_Settings) -> Settings_Manager:
    manager = _sevendays_settings_manager(settings)
    manager.config.version = AppVersion(main="2.6")
    return manager


def outdoor_fixture(
    root: Path,
    actor: int,
    *,
    level: Power_Level = Power_Level.admin,
) -> tuple[NodeApiService, NodeAppStub]:
    app = _build_app(Mock())
    app.settings = _manager(_settings(root))
    users = root / "users.json"
    users.write_text(f'{{"{level.name}": [{actor}], "user": [124]}}')
    node = NodeApiService()
    node.set_acl(Access_Control(users))
    return node, app
