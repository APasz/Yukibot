"""Run compatibility reviews against real mod archives and the node's reviewed APIs."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

import config
from _mod_ops import ClientPackSelection, select_client_pack_mods
from _security import Power_Level
from apps._config import AppVersion, ClientPackConfig, ClientPackPolicy
from apps._install_types import MinecraftLoader
from apps._mod_workspace import ModCatalogue, ModFeed, ModPackSelection, ModSubstituteEdit, ModSubstituteOptions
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
    assert not game.mod_compatibility("client")
    assert not game.compatibility_blocker("client")
    assert game.check_mods("client").dependencies.requires == {"b.jar": {"addon.jar"}}

    a.client_pack.allow_none = True
    with pytest.raises(ValueError, match="same setting"):
        manager.validate_client_pack_configuration()
    b.client_pack.allow_none = True
    assert not game.mod_compatibility("client")
    assert game.check_mods("client").dependencies.providers["consumer.jar"] == [("a.jar", "b.jar")]

    def selected(selection: ClientPackSelection) -> set[str]:
        return {mod.name for mod in select_client_pack_mods(manager, selection)}

    assert "a.jar" in selected(ClientPackSelection())
    assert selected(ClientPackSelection(supplied=True)) == {"consumer.jar"}
    a.client_pack.default_choice = False
    issue, = game.mod_compatibility("client")
    assert issue.status == "blocked" and issue.without == ("a.jar", "b.jar")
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
    manager.get("parent2.jar").cfg.client_pack = optional()
    # The required consumer pulls in the compatible copy, whichever parent was scanned first.
    assert {(issue.kind, issue.status) for issue in game.mod_compatibility("client")} == {
        ("version", "warning"), ("missing", "warning"),
    }
    manager.get("consumer.jar").cfg.client_pack = optional()
    client = game.mod_compatibility("client")
    assert {issue.kind for issue in client} == {"version", "missing"}
    assert {(issue.kind, issue.status, issue.without) for issue in client} == {
        ("version", "warning", ()), ("missing", "blocked", ("parent2.jar",)),
    }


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


def optional(*, selected: bool = False) -> ClientPackConfig:
    return ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=selected)


def configure_choices(game: Minecraft, **settings: ClientPackConfig) -> None:
    manager = game.has_mod_manager
    asyncio.run(manager.reload_mods())
    asyncio.run(manager.update_client_pack_configs({f"{name}.jar": cfg for name, cfg in settings.items()}))


def selection(client: TestClient, current: ModCatalogue, *names: str) -> ModPackSelection:
    ids = {row.name: row.id for row in current.mods}
    payload = dict(revision=current.revision, ids=[ids[name] for name in names])
    reply = client.post(f"{MODS}/pack/selection", json=payload).raise_for_status()
    return ModPackSelection.model_validate_json(reply.content)


def test_client_dependencies_follow_chains_and_shared_files_in_downloads(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"api": ">=1"}, recommends={"bonus": "*"})
    fabric(game, "compass.jar.client", depends={"library": "*"})
    fabric(game, "bridge.jar.client", provides=["api"], depends={"library": "*"})
    for name in ("library", "bonus"):
        fabric(game, f"{name}.jar.client")
    configure_choices(game, map=optional(selected=True), compass=optional(), bridge=optional(),
                      library=optional(), bonus=optional())
    api, acl = _node_workspace(game)
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"):
        initial = catalogue(client)
        assert initial.client_selection
        assert initial.client_selection.required_by == {"bridge.jar": ("map.jar",), "library.jar": ("bridge.jar",)}
        assert set(initial.client_selection.selected) == {"map.jar", "library.jar", "bridge.jar"}
        assert initial.compatibility and all(item.status == "warning" for item in initial.compatibility)
        client.post(f"{MODS}/publish", json=dict(revision=initial.revision, changelog="Release.")).raise_for_status()
        assert {mod.name for mod in game.cfg.client_pack_published_mods} == set(initial.client_selection.selected)
        acl.level_of.return_value = Power_Level.visitor
        current = catalogue(client)
        both = selection(client, current, "map.jar", "compass.jar")
        assert both.required_by["library.jar"] == ("bridge.jar", "compass.jar")
        one = selection(client, current, "compass.jar")
        assert one.required_by == {"library.jar": ("compass.jar",)}
        assert not selection(client, current).selected
        assert client.post(f"{MODS}/pack/selection", json=dict(revision=initial.revision, ids=[])).status_code == 412
        download = f"{MODS}/download?pack_purpose=client&include_servers_dat=false"
        for query, expected in (("", initial.client_selection), ("&mod_name=compass.jar", one)):
            with ZipFile(BytesIO(client.get(download + query).raise_for_status().content)) as archive:
                assert set(archive.namelist()) == set(expected.selected)


def test_provider_choice_respects_versions_defaults_and_advisories(game: Minecraft) -> None:
    fabric(game, "owner.jar.client", depends={"api": ">=2"}, suggests={"bonus": "*"})
    for name, version in (("old", "1"), ("new", "2"), ("other", "2")):
        fabric(game, f"{name}.jar.client", version=version, provides=["api"])
    fabric(game, "bonus.jar.client")
    configure_choices(game, old=optional(selected=True), new=optional(), other=optional(), bonus=optional())
    assert game.compatibility_blocker("client")
    asyncio.run(game.has_mod_manager.update_client_pack_configs({"new.jar": optional(selected=True)}))
    check = game.check_mods("client")
    assert not check.blocker
    assert {issue.kind for issue in check.issues.values()} == {"version", "duplicate"}
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert selection(client, current).selected == ("new.jar",)
        chosen = selection(client, current, "other.jar")
        assert chosen.selected == ("other.jar",)
        assert chosen.required_by == {"other.jar": ("owner.jar",)}


def test_conflicting_group_requirements_only_block_invalid_selections_and_defaults(game: Minecraft) -> None:
    for name, required in (("map", ">=2"), ("compass", "<2")):
        fabric(game, f"{name}.jar.client", depends={"renderer": required},
               breaks={"compass": "*", "classic": "*"} if name == "map" else {})
    for name, version in (("classic", "1"), ("modern", "2")):
        fabric(game, f"{name}.jar.client", id="renderer", version=version, provides=[name])
    group = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer", allow_none=True)
    configure_choices(game, map=optional(), compass=optional(), classic=group, modern=group)
    api, _ = _node_workspace(game)
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"):
        current = catalogue(client)
        assert not current.compatibility
        assert current.client_selection and not current.client_selection.selected
        client.post(f"{MODS}/publish", json=dict(revision=current.revision, changelog="Release.")).raise_for_status()
        current = catalogue(client)
        result = selection(client, current, "map.jar", "classic.jar")
        assert result.selected == ("map.jar", "modern.jar")
        assert result.required_by == {"modern.jar": ("map.jar",)}
        assert "Renderer" in result.unavailable["compass.jar"]
        assert selection(client, current, "classic.jar").selected == ("classic.jar",)
        download = f"{MODS}/download?pack_purpose=client&include_servers_dat=false&mod_name=map.jar"
        with ZipFile(BytesIO(client.get(download + "&mod_name=classic.jar").raise_for_status().content)) as archive:
            assert set(archive.namelist()) == set(result.selected)
        invalid = client.get(download + "&mod_name=compass.jar")
        assert invalid.status_code == 400 and "Renderer" in invalid.text
        mods = {row.id: optional(selected=True).model_dump() for row in current.mods
                if row.client_pack.policy is ClientPackPolicy.OPTIONAL}
        client.put(f"{MODS}/pack", json=dict(revision=current.revision, mods=mods)).raise_for_status()
        changed = catalogue(client)
        assert changed.client_default_error and "Renderer" in changed.client_default_error
        rejected = client.post(f"{MODS}/publish", json=dict(revision=changed.revision, changelog="Bad defaults."))
        assert rejected.status_code == 409 and changed.client_default_error in rejected.text


def test_dependency_cycles_keep_a_player_choice_editable(game: Minecraft) -> None:
    fabric(game, "a.jar.client", depends={"b": "*"})
    fabric(game, "b.jar.client", depends={"a": "*"})
    configure_choices(game, a=optional(), b=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        result = selection(client, current, "b.jar")
        assert result.selected == ("a.jar", "b.jar")
        assert result.required_by == {"a.jar": ("b.jar",)}
        assert not selection(client, current).selected


@pytest.mark.parametrize(("loader", "descriptor", "required", "advisory"), [
    ("forge", "mods.toml", "mandatory=true", "mandatory=false"),
    ("neoforge", "neoforge.mods.toml", 'type="required"', 'type="optional"'),
])
def test_client_locks_use_loader_dependency_type_and_side(
    game: Minecraft, loader: str, descriptor: str, required: str, advisory: str,
) -> None:
    game.cfg.version = AppVersion(main="1.21.1", loader=loader, framework="1.0")
    for name in ("owner", "library", "server", "extra"):
        data = f'[[mods]]\nmodId="{name}"\nversion="1.0"\n'
        if name == "owner":
            for target, side, kind in (("library", "CLIENT", required), ("server", "SERVER", required),
                                       ("extra", "BOTH", advisory)):
                data += f'[[dependencies.owner]]\nmodId="{target}"\nside="{side}"\n{kind}\nversionRange="[1,2)"\n'
        with ZipFile(game.directory / f"mods/{name}.jar.client", "w") as jar:
            jar.writestr(f"META-INF/{descriptor}", data)
    configure_choices(game, library=optional(), server=optional(), extra=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert current.client_selection
        assert current.client_selection.selected == ("library.jar",)
        assert current.client_selection.required_by == {"library.jar": ("owner.jar",)}


def test_displaced_alternative_releases_its_dependencies(game: Minecraft) -> None:
    fabric(game, "player.jar.client", depends={"new": "*"})
    fabric(game, "old.jar.client", depends={"library": "*"})
    fabric(game, "new.jar.client")
    fabric(game, "library.jar.client")
    group = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer")
    configure_choices(game, player=optional(), old=group.model_copy(update={"default_choice": True}),
                      new=group, library=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert current.client_selection
        assert current.client_selection.selected == ("library.jar", "old.jar")
        changed = selection(client, current, "player.jar", "old.jar")
        assert changed.selected == ("new.jar", "player.jar")
        assert changed.required_by == {"new.jar": ("player.jar",)}
        assert selection(client, current, "old.jar") == current.client_selection


def test_compatible_alternatives_override_the_fallback_in_previews_and_downloads(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"renderer": ">=2"})
    fabric(game, "shaders.jar.client", depends={"renderer": ">=3"})
    for name, version in (("legacy", "1"), ("classic", "2"), ("modern", "3")):
        fabric(game, f"{name}.jar.client", id="renderer", version=version)
    group = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer", allow_none=True)
    configure_choices(game, legacy=group, classic=group.model_copy(update={"default_choice": True}),
                      modern=group, shaders=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"):
        initial = catalogue(client)
        assert initial.client_selection and not initial.compatibility
        assert initial.client_selection.selected == ("classic.jar",)
        assert set(initial.client_selection.unavailable) == {"legacy.jar"}
        client.post(f"{MODS}/publish", json=dict(revision=initial.revision, changelog="Release.")).raise_for_status()
        current = catalogue(client)
        assert selection(client, current) == selection(client, current, "legacy.jar") == initial.client_selection
        chosen = selection(client, current, "modern.jar")
        assert chosen.selected == ("modern.jar",)
        assert chosen.required_by == {"modern.jar": ("map.jar",)}
        assert set(chosen.unavailable) == {"legacy.jar"}
        forced = selection(client, current, "shaders.jar", "classic.jar")
        assert forced.required_by == {"modern.jar": ("map.jar", "shaders.jar")}
        assert set(forced.unavailable) == {"classic.jar", "legacy.jar"}
        choices = ((["modern.jar"], chosen), (["shaders.jar", "classic.jar"], forced))
        for format_name in ("generic_zip", "mrpack", "curseforge"):
            for requested, expected in choices:
                reply = client.get(f"{MODS}/download", params={
                    "pack_purpose": "client", "pack_format": format_name, "mod_name": requested,
                    "include_servers_dat": False, "selected_only": True,
                }).raise_for_status()
                with ZipFile(BytesIO(reply.content)) as archive:
                    files = {Path(path).name for path in archive.namelist() if path.endswith(".jar")}
                    assert files == {"map.jar", *expected.selected}


def test_only_the_upstream_dependency_cycle_is_editable(game: Minecraft) -> None:
    fabric(game, "a.jar.client", depends={"b": "*"})
    fabric(game, "b.jar.client", depends={"a": "*"})
    fabric(game, "y.jar.client", depends={"z": "*", "a": "*"})
    fabric(game, "z.jar.client", depends={"y": "*"})
    configure_choices(game, a=optional(), b=optional(), y=optional(), z=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        both = selection(client, current, "a.jar", "z.jar")
        assert both.required_by == {"a.jar": ("b.jar", "y.jar"), "b.jar": ("a.jar",), "y.jar": ("z.jar",)}
        assert selection(client, current, "a.jar").required_by == {"b.jar": ("a.jar",)}


def test_fallback_releases_conflicting_dependencies_of_a_displaced_choice(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"renderer": ">=2", "fast": "*"}, breaks={"legacy": "*"})
    fabric(game, "legacy.jar.client", id="renderer", provides=["legacy"], depends={"slow": "*"})
    for name in ("classic", "modern"):
        fabric(game, f"{name}.jar.client", id="renderer", version="2")
    for name in ("fast", "slow"):
        fabric(game, f"{name}.jar.client")
    renderer = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer", allow_none=True)
    engine = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="Engine", allow_none=True)
    configure_choices(game, map=optional(), legacy=renderer, classic=renderer.model_copy(update={"default_choice": True}),
                      modern=renderer, fast=engine, slow=engine)
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert not current.compatibility
        before = selection(client, current, "legacy.jar")
        assert before.selected == ("legacy.jar", "slow.jar")
        assert "map.jar" not in before.unavailable
        after = selection(client, current, "legacy.jar", "map.jar")
        assert after.selected == ("classic.jar", "fast.jar", "map.jar")
        assert set(after.unavailable) == {"legacy.jar", "slow.jar"}


COMPATIBILITY = f"{MODS}/compatibility"


def substitutes(client: TestClient, current: ModCatalogue) -> ModSubstituteOptions:
    reply = client.post(f"{COMPATIBILITY}/substitutes", json={"revision": current.revision}).raise_for_status()
    return ModSubstituteOptions.model_validate_json(reply.content)


def save_substitutes(client: TestClient, current: ModCatalogue, *edits: ModSubstituteEdit, status: int = 200) -> None:
    reply = client.put(COMPATIBILITY, json={
        "revision": current.revision, "overrides": [], "substitutes": [edit.model_dump(mode="json") for edit in edits],
    })
    assert reply.status_code == status, reply.text


def test_substitute_is_scoped_to_one_requester_and_side_and_follows_client_choices(game: Minecraft) -> None:
    for name in ("map", "compass"):
        fabric(game, f"{name}.jar", depends={"api": ">=2", "minecraft": "*"}, recommends={"bonus": "*"})
    fabric(game, "fork.jar", depends={"base": "*"})
    fabric(game, "base.jar")
    configure_choices(game, map=optional(selected=True), compass=optional(), fork=optional(), base=optional())
    api, acl = _node_workspace(game)
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"):
        initial = catalogue(client)
        options = substitutes(client, initial)
        assert {item.requirement.dependency for item in options.requirements} == {"api", "base"}
        edits = {
            (req.target, req.owner): ModSubstituteEdit(requirement=req, provider="fork.jar")
            for item in options.requirements if (req := item.requirement).dependency == "api"
        }
        map_client = edits["client", "map.jar"]
        acl.level_of.return_value = Power_Level.user
        assert client.post(f"{COMPATIBILITY}/substitutes", json={"revision": initial.revision}).status_code == 403
        save_substitutes(client, initial, map_client, status=403)
        acl.level_of.return_value = Power_Level.sudo
        save_substitutes(client, initial, map_client)
        save_substitutes(client, initial, map_client, status=412)
        current = catalogue(client)
        assert current.compatibility and current.client_selection
        assert {(item.target, item.mods) for item in current.compatibility if item.status == "blocked"} == {
            ("client", ("compass.jar",)), ("server", ("map.jar",)), ("server", ("compass.jar",)),
        }
        assert current.client_selection.required_by == {"fork.jar": ("map.jar",), "base.jar": ("fork.jar",)}
        assert not selection(client, current).selected
        assert game.compatibility_blocker("server")
        save_substitutes(client, current, *(edit for edit in edits.values() if edit != map_client))
        assert not game.compatibility_blocker("server")
        assert not game.compatibility_blocker("client")
        assert len(game.cfg.dependency_substitutes) == 4
        saved = game.instance_config_overrides
        assert saved["dependency_substitutes"] == [rule.model_dump(mode="json") for rule in game.cfg.dependency_substitutes]
        client.post(f"{MODS}/publish", json=dict(revision=catalogue(client).revision, changelog="Release.")).raise_for_status()
        current = catalogue(client)
        assert not current.pack_dirty
        assert game.instance_config_overrides["client_pack_published_substitutes"] == list(
            game.check_mods("client").substitutes.active
        )
        with patch.object(game, "persist_instance_config_overrides", side_effect=AssertionError("Redundant save")):
            save_substitutes(client, current, map_client)
        assert catalogue(client).revision == current.revision
        chosen = selection(client, current, "compass.jar")
        assert chosen.selected == ("base.jar", "compass.jar", "fork.jar")
        with ZipFile(BytesIO(client.get(f"{MODS}/download?pack_purpose=client&include_servers_dat=false&mod_name=compass.jar")
                             .raise_for_status().content)) as archive:
            assert set(archive.namelist()) == set(chosen.selected)
        save_substitutes(client, current, ModSubstituteEdit(requirement=edits["server", "map.jar"].requirement, provider=None))
        assert not catalogue(client).pack_dirty and game.compatibility_blocker("server")
        save_substitutes(client, catalogue(client), ModSubstituteEdit(requirement=map_client.requirement, provider=None))
        assert catalogue(client).pack_dirty and game.compatibility_blocker("client")
        assert client.get(f"{MODS}/download?pack_purpose=client").status_code == 409


@pytest.mark.parametrize(("version", "status"), [("2", "standby"), ("unknown", "active"), ("1", "active")])
def test_only_a_confirmed_provider_takes_priority_over_a_substitute(game: Minecraft, version: str, status: str) -> None:
    fabric(game, "map.jar.client", depends={"api": ">=2"})
    fabric(game, "api.jar.client", version=version)
    fabric(game, "fork.jar.client")
    configure_choices(game, fork=optional(), api=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        if status == "standby":
            client.post(f"{MODS}/publish", json=dict(revision=current.revision, changelog="Release.")).raise_for_status()
            current = catalogue(client)
        save_substitutes(client, current, ModSubstituteEdit(requirement=option.requirement, provider="fork.jar"))
        current = catalogue(client)
        assert substitutes(client, current).requirements[0].status == status
        assert current.client_selection and current.client_selection.selected == (
            ("api.jar",) if status == "standby" else ("fork.jar",)
        )
        assert current.pack_dirty == (status == "active")
        assert not game.compatibility_blocker("client")
        if status == "standby":
            assert client.get(f"{MODS}/download?pack_purpose=client").status_code == 200
            game.has_mod_manager.get("api.jar").path.unlink()
            asyncio.run(game.has_mod_manager.reload_mods())
            check = game.check_mods("client")
            assert check.substitutes.active and check.dependencies.requires == {"map.jar": {"fork.jar"}}


@pytest.mark.parametrize("changed", ["map", "fork", "runtime"])
def test_substitutes_expire_on_affected_changes_and_require_explicit_renewal(game: Minecraft, changed: str) -> None:
    fabric(game, "map.jar.client", depends={"api": "*"})
    fabric(game, "fork.jar.client")
    configure_choices(game, fork=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        edit = ModSubstituteEdit(requirement=option.requirement, provider="fork.jar")
        save_substitutes(client, current, edit)
        fabric(game, "unrelated.jar.client")
        asyncio.run(game.has_mod_manager.reload_mods())
        assert not game.compatibility_blocker("client")
        if changed == "runtime":
            game.cfg.version = AppVersion(main="1.20.1", loader="fabric", framework="0.16.2")
        else:
            fabric(game, f"{changed}.jar.client", version="2", depends={"api": "*"} if changed == "map" else {})
            asyncio.run(game.has_mod_manager.reload_mods())
        assert game.compatibility_blocker("client")
        with TestClient(_node_workspace(game)[0]) as refreshed:
            expired = catalogue(refreshed)
            assert expired.expired_substitutes == 1
            assert substitutes(refreshed, expired).requirements[0].status == "expired"
            save_substitutes(refreshed, expired)
            assert game.compatibility_blocker("client")
            save_substitutes(refreshed, catalogue(refreshed), edit)
            assert not game.compatibility_blocker("client")
            assert not catalogue(refreshed).expired_substitutes


def test_invalid_substitutes_and_persistence_errors_do_not_change_the_instance(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"api": "*"})
    fabric(game, "other.jar.client")
    fabric(game, "fork.jar.client")
    group = ClientPackConfig(policy=ClientPackPolicy.ALTERNATIVE, choice_group="map", allow_none=True)
    configure_choices(game, map=group, other=group, fork=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        req = option.requirement
        for provider in ("map.jar", "other.jar", "missing.jar", None):
            save_substitutes(client, current, ModSubstituteEdit(requirement=req, provider=provider), status=409)
        edit = ModSubstituteEdit(requirement=req, provider="fork.jar")
        save_substitutes(client, current, edit, edit, status=422)
        for name in ("minecraft", "java", "fabricloader", "unknown"):
            forged = req.model_copy(update={"dependency": name})
            save_substitutes(client, current, ModSubstituteEdit(requirement=forged, provider="fork.jar"), status=409)
        before = game.instance_config_overrides
        with patch.object(game, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with pytest.raises(OSError, match="Disk full"):
                save_substitutes(client, current, edit)
        assert not game.cfg.dependency_substitutes
        assert game.instance_config_overrides == before
        assert catalogue(client).revision == current.revision


def test_publication_restores_or_clears_substitute_revisions(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"api": "*"})
    fabric(game, "fork.jar.client")
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        save_substitutes(client, current, ModSubstituteEdit(requirement=option.requirement, provider="fork.jar"))
        before = game.instance_config_overrides
        release = dict(revision=catalogue(client).revision, changelog="Release.")
        with patch.object(game, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with pytest.raises(OSError, match="Disk full"):
                client.post(f"{MODS}/publish", json=release)
        assert game.instance_config_overrides == before
        client.post(f"{MODS}/publish", json=release).raise_for_status()
        assert game.cfg.client_pack_published_substitutes
        save_substitutes(client, catalogue(client), ModSubstituteEdit(requirement=option.requirement, provider=None))
        current = catalogue(client)
        assert current.compatibility
        issue, = current.compatibility
        client.put(COMPATIBILITY, json=dict(revision=current.revision, overrides=[issue.id])).raise_for_status()
        client.post(f"{MODS}/publish", json=dict(revision=catalogue(client).revision, changelog="Update.")).raise_for_status()
        assert game.instance_config_overrides["client_pack_published_substitutes"] == []
        assert not catalogue(client).pack_dirty


def test_expired_substitute_cannot_silently_change_the_published_selection(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"api": "*"})
    fabric(game, "fork.jar.client")
    configure_choices(game, fork=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        save_substitutes(client, current, ModSubstituteEdit(requirement=option.requirement, provider="fork.jar"))
        client.post(f"{MODS}/publish", json=dict(revision=catalogue(client).revision, changelog="Release.")).raise_for_status()
        # Even a byte-identical reinstall changes the approval, without changing the archive content hash.
        fork = game.has_mod_manager.get("fork.jar").path
        fork.write_bytes(fork.read_bytes())
        with TestClient(_node_workspace(game)[0]) as refreshed:
            assert catalogue(refreshed).pack_dirty
        download = client.get(f"{MODS}/download?pack_purpose=client&include_servers_dat=false")
        assert download.status_code == 409
        assert game.cfg.client_pack_content_dirty
        assert game.compatibility_blocker("client")


@pytest.mark.parametrize(("loader", "ranges", "expected"), [
    (MinecraftLoader.FABRIC, (">=17.0.10", ">=17"), Match.YES),
    (MinecraftLoader.FABRIC, (">=17.0.10 <17",), Match.NO),
    (MinecraftLoader.FABRIC, (">=17.0.0 <18",), Match.YES),
    (MinecraftLoader.FABRIC, ("<17.0",), Match.NO),
    (MinecraftLoader.FABRIC, ("17.0.x",), Match.UNKNOWN),
    (MinecraftLoader.FABRIC, (">=21 >=unknown",), Match.UNKNOWN),
    (MinecraftLoader.FORGE, ("[17.0.10,)",), Match.UNKNOWN),
    (MinecraftLoader.FORGE, ("[17.0,18)",), Match.YES),
    (MinecraftLoader.FORGE, ("(,17.0)",), Match.NO),
    (MinecraftLoader.FORGE, ("[17,18),[17.0.10,)",), Match.YES),
])
def test_java_major_ranges(loader: MinecraftLoader, ranges: tuple[str, ...], expected: Match) -> None:
    assert match_version(loader, "17", ranges, major_only=True) is expected


def test_java_patch_requirement_is_advisory_when_only_the_major_is_known(game: Minecraft) -> None:
    game.cfg.java_major = 17
    fabric(game, "map.jar", depends={"java": ">=17.0.10"})
    asyncio.run(game.has_mod_manager.reload_mods())
    issue, = game.mod_compatibility("server")
    assert issue.kind == "version" and issue.status == "warning"
    game.cfg.java_major = 21
    assert not game.mod_compatibility("server")


@pytest.mark.parametrize("legacy", [False, True])
def test_java_change_only_rechecks_server_requirements_and_approvals(game: Minecraft, legacy: bool) -> None:
    game.cfg.java_major = None if legacy else 17
    fabric(game, "map.jar", depends={"api": "*", "other": "*", "java": ">=21"})
    fabric(game, "fork.jar")
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert current.compatibility
        assert {(issue.target, issue.status) for issue in current.compatibility if issue.kind == "version"} == {
            ("server", "warning" if legacy else "blocked"), ("client", "warning"),
        }
        edits = [
            ModSubstituteEdit(requirement=item.requirement, provider="fork.jar").model_dump(mode="json")
            for item in substitutes(client, current).requirements if item.requirement.dependency == "api"
        ]
        client.put(COMPATIBILITY, json=dict(
            revision=current.revision, substitutes=edits,
            overrides=[issue.id for issue in current.compatibility if issue.status == "blocked"],
        )).raise_for_status()
        assert not game.compatibility_blocker("server")
        client.post(f"{MODS}/publish", json=dict(revision=catalogue(client).revision, changelog="Release.")).raise_for_status()
        before = catalogue(client)
    if legacy:
        cfg = game.cfg.model_copy(update={"managed_install": True})
        binary = config.DIR_OPT.absolute() / "minecraft-java" / f"temurin-21-{'b' * 64}" / "bin/java"
        (game.directory / "run.sh").write_text(f"exec '{binary}' -Xmx4G -jar server.jar nogui\n")
        with patch.object(config, "DIR_LOG", game.directory / "logs"), patch("apps._rcon.rcon_password", return_value="test"):
            game = Minecraft(Mock(), Mock(), cfg)
        assert game.cfg.java_major == 21
    else:
        game.cfg.java_major = 21
    with TestClient(_node_workspace(game)[0]) as client:
        after = catalogue(client)
        assert before.revision != after.revision and not after.pack_dirty
        assert after.expired_substitutes == 1
        assert {item.requirement.target: item.status for item in substitutes(client, after).requirements if item.provider} == {
            "client": "active", "server": "expired",
        }
        assert after.compatibility
        server = [issue for issue in after.compatibility if issue.target == "server"]
        assert len(server) == 2 and all(issue.kind == "missing" and issue.status == "blocked" for issue in server)
        assert any(issue.target == "client" and issue.status == "overridden" for issue in after.compatibility)
        assert client.get(f"{MODS}/download?pack_purpose=client").status_code == 200


def test_unavailable_requirement_can_only_be_removed(game: Minecraft) -> None:
    fabric(game, "map.jar", depends={"api": "*"})
    fabric(game, "fork.jar")
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        req = next(item.requirement for item in substitutes(client, current).requirements if item.requirement.target == "server")
        edit = ModSubstituteEdit(requirement=req, provider="fork.jar")
        save_substitutes(client, current, edit)
        assert not game.compatibility_blocker("server")
    game.has_mod_manager.get("map.jar").path.unlink()
    with TestClient(_node_workspace(game)[0]) as client:
        current = catalogue(client)
        item, = substitutes(client, current).requirements
        assert item.status == "unavailable"
        save_substitutes(client, current, edit, status=409)
        save_substitutes(client, current, ModSubstituteEdit(requirement=req, provider=None))
        assert not game.cfg.dependency_substitutes
        assert not catalogue(client).expired_substitutes


@pytest.mark.parametrize("existing", [True, False])
def test_substitute_retires_only_the_bypass_it_resolves(game: Minecraft, existing: bool) -> None:
    fabric(game, "map.jar", depends={"api": "*", "unrelated": "*"})
    fabric(game, "fork.jar")
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        assert current.compatibility
        ids = [issue.id for issue in current.compatibility]
        if existing:
            client.put(COMPATIBILITY, json=dict(revision=current.revision, overrides=ids)).raise_for_status()
            current = catalogue(client)
        req = next(item.requirement for item in substitutes(client, current).requirements
                   if item.requirement.target == "server" and item.requirement.dependency == "api")
        edit = ModSubstituteEdit(requirement=req, provider="fork.jar")
        reply = client.put(COMPATIBILITY, json=dict(
            revision=current.revision, overrides=ids, substitutes=[edit.model_dump(mode="json")],
        )).raise_for_status()
        assert reply.json()["updated_count"] == (2 if existing else 4)
        after = catalogue(client)
        assert after.compatibility and len(after.compatibility) == 3
        assert set(game.cfg.compatibility_overrides) == {issue.id for issue in after.compatibility}
        assert all(issue.status == "overridden" for issue in after.compatibility)
        fabric(game, "fork.jar", version="2")
        asyncio.run(game.has_mod_manager.reload_mods())
        assert game.compatibility_blocker("server")
        assert not game.compatibility_blocker("client")


def test_uncertain_required_copy_does_not_displace_a_confirmed_provider(game: Minecraft) -> None:
    fabric(game, "map.jar.client", depends={"api": ">=2"})
    fabric(game, "uncertain.jar.client", provides=["api"], version="unknown")
    fabric(game, "confirmed.jar.client", provides=["api"], version="2")
    fabric(game, "fork.jar.client")
    configure_choices(game, confirmed=optional(), fork=optional())
    api, _ = _node_workspace(game)
    with TestClient(api) as client:
        current = catalogue(client)
        option, = substitutes(client, current).requirements
        save_substitutes(client, current, ModSubstituteEdit(requirement=option.requirement, provider="fork.jar"))
        current = catalogue(client)
        assert substitutes(client, current).requirements[0].status == "standby"
        assert current.client_selection and current.client_selection.required_by == {"confirmed.jar": ("map.jar",)}
        assert selection(client, current) == current.client_selection
        assert all(issue.status == "warning" for issue in current.compatibility or ())
