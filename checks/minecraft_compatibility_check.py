"""Run compatibility reviews against real mod archives and the node's reviewed APIs."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

import config
from _mod_ops import ClientPackSelection, select_client_pack_mods
from _security import Power_Level
from apps._config import AppVersion, ClientPackConfig, ClientPackPolicy
from apps._install_types import MinecraftLoader
from apps._mod_workspace import ModCatalogue, ModFeed
from apps.minecraft import Minecraft
from apps.minecraft.version_ranges import Match, match_version
from checks.mod_workspace_helpers import MODS, _node_workspace
from checks.storage_helpers import minecraft_with_mods


@pytest.mark.parametrize(("installed", "requirement", "expected"), [
    ("1.20.1", "[1.20,1.21)", Match.YES),
    ("1.21", "[1.20,1.21)", Match.NO),
    ("1.20.1", "[1.20.1]", Match.YES),
    ("47.4.10", "(,47.4.9],[47.4.11,)", Match.NO),
    ("47.4.11", "(,47.4.9],[47.4.11,)", Match.YES),
    ("47.4.9", "[47.4.10,)", Match.NO),
    ("1.0", "[1]", Match.YES),
    ("1.0-beta", "[1.0,)", Match.UNKNOWN),
    ("1.20", "(1.19,1.19]", Match.UNKNOWN),
    ("1.20", "[,1.19]", Match.UNKNOWN),
    ("1.20", "[1.20", Match.UNKNOWN),
    (None, "[1.20,)", Match.UNKNOWN),
])
def test_maven_ranges(installed: str | None, requirement: str, expected: Match) -> None:
    assert match_version(MinecraftLoader.FORGE, installed, (requirement,)) is expected


@pytest.mark.parametrize(("installed", "ranges", "expected"), [
    ("1.20.1", (">=1.20 <1.21",), Match.YES),
    ("1.21.1", ("1.19.x", "1.21.*"), Match.YES),
    ("0.16.1", ("^0.15.0",), Match.YES),
    ("1.15.1", ("~1.14.9",), Match.NO),
    ("1.2.3-beta.9", (">1.2.3-beta.10",), Match.NO),
    ("1.2.3+build", ("1.2.3",), Match.YES),
    ("1.2.3-beta", (">=1.2.3",), Match.NO),
    ("snapshot", (">=1.20",), Match.UNKNOWN),
    ("1.2.3", ("1.2 || 1.3",), Match.UNKNOWN),
    ("1.2.3", ("${version}",), Match.UNKNOWN),
    ("1.2.3", ("x" * 300, "1.2.3"), Match.YES),
    (None, ("*",), Match.YES),
])
def test_fabric_ranges(installed: str | None, ranges: tuple[str, ...], expected: Match) -> None:
    assert match_version(MinecraftLoader.FABRIC, installed, ranges) is expected


@pytest.fixture
def game(tmp_path: Path) -> Minecraft:
    app = minecraft_with_mods(tmp_path)
    app.cfg.version = AppVersion(main="1.20.1", loader="fabric", framework="0.16.1")
    return app


def fabric(game: Minecraft, name: str, **metadata: object) -> None:
    with ZipFile(game.directory / "mods" / name, "w") as jar:
        jar.writestr("fabric.mod.json", json.dumps({"id": name.partition(".")[0], "version": "1", **metadata}))


def test_sides_versions_and_active_loader_only(game: Minecraft) -> None:
    fabric(game, "base.jar", provides=["alias"], depends={"minecraft": "1.20.x", "fabricloader": ">=0.17"})
    fabric(game, "client.jar.client", depends={"alias": "*", "server": "*"}, environment="client")
    fabric(game, "disabled.jar.disabled", depends={"missing": "*"})
    fabric(game, "server.jar", environment="server", breaks={"base": "*"})
    with ZipFile(game.directory / "mods/base.jar", "a") as jar:
        jar.writestr("META-INF/mods.toml", '[[mods]]\nmodId="server"')
    asyncio.run(game.has_mod_manager.reload_mods())
    issues = game.mod_compatibility()
    assert {(issue.target, issue.kind, issue.mods) for issue in issues} == {
        ("server", "version", ("base.jar",)),
        ("client", "version", ("base.jar",)),
        ("server", "conflict", ("base.jar", "server.jar")),
        ("client", "missing", ("client.jar",)),
    }
    assert all(issue.status == "blocked" for issue in issues)


def test_forge_side_and_optional_versions(game: Minecraft) -> None:
    game.cfg.version = AppVersion(main="1.20.1", loader="forge", framework="47.4.10")
    with ZipFile(game.directory / "mods/example.jar", "w") as jar:
        jar.writestr("META-INF/mods.toml", """
            [[mods]]
            modId="example"
            [[dependencies.example]]
            modId="forge"
            mandatory=true
            versionRange="[47.4.10,)"
            [[dependencies.example]]
            modId="other"
            mandatory=false
            [[dependencies.example]]
            modId="searchables"
            mandatory=true
            side="CLIENT"
        """)
    asyncio.run(game.has_mod_manager.reload_mods())
    issue, = game.mod_compatibility()
    assert (issue.target, issue.status, issue.kind) == ("client", "blocked", "missing")
    assert "searchables" in issue.message


def test_every_choice_including_none_and_non_default_mods(game: Minecraft) -> None:
    fabric(game, "consumer.jar", depends={"renderer": "*"})
    fabric(game, "a.jar.client", id="renderer", breaks={"b": "*"})
    fabric(game, "b.jar.client", id="renderer", provides=["b"], depends={"addon": "*"})
    fabric(game, "addon.jar.client")
    manager = game.has_mod_manager
    asyncio.run(manager.reload_mods())
    manager.get("addon.jar").cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.OPTIONAL)
    a, b = (manager.get(name).cfg for name in ("a.jar", "b.jar"))
    a.client_pack = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="map", default_choice=True)
    b.client_pack = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="map")
    issue, = game.mod_compatibility("client")
    assert issue.kind == "missing" and issue.mods == ("b.jar",) and issue.without == ("addon.jar",)
    assert game.compatibility_blocker("client")

    a.client_pack.allow_none = True
    with pytest.raises(ValueError, match="same setting"):
        manager.validate_client_pack_configuration()
    b.client_pack.allow_none = True
    assert {item.without for item in game.mod_compatibility("client")} == {("a.jar", "b.jar"), ("addon.jar",)}

    def selected(selection: ClientPackSelection) -> set[str]:
        return {mod.name for mod in select_client_pack_mods(manager, selection)}

    assert "a.jar" in selected(ClientPackSelection())
    assert selected(ClientPackSelection(supplied=True)) == {"consumer.jar"}
    a.client_pack.default_choice = False
    asyncio.run(manager.save_mods())
    asyncio.run(manager.reload_mods())
    assert "a.jar" not in selected(ClientPackSelection())
    assert selected(ClientPackSelection(frozenset({"b.jar"}), supplied=True)) == {"consumer.jar", "b.jar"}


def test_duplicate_ids_and_advisories(game: Minecraft) -> None:
    fabric(game, "a.jar", id="same", recommends={"optional": "*"}, conflicts={"same": "*"})
    fabric(game, "b.jar", id="same", depends={"java": ">=21"})
    asyncio.run(game.has_mod_manager.reload_mods())
    issues = game.mod_compatibility("server")
    duplicate, = [issue for issue in issues if issue.status == "blocked"]
    assert duplicate.kind == "duplicate" and duplicate.mods == ("a.jar", "b.jar")
    assert {issue.kind for issue in issues if issue.status == "warning"} == {"version", "missing", "conflict"}


def test_missing_choice_can_be_repaired_without_blocking_server_start(game: Minecraft) -> None:
    manager = game.has_mod_manager
    for name in ("a.jar", "b.jar"):
        fabric(game, name + ".client")
    asyncio.run(manager.reload_mods())
    asyncio.run(manager.update_client_pack_configs({
        name: ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="map", default_choice=name == "a.jar")
        for name in ("a.jar", "b.jar")
    }))
    manager.get("a.jar").path.unlink()
    with patch.object(game, "_std_launch", new=AsyncMock(side_effect=RuntimeError("launch reached"))):
        with pytest.raises(RuntimeError, match="launch reached"):
            asyncio.run(game.start())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        remaining, = current.mods
        publish = client.post(f"{MODS}/publish", json=dict(revision=current.revision, changelog="Release."))
        assert publish.status_code == 409 and "at least two mods" in publish.text
        repair = dict(revision=current.revision, mods={remaining.id: {"policy": "optional"}})
        assert client.put(f"{MODS}/pack", json=repair).status_code == 200
        assert catalogue(client).mods[0].client_pack.policy is ClientPackPolicy.OPTIONAL


def catalogue(client: TestClient) -> ModCatalogue:
    feed = ModFeed.model_validate(client.get(f"{MODS}/catalogue").json())
    assert feed.catalogue is not None
    return feed.catalogue


@pytest.mark.parametrize(("format_name", "manifest"), [("mrpack", "modrinth.index.json"), ("curseforge", "manifest.json")])
def test_none_can_export_a_launcher_pack_without_mods(game: Minecraft, format_name: str, manifest: str) -> None:
    for name in ("a.jar", "b.jar"):
        fabric(game, name + ".client")
    api, _ = _node_workspace(game)
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"):
        current = catalogue(client)
        group = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="map", allow_none=True)
        mods = {row.id: group.model_dump() for row in current.mods}
        assert client.put(f"{MODS}/pack", json=dict(revision=current.revision, mods=mods)).status_code == 200
        publish = client.post(f"{MODS}/publish", json=dict(revision=catalogue(client).revision, changelog="Release."))
        assert publish.status_code == 200, publish.text
        download = f"{MODS}/download?pack_format={format_name}&include_servers_dat=false&include_options_txt=false"
        with ZipFile(BytesIO(client.get(download).raise_for_status().content)) as archive:
            assert archive.namelist() == [manifest]
            assert json.loads(archive.read(manifest))["files"] == []
        with ZipFile(BytesIO(client.get(download + "&mod_name=b.jar").raise_for_status().content)) as archive:
            assert archive.namelist() == [manifest, "overrides/mods/b.jar"]


def test_reviewed_overrides_are_admin_only_scoped_and_revocable(game: Minecraft) -> None:
    fabric(game, "consumer.jar", depends={"missing": "*"}, recommends={"bonus": "*"})
    api, acl = _node_workspace(game)
    acl.level_of.return_value = Power_Level.admin
    with TestClient(api) as client:
        with patch("apps._mod.Mod.installation_state", side_effect=AssertionError("Read the same file state twice")):
            current = catalogue(client)
        assert current.compatibility
        server, pack = [item for item in current.compatibility if item.status == "blocked"]
        warning = next(item for item in current.compatibility if item.status == "warning")
        url = f"{MODS}/compatibility"
        edit = dict(revision=current.revision, overrides=[server.id])
        publish = f"{MODS}/publish"
        assert client.post(publish, json=dict(revision=current.revision, changelog="Release.")).status_code == 409
        with pytest.raises(RuntimeError, match="Cannot start"):
            asyncio.run(game.start())
        acl.level_of.return_value = Power_Level.user
        assert client.put(url, json=edit).status_code == 403
        acl.level_of.return_value = Power_Level.admin
        assert client.put(url, json=dict(edit, overrides=[warning.id])).status_code == 409
        assert client.put(url, json=edit).status_code == 200
        assert game.instance_config_overrides["compatibility_overrides"] == [server.id]
        assert client.put(url, json=edit).status_code == 412
        assert not game.compatibility_blocker("server")
        assert game.compatibility_blocker("client")
        with patch.object(game, "_std_launch", new=AsyncMock(side_effect=RuntimeError("launch reached"))):
            with pytest.raises(RuntimeError, match="launch reached"):
                asyncio.run(game.start())
        current = catalogue(client)
        assert client.put(url, json=dict(revision=current.revision, overrides=[server.id, pack.id])).status_code == 200
        assert not game.compatibility_blocker("client")
        assert client.post(publish, json=dict(revision=catalogue(client).revision, changelog="Release.")).status_code == 200
        assert client.put(url, json=dict(revision=catalogue(client).revision, overrides=[])).status_code == 200
        assert game.instance_config_overrides["compatibility_overrides"] == []
        assert game.compatibility_blocker("server")


def test_override_tracks_only_affected_files_and_runtime(game: Minecraft) -> None:
    fabric(game, "consumer.jar", depends={"missing": "*"})
    manager = game.has_mod_manager
    asyncio.run(manager.reload_mods())
    problem, = game.mod_compatibility("server")
    game.cfg.compatibility_overrides = (problem.id,)
    fabric(game, "unrelated.jar")
    asyncio.run(manager.reload_mods())
    assert not game.compatibility_blocker("server")
    before = game.cfg.version
    game.cfg.version = AppVersion(main="1.20.1", loader="fabric", framework="0.16.2")
    assert game.compatibility_blocker("server")
    game.cfg.version = before
    fabric(game, "consumer.jar", version="2", depends={"missing": "*"})
    asyncio.run(manager.reload_mods())
    assert game.compatibility_blocker("server")


@pytest.mark.parametrize("loader", ["fabric", "forge"])
def test_embedded_provider_follows_its_parent(game: Minecraft, loader: str) -> None:
    path = "META-INF/jars/library.jar"
    bundled = BytesIO()
    with ZipFile(bundled, "w") as child:
        if loader == "fabric":
            child.writestr("fabric.mod.json", '{"id":"library","version":"2.0"}')
        else:
            child.writestr("META-INF/mods.toml", '[[mods]]\nmodId="library"\nversion="2.0"')
    with ZipFile(game.directory / "mods/parent.jar", "w") as jar:
        jar.writestr(path, bundled.getvalue())
        if loader == "fabric":
            jar.writestr("fabric.mod.json", json.dumps({
                "id": "parent", "jars": [{"file": path}], "depends": {"library": ">=2"},
            }))
        else:
            game.cfg.version = AppVersion(main="1.20.1", loader="forge", framework="47.4.10")
            jar.writestr("META-INF/jarjar/metadata.json", json.dumps({"jars": [{"path": path}]}))
            jar.writestr("META-INF/mods.toml", """
                [[mods]]
                modId="parent"
                [[dependencies.parent]]
                modId="library"
                mandatory=true
                versionRange="[2,)"
            """)
    asyncio.run(game.has_mod_manager.reload_mods())
    assert game.has_mod_manager.get("parent.jar").native_metadata_id() == "parent"
    assert game.mod_compatibility() == ()


def test_bundled_versions_only_block_if_no_compatible_copy_is_guaranteed(game: Minecraft) -> None:
    fabric(game, "consumer.jar", depends={"library": ">=2"})
    for version in (1, 2):
        bundled = BytesIO()
        with ZipFile(bundled, "w") as child:
            child.writestr("fabric.mod.json", json.dumps({
                "id": "library", "version": str(version), "depends": {"old-api": "*"} if version == 1 else {},
            }))
        with ZipFile(game.directory / f"mods/parent{version}.jar", "w") as jar:
            jar.writestr("library.jar", bundled.getvalue())
            jar.writestr("fabric.mod.json", json.dumps({"id": f"parent{version}", "jars": [{"file": "library.jar"}]}))
    manager = game.has_mod_manager
    asyncio.run(manager.reload_mods())
    server = game.mod_compatibility("server")
    assert {(issue.kind, issue.status) for issue in server} == {("version", "warning"), ("missing", "warning")}
    manager.get("parent2.jar").cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.OPTIONAL)
    client = game.mod_compatibility("client")
    assert {issue.kind for issue in client} == {"version", "missing"}
    assert all(issue.status == "blocked" and issue.without == ("parent2.jar",) for issue in client)


def test_loader_versions_and_unsupported_files(game: Minecraft) -> None:
    game.cfg.version = AppVersion(main="1.20.1", loader="forge", framework="47.4.10")
    fabric(game, "wrong.jar")
    with ZipFile(game.directory / "mods/future.jar", "w") as jar:
        jar.writestr("META-INF/mods.toml", 'modLoader="javafml"\nloaderVersion="[48,)"\n[[mods]]\nmodId="future"')
    (game.directory / "mods/custom.jar").write_bytes(b"unreadable")
    asyncio.run(game.has_mod_manager.reload_mods())
    assert {(issue.kind, issue.status, issue.mods) for issue in game.mod_compatibility("server")} == {
        ("loader", "blocked", ("wrong.jar",)),
        ("version", "blocked", ("future.jar",)),
        ("metadata", "warning", ("custom.jar",)),
    }


def test_failed_override_persistence_restores_previous_state(game: Minecraft) -> None:
    fabric(game, "a.jar", depends={"unknown": "*"})
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert current.compatibility
        edit = dict(revision=current.revision, overrides=[current.compatibility[0].id])
        with patch.object(game, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with pytest.raises(OSError, match="Disk full"):
                client.put(f"{MODS}/compatibility", json=edit)
        assert game.cfg.compatibility_overrides == ()
